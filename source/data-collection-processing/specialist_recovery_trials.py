"""Source-local historical recovery trials. No global scheduler changes."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time

from collection_storage import now, write_json


ROOT = Path('/opt/constellation')
EDINET = 'edinet_filings'
EPO = 'epo_ops_patent_legal_events'
SOURCES = frozenset((EDINET, EPO))


def enabled(source, mode, scope):
    return (source in SOURCES and mode == 'historical'
            and scope == f'constellation-backfill/specialist-schedulers/constellation-specialist-{source}.service'
            and os.environ.get('CONSTELLATION_ROLE') == 'worker'
            and os.environ.get('CONSTELLATION_SHARED_HTTP_LIMITS') == '1'
            and (ROOT / 'historical-only').is_file()
            and not (ROOT / 'batch-paused').exists())


def load(source, mode, scope):
    if not enabled(source, mode, scope):
        return None
    try:
        plan = json.loads((ROOT / 'tmp' / (source + '-recovery-trial.json')).read_bytes())
        start, stop = plan['opens'], plan['expires']
        if type(start) is int and type(stop) is int and 0 < stop - start <= 21600 and start <= time.time() < stop:
            return plan
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return None


def edinet_first(selected, state, plan):
    if not plan:
        return selected
    dates = plan.get('dates', [])
    if not isinstance(dates, list) or not 1 <= len(dates) <= 3 or any(
            not isinstance(s, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', s) for s in dates):
        return selected

    def priority(candidate):
        _, identity, job = candidate
        old = state['jobs'].get(identity, {})
        return not (job['source'] == EDINET and job['start'] in dates and old.get('status') == 'failed'
                    and old.get('reason') == 'edinet_document_format_invalid')

    return sorted(selected, key=priority)


def exact_biblio_reference(root, reference, namespace):
    for field in root.findall('.//' + namespace + 'publication-reference/' + namespace + 'document-id'):
        if field.get('document-id-type') != 'docdb':
            continue
        found = '.'.join(field.findtext(namespace + n, '').strip() for n in ('country','doc-number','kind'))
        if found == reference:
            return True
    return False


def probe_epo(store, plan, retries, out_prefix):
    """Run once, inside the normal EPO lease, at or after the source's retry time."""
    if not plan or retries.get(EPO, '') > now():
        return None
    from epo_ops import ACCESS_CHALLENGE, EX, OPS, REFERENCE, access_retry_at, xml
    from regulatory_collection import EvidenceClient, SourceIssue
    refs, control = plan.get('references'), plan.get('control')
    if (not isinstance(refs, list) or not 1 <= len(refs) <= 7
            or not all(isinstance(r, str) and re.fullmatch(REFERENCE, r) for r in [control, *refs])
            or len(set([control, *refs])) != len(refs) + 1
            or not out_prefix.endswith('/constellation-specialist-' + EPO + '.service')):
        return None
    marker = ROOT / 'tmp' / (EPO + '-recovery-trial-started')
    try:
        with marker.open('x') as f:
            f.write(now() + '\n')
    except FileExistsError:
        return None
    client = EvidenceClient(store, EPO)
    result = {'at': now(), 'source': EPO, 'control': control, 'results': []}
    defer = None
    biblio_budget = 2

    def retry_time(exc):
        code = exc.code
        if code == ACCESS_CHALLENGE:
            return access_retry_at(exc.diagnostics or {}, datetime.now(timezone.utc))
        if code in ('epo_daily_request_budget', 'epo_weekly_byte_budget', 'epo_concurrency_deferred', 'epo_request_failed') or (
                code.startswith(('source_http_5', 'epo_oauth_http_')) or code in ('source_http_401','source_http_403','source_http_429')):
            wait = timedelta(minutes=10) if code == 'epo_concurrency_deferred' else timedelta(days=1)
            return (datetime.now(timezone.utc) + wait).isoformat().replace('+00:00', 'Z')

    for index, reference in enumerate([control, *refs]):
        client.evidence.clear()
        row = {'reference': reference, 'control': index == 0}
        try:
            root = xml(client, 'rest-services/legal/publication/docdb/' + reference, empty_is_none=False)
            count = sum(1 for _ in root.iter(OPS + 'legal'))
            row.update(status='legal_response_verified', events=count, evidence=list(client.evidence))
        except SourceIssue as exc:
            row.update(status='lookup_needs_review', reason=exc.code, fault=exc.diagnostics or {}, evidence=list(client.evidence))
            defer = retry_time(exc)
            if index and not defer and biblio_budget and row['fault'].get('category') == 'provider_reports_no_data':
                biblio_budget -= 1
                client.evidence.clear()
                try:
                    biblio = xml(client, 'rest-services/published-data/publication/docdb/' + reference + '/biblio',
                                 empty_is_none=False)
                    row['exact_bibliographic_match'] = exact_biblio_reference(biblio, reference, EX)
                    if row['exact_bibliographic_match']:
                        row['status'] = 'legal_data_unavailable_at_provider'
                    row['bibliographic_evidence'] = list(client.evidence)
                except SourceIssue as error:
                    row['bibliographic_reason'] = error.code
                    defer = retry_time(error)
        result['results'].append(row)
        # A failed or unexpectedly empty control leaves diagnosis inconclusive.
        if defer or (not index and not row.get('events')) or time.time() >= plan['expires']:
            break
    key = out_prefix + '/executions/epo-legal-404-canary-receipt.json'
    write_json(store, key, {**result, 'retry_at': defer})
    print(json.dumps({'stage': 'epo_legal_404_trial_finished', 'diagnostic_receipt': key,
                      'sampled': len(result['results']), 'retry_at': defer}), flush=True)
    return defer
