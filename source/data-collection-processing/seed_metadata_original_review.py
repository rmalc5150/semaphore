"""Build an owner-review outbox from the fixed-cohort original-evidence diagnosis."""
from argparse import ArgumentParser
import json
from pathlib import Path

from metadata_original_review import review_item

DISPOSITIONS = {
    'full_original_not_linked_discovery_only': 'discovery_or_excerpt_only',
    'full_original_not_linked_retrieval_receipt_only': 'retrieval_receipt_only',
    'full_original_not_linked_image_only': 'image_attachment_only',
    'not_native_dataset_for_this_profile': 'wrong_original_format',
    'multiple_candidates_need_original_binding': 'ambiguous_original_binding',
    'native_object_attestation_or_binding_missing': 'original_identity_unverified',
    'linked_archive_object_missing': 'linked_archive_object_missing',
    'no_usable_archive_reference': 'original_not_linked',
}


def seed(handoffs, diagnosis, replays):
    observations = {}
    for path in handoffs:
        frozen = json.loads(path.read_bytes())['frozen']
        for batch in frozen['batches']:
            job, = batch['jobs']
            for obs in batch['observations']:
                observations[obs['observation_id']] = (obs, job)
    outcomes = {}
    for path in replays:
        with path.open() as stream:
            for line in stream:
                row = json.loads(line)
                outcomes[row['observation_id']] = {k: row[k] for k in
                    ('status', 'reason', 'profile', 'catalog_id', 'source_key')}
    for case in json.loads(diagnosis.read_bytes()):
        oid = case['observation_id']
        result = outcomes[oid]
        if result['status'] not in {'blocked','not_run','failed','skipped_original_review'}:
            continue
        reason = DISPOSITIONS.get(case['disposition'])
        detail = case['disposition'] + ': ' + (result['reason'] or result['status'])
        if result['reason'] == 'native_repository_blob_hash_mismatch':
            reason = 'original_checksum_conflict'
        if result['source_key'] == 'market_source_167' and result['reason'] == 'full_original_identity_not_reviewed':
            reason = 'discovery_or_excerpt_only'
        if result['source_key'] == 'nist_robotics_documents' and result['reason'] == 'no_admissible_full_text':
            # This exact reviewed sample points to a listing page, not an NIST report.
            reason = 'discovery_or_excerpt_only'
            detail = 'reviewed_nist_listing_page_not_original_report'
        if reason:
            obs, job = observations[oid]
            if obs['source_key'] != result['source_key']:
                raise ValueError('diagnosis source conflicts with committed observation')
            yield review_item(obs, catalog_id=result['catalog_id'], profile_id=f"ME-{result['profile']:02d}@1.1.0",
                              job_id=job, reason=reason, detail=detail)


if __name__=='__main__':
    p = ArgumentParser(description=__doc__)
    p.add_argument('--handoff',action='append',required=True,type=Path)
    p.add_argument('--cases',required=True,type=Path)
    p.add_argument('--replay',action='append',required=True,type=Path,help='List the full replay first and any targeted updates after it.')
    p.add_argument('--output',required=True,type=Path)
    a = p.parse_args()
    items = list(seed(a.handoff,a.cases,a.replay))
    with a.output.open('x',encoding='utf-8') as stream:
        for item in items:
            print(json.dumps(item,ensure_ascii=False),file=stream)
    print(json.dumps({'owner_review_items':len(items)}))
