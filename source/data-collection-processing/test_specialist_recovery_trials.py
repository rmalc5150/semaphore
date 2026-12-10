import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

import specialist_recovery_trials as trial


class RecoveryTrialTests(unittest.TestCase):
    def test_edinet_promotes_only_selected_unresolved_format_failures(self):
        def item(key, day):
            return '', key, {'start': day, 'source': trial.EDINET}
        candidates = [item('a','2017-01-01'), item('b','2017-02-22'), item('c','2017-06-07')]
        state = {'jobs': {'b': {'status':'failed','reason':'edinet_document_format_invalid'},
                          'c': {'status':'partial','reason':'page_budget'}}}
        self.assertEqual(trial.edinet_first(candidates,state,{'dates':['2017-02-22','2017-06-07']}),
                         [candidates[1],candidates[0],candidates[2]])

    def test_epo_canary_respects_source_retry_and_runs_only_once(self):
        store = Mock()
        prefix = 'constellation-backfill/legacy-operation-receipts/constellation-specialist-' + trial.EPO + '.service'
        config = {'control':'EP.1.A1','references':['WO.2.A1'],'expires':9999999999}
        roots = [ET.fromstring('<data xmlns:ops="http://ops.epo.org"><ops:legal/></data>'),
                 ET.fromstring('<data/>')]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'tmp').mkdir()
            with patch.object(trial,'ROOT',Path(tmp)), patch('epo_ops.xml',side_effect=roots) as xml, patch.object(trial,'write_json') as save:
                self.assertIsNone(trial.probe_epo(store,config,{trial.EPO:'2999-01-01T00:00:00Z'},prefix))
                xml.assert_not_called()
                self.assertIsNone(trial.probe_epo(store,config,{},prefix))
                self.assertIsNone(trial.probe_epo(store,config,{},prefix))
                self.assertEqual(xml.call_count,2)
                results = save.call_args.args[2]['results']
                self.assertEqual([row['events'] for row in results],[1,0])
