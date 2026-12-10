"""Build an owner-gap queue from audited scopes and publication-date evidence."""
import argparse
from datetime import date, timedelta
import csv
import hashlib
import json
from pathlib import Path
import re

from provider_publication import publication_date
from source_pauses import is_paused

FLOOR = date(2016, 1, 1)
HEADER = re.compile(r'(?m)^((?:\d{3}|D\d{2})) (.+?) \[([^\]\n]+)\][\t ]*$')
FIRST = re.compile(r'(?m)^    First raw publication\s+([^\n]+)$')
LATEST = re.compile(r'(?m)^    Latest raw publication[^\n]*\n')
SHELVED = {'importyeti_shipment_and_supplier_relationships', 'importgenius_international_shipments',
           'kpler_commodity_cargo_flows'}
CORE_NAMES = {'fda':'fda_openfda', 'ema':'ema_ctis', 'clinicaltrials':'clinicaltrials_gov',
              'uk':'uk_mhra', 'japan':'japan_pmda', 'chictr':'chictr'}


def parse_entries(text):
    matches = list(HEADER.finditer(text))
    return [(m, text[m.end():matches[i+1].start() if i+1 < len(matches) else len(text)])
            for i, m in enumerate(matches)]


def bounds(value):
    if len(value) == 10:
        day = date.fromisoformat(value)
        return day, day + timedelta(days=1)
    if len(value) == 7:
        lo = date.fromisoformat(value + '-01')
        return lo, date(lo.year + (lo.month == 12), lo.month % 12 + 1, 1)
    year = int(value)
    return date(year, 1, 1), date(year + 1, 1, 1)


def day(value):
    return date.fromisoformat(value[:10])


def subtract(lo, hi, excluded):
    spans = [(lo, hi)]
    for start, end in excluded:
        spans = [v for a,b in spans for v in
                 ([(a,b)] if start >= b or end <= a else
                  [(a,min(b,start)),(max(a,end),b)]) if v[0] < v[1]]
    return spans


def build(text, claims, audit, today):
    end = today + timedelta(days=1)
    entries = parse_entries(text)
    if not entries:
        raise ValueError('Source overview has no entries')
    rows, tasks, fragments = [], [], []
    by_key = {}
    accepted = {}
    for item in audit.get('accepted_unavailable', []):
        accepted.setdefault(item['scope'], []).append((day(item['start']), day(item['end'])))

    def add(row, lo, hi, category, scope, reason, refs):
        lo, hi = max(lo, FLOOR), min(hi, end)
        if (hi-lo).days <= 10 or row['paused']:
            return
        identity = '|'.join((row['id'], scope, str(lo), str(hi), category))
        tasks.append({'job_id': hashlib.sha256(identity.encode()).hexdigest()[:20],
                      'id': row['id'], 'source': row['source'], 'name': row['name'],
                      'start': str(lo), 'end_exclusive': str(hi), 'days': (hi-lo).days,
                      'category': category, 'scope': scope, 'reasons': reason, 'evidence': refs,
                      'historical_method': row['historical_method'],
                      'state': 'owner_review'})

    for match, body in entries:
        ident, name, source = match.groups()
        old = FIRST.search(body)
        original_text = old[1].strip() if old else 'Unverified'
        exact_prefix = re.match(r'^(\d{4}(?:-\d{2}(?:-\d{2})?)?)(?:\s|$)',original_text)
        original = publication_date(exact_prefix[1], today) if exact_prefix else None
        dated = [x for x in claims.get(ident, []) if publication_date(x.get('value'), today)]
        values = {x['value'] for x in dated}
        if original:
            values.add(original[0])
        earliest = min(values, key=lambda v: (bounds(v)[0], -len(v))) if values else None
        latest = max(values, key=lambda v: (bounds(v)[1], len(v))) if values else None
        method = re.search(r'(?m)^    Historical[ \t]+([^\n]+)$',body)
        row = {'id': ident, 'source': source, 'name': name, 'first': earliest, 'latest': latest,
               'historical_method': method[1] if method else 'Verify the publisher archive and cadence',
               'distinct_verified_dates': len(values),
               'paused': is_paused(source) or source in SHELVED or '(paused)' in name.lower(),
               'earliest_evidence': [x for x in dated if x['value'] == earliest],
               'latest_evidence': [x for x in dated if x['value'] == latest]}
        rows.append(row)
        by_key.setdefault(source, []).append(row)
        body = LATEST.sub('', body)
        latest_line = '    Latest raw publication ' + (latest or 'Unverified')
        if len(values) == 1:
            latest_line += ' (only one verified publication date in reviewed evidence)'
        if source == 'south_korea_fss_opendart':
            latest_line += ' (public filing index, not original-document coverage)'
        if old := FIRST.search(body):
            first_text = original_text if not earliest or (original and original[0]==earliest) else earliest
            body = body[:old.start()] + '    First raw publication  ' + first_text + '\n' + latest_line + body[old.end():]
        else:
            body += '\n    First raw publication  ' + (earliest or 'Unverified') + '\n' + latest_line + '\n'
        fragments.append(match[0] + body)

        if earliest:
            add(row, FLOOR, bounds(earliest)[0], 'coverage_check', source + '|leading_boundary',
                ['before_first_verified_publication; confirm publisher launch, cadence and archives'], [])
        if latest:
            add(row, bounds(latest)[1], end, 'coverage_check', source + '|trailing_boundary',
                ['after_latest_verified_publication; confirm expected releases, not just recent samples'], [])

    unmapped = []
    for item in audit.get('gaps', []):
        scope = item['scope']
        source, *rest = scope.split('|')
        if len(rest)==2 and rest[1]=='configured_legacy_scope':
            source = CORE_NAMES.get(source,source)
        choices = by_key.get(source, [])
        if len(choices) > 1:
            choices = [r for r in choices if r['id'] in rest or 'C'+r['id'] in rest]
        if not choices and (day(item['end'])-day(item['start'])).days > 10:
            unmapped.append(item)
        for row in choices:
            for lo,hi in subtract(day(item['start']), day(item['end']), accepted.get(scope, [])):
                add(row, lo, hi, 'recorded_gap_recheck', scope, item.get('reasons', []), item.get('evidence', []))

    jobs = {task['job_id']: task for task in tasks}
    ordered = sorted(jobs.values(), key=lambda x: (x['category'] != 'recorded_gap_recheck',
                                                  x['id'], x['start'], x['end_exclusive'], x['scope']))
    preamble = text[:entries[0][0].start()]
    marker = 'RAW PUBLICATION DATE AUDIT | '
    preamble = re.sub(r'(?ms)^RAW PUBLICATION DATE AUDIT \| .*?^END RAW PUBLICATION DATE AUDIT\n\n', '', preamble)
    preamble += (f'{marker}{today} UTC\n'
                 'First and latest are provider-publication dates verified in reviewed raw evidence. '
                 'A single dated example does not establish complete history or the newest provider edition.\n'
                 'Unverified means there is no qualifying date, not that there is no raw data. '
                 'Ingestion dates, observation dates and reporting periods are not substitutes.\n'
                 'Interior attempted gaps and publication-date boundary checks are separate in historical-gap-worker/queue.json.\n'
                 'END RAW PUBLICATION DATE AUDIT\n\n')
    return preamble + ''.join(fragments), rows, ordered, unmapped


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--overview', type=Path, required=True)
    p.add_argument('--claims', type=Path, required=True)
    p.add_argument('--audit', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--date', type=date.fromisoformat, required=True)
    a = p.parse_args()
    original = a.overview.read_text()
    claims = json.loads(a.claims.read_text())['claims']
    audit = json.loads(a.audit.read_text())
    updated, dates, jobs, unmapped = build(original, claims, audit, a.date)
    a.output.mkdir(parents=True, exist_ok=True)
    (a.output/'updated-overview.txt').write_text(updated)
    queue = {'as_of': str(a.date), 'floor': str(FLOOR), 'minimum_gap_days_exclusive': 10,
             'gap_audit_timestamp': audit.get('checked_at'), 'jobs': jobs,
             'unmapped_attempted_intervals_for_review': unmapped}
    tmp = a.output/'queue.new'
    tmp.write_text(json.dumps(queue, indent=2) + '\n')
    tmp.replace(a.output/'queue.json')
    (a.output/'source-date-evidence.json').write_text(json.dumps(dates, indent=2) + '\n')
    with (a.output/'raw-publication-dates.tsv').open('w', newline='') as out:
        writer = csv.writer(out, delimiter='\t')
        writer.writerow(['id','source','name','first_raw_publication','latest_raw_publication','verified_dates','paused'])
        writer.writerows([x['id'], x['source'], x['name'], x['first'] or 'Unverified',
                          x['latest'] or 'Unverified', x['distinct_verified_dates'], x['paused']] for x in dates)
    with (a.output/'gap-review.tsv').open('w', newline='') as out:
        writer = csv.writer(out, delimiter='\t')
        writer.writerow(['job_id','id','source','start','end_exclusive','days','category','reasons','historical_method'])
        writer.writerows([x['job_id'],x['id'],x['source'],x['start'],x['end_exclusive'],x['days'],
                          x['category'],'; '.join(x['reasons']),x['historical_method']] for x in jobs)
    print(json.dumps({'entries': len(dates), 'dated': sum(x['first'] is not None for x in dates),
                      'multiple_publication_dates': sum(x['distinct_verified_dates'] > 1 for x in dates),
                      'recorded_gap_rechecks': sum(x['category']=='recorded_gap_recheck' for x in jobs),
                      'boundary_coverage_checks': sum(x['category']=='coverage_check' for x in jobs),
                      'unmapped_attempted_intervals': len(unmapped)}))


if __name__ == '__main__':
    main()
