from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from news_entity_intake import candidate_rows, save_candidates

UID='47fb3729-d88f-40d5-89d0-45634a20ee47'
OID='obs_'+'1'*64
RESULT={'status':'processed_partial','record_output':{
    'publication':{'status':'not_published'},'observation_id':OID,'available_at':'2026-12-01T10:00:00+00:00',
    'evidence':[{'evidence_id':'e','artifact_id':'a','locator':{
        'path':'/article/p[1]','extracted_char_start':4,'extracted_char_end':8}}],
    'artifacts':[{'artifact_id':'a','sha256':'a'*64,'uri':'s3://example/archived',
                  'completeness_status':'original_attested'}],
    'field_records':[{'field_path':'entity_model_mentions','status':'model_candidate',
                      'evidence_ids':['e'],'method':'local-joint-model'}],
    'entity_model_mentions':[{'mention_id':'m','evidence_id':'e','surface_text':'Acme','entity_type':'organization',
                              'entity_subtype':'company','passage_id':'P1-S1'}],
}}


class EntityIntakeTests(unittest.TestCase):
    def test_repeats_are_one_staged_mention_and_do_not_mint_uuid(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite3'
            self.assertEqual(save_candidates(path,[RESULT,RESULT]),{'needs_resolution':1})
            self.assertEqual(save_candidates(path,[RESULT]),{'needs_resolution':1})
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT name_original,resolved_entity_uuid FROM entity_mention_intake').fetchall(),
                                 [('Acme',None)])

    def test_only_a_verified_edge_at_the_same_location_can_be_reused(self):
        result=deepcopy(RESULT)
        out=result['record_output']
        out['entity_mentions']=[{'mention_id':'native','surface_text':'Acme','entity_type':'organization','evidence_id':'e'}]
        out['entity_links']=[{'mention_id':'native','entity_id':UID,'registry_status':'verified'}]
        row,=candidate_rows(result)
        self.assertEqual(row[12:14],('linked_to_verified_entity',UID))
        alt=deepcopy(out['evidence'][0])
        alt['locator']['path']='/article/p[4]'
        alt['evidence_id']='new'
        out['evidence'].append(alt)
        out['entity_mentions'][0]['evidence_id']='new'
        row,=candidate_rows(result)
        self.assertEqual(row[12:14],('needs_resolution',None))

    def test_staging_requires_hash_bound_evidence_and_sandbox_result(self):
        result=deepcopy(RESULT)
        result['record_output']['artifacts'][0]['completeness_status']='unknown'
        with self.assertRaisesRegex(ValueError,'invalid_entity_intake_evidence'):
            list(candidate_rows(result))
        result['record_output']['publication']['status']='published'
        with self.assertRaisesRegex(ValueError,'requires_sandbox_output'):
            list(candidate_rows(result))


if __name__=='__main__':
    unittest.main()
