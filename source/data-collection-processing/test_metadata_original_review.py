"""Owner-review handoff tests using temporary state and source evidence fixtures."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from metadata_original_review import (ARCHIVE_BUCKET, SKIPPED, archive_check_item,
                                      resolve_archive_checks, review_item, update_queue)
from metadata_profile_runner import digest, run_committed_handoff
from metadata_profile_sample_audit import run_record
from semiotic_sandbox import encoded, sha

ARTICLE = b'<html><body><article>Complete publisher release. It contains the filing text.</article></body></html>'
EXCERPT = b'{"headline":"Discovery title","snippet":"Only the lead"}'


def artifact(raw, *, kind='full_text'):
    return {'sha256':digest(raw), 'artifact_kind':kind, 'origin':'first_party_source',
            'source_url':'https://publisher.example/exact?token=private',
            's3_uri':f's3://test-archive/{digest(raw)}'}


def obs(oid, refs=()):
    return {'source_key':'finlight', 'dataset':'news', 'observation_id':oid,
            'source_record_id':f'article-{oid}', 'raw_artifacts':list(refs),
            'original_url':'https://publisher.example/exact?token=private'}


SPEC = {'finlight':{'catalog_id':'011', 'profile_id':'ME-01@1.1.0', 'original_attested':True}}
RECEIPT = {'job_id':'job-1', 'receipt_sha256':'0'*64}


class ReviewTests(unittest.TestCase):
    def test_committed_run_skips_missing_and_excerpt_then_processes_full_original(self):
        missing, excerpt = obs('no-original'), obs('excerpt',[artifact(EXCERPT, kind='provider_record')])
        unstaged = obs('unstaged',[artifact(b'another original')])
        valid = obs('full',[artifact(EXCERPT,kind='provider_record'),artifact(ARTICLE)])
        observations = [missing,excerpt,unstaged,valid]
        handoff = {'frozen':{'files':[RECEIPT], 'batches':[{'environment':'sandbox','jobs':['job-1'],
            'observations':observations, 'observations_sha256':sha(encoded(observations))}]}}
        with TemporaryDirectory() as root:
            path = Path(root)
            for raw in (ARTICLE, EXCERPT):
                (path/digest(raw)).write_bytes(raw)
            items = []
            result = run_committed_handoff(handoff,path,SPEC,on_review=items.append)
        self.assertEqual([(x['observation_id'],x['reason']) for x in items],
                         [('no-original','original_not_linked'),('excerpt','discovery_or_excerpt_only')])
        self.assertEqual([x['processing_status'] for x in result['skipped_observations']],
                         [SKIPPED,SKIPPED,'not_run'])
        self.assertTrue(all('processed_at' not in x for x in result['skipped_observations']))
        self.assertEqual([x['observation_id'] for x in result['observations']],['full'])
        self.assertEqual(result['observations'][0]['processing_status'],'processed_partial')
        self.assertEqual([x['observation_id'] for x in result['evidence_graph']['observation_versions']],['full'])

    def test_sample_audit_reports_missing_reference_but_not_worker_stage_gap(self):
        p = {'id':'011','key':'finlight','profile':1,'section':'K'}
        missing = run_record(p, obs('missing'),RECEIPT,None,{},SPEC)
        self.assertEqual(missing['status'],SKIPPED)
        self.assertIsNone(missing['record_output'])
        gap = run_record(p, obs('unstaged',[artifact(ARTICLE)]),RECEIPT,None,{},SPEC)
        self.assertEqual(gap['status'],'not_run')
        self.assertNotIn('original_review',gap)

    def test_import_is_idempotent_and_owner_note_is_not_overwritten(self):
        item = review_item(obs('awaiting-evidence'),catalog_id='011',profile_id='ME-01@1.1.0',
                           job_id='job-1',reason='original_not_linked',detail='no original')
        self.assertEqual(item['source_url'],'https://publisher.example/exact')
        with TemporaryDirectory() as root:
            path = Path(root)
            self.assertEqual(update_queue(path,[item,item]),{'pending_owner':1})
            with self.assertRaises(ValueError):
                update_queue(path,[{**item,'observation_id':'rolled-back'}, {**item,'reason':'unknown'}])
            self.assertEqual(update_queue(path, staged=('awaiting-evidence','s3://test-archive/fixed','exact copy')),
                             {'ready_for_replay':1})
            self.assertEqual(update_queue(path,[item]),{'ready_for_replay':1})
            with (path/'owner-review.tsv').open() as f:
                row, = csv.DictReader(f,delimiter='\t')
            self.assertEqual(row['responsible_party'],'source_owner')
            self.assertEqual(row['processing_status'],SKIPPED)
            self.assertEqual(row['owner_note'],'exact copy')

    def test_only_confirmed_archive_404_becomes_owner_work(self):
        from botocore.exceptions import ClientError, EndpointConnectionError
        ref={**artifact(ARTICLE), 's3_uri':f's3://{ARCHIVE_BUCKET}/research-data/a'}
        item=archive_check_item(obs('not-staged',[ref]),refs=[ref],catalog_id='011',
                                profile_id='ME-01@1.1.0',job_id='job-1')
        s3=Mock()
        self.assertEqual(list(resolve_archive_checks([item],s3=s3)),[])
        s3.head_object.side_effect=ClientError({'Error':{'Code':'403'}},'HeadObject')
        self.assertEqual(list(resolve_archive_checks([item],s3=s3)),[])
        s3.head_object.side_effect=EndpointConnectionError(endpoint_url='https://s3.example')
        self.assertEqual(list(resolve_archive_checks([item],s3=s3)),[])
        s3.head_object.side_effect=ClientError({'Error':{'Code':'404'}},'HeadObject')
        checked,=resolve_archive_checks([item],s3=s3)
        self.assertEqual(checked['processing_status'],SKIPPED)
        self.assertEqual(checked['reason'],'linked_archive_object_missing')


if __name__=='__main__':
    unittest.main()
