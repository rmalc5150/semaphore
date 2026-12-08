import json
import unittest
from unittest.mock import patch

from news_activity_translation import (activity_groups, candidates_for_translation,
    combine_activity_features, translation_guard, window_gate)
from news_agent_paragraph import grouped_paragraphs, sector_vote


class ActivityTranslationTests(unittest.TestCase):
    def test_translation_checks_numeric_scale_and_uncertainty(self):
        source = '据报道投资2.18亿元，增长3%。'
        self.assertIsNone(translation_guard(source, 'It reportedly invested 218 million, up 3%.', source))
        self.assertEqual(translation_guard(source, 'It invested 218 million, up 3%.', source),
                         'translation_dropped_attribution_or_uncertainty')
        self.assertEqual(translation_guard(source, 'It reportedly invested 218 billion, up 3%.', source),
                         'translated_number_or_unit_not_supported')

    def test_translation_preserves_agent_and_numbered_witness(self):
        text = '星光公司已建立一个研究委员会。'
        article = {'title':'Test','paragraphs':[{'id':1,'text':text,'locator':{'path':'/p[1]'}}]}
        witness = next(iter(grouped_paragraphs(article)[0]))
        candidate = {'name':'星光公司','verb':'建立','thesis':text,'passage_id':witness}
        wrong = {**candidate,'passage_id':'P2-S1'}

        class Translator:
            translation_version = 'test'

            def language_score(self, text):
                return ('en', .9) if text.isascii() else ('zh', .9)

            def translate(self, inputs, language):
                self_input, = inputs
                assert self_input.startswith('Orvexa') and language == 'zh'
                return ['Orvexa has established a research committee.']

        ok, rejected = candidates_for_translation(article, {'agents':[candidate, wrong]}, Translator())['agents']
        self.assertEqual(ok['thesis_translation']['english'], '星光公司 has established a research committee.')
        self.assertEqual(ok['thesis_translation']['source_text'], text)
        self.assertEqual(ok['passage_id'], witness)
        self.assertNotIn('thesis_translation', rejected)

    def test_gate_rejects_cross_paragraph_proof_even_with_bad_json_schema_adherence(self):
        completion = {'choices':[{'finish_reason':'stop','message':{'content':json.dumps({'P1':'A:S2','P2':'P:S2'})}}]}
        with patch('news_activity_translation.local_request', side_effect=[{'tokens':[0]}, completion]):
            decisions, _ = window_gate({'title':'Test'}, {1:{'P1-S1':'Setting'}, 2:{'P2-S2':'Aster will open a lab.'}})
        self.assertEqual(decisions[1], {'status':'gate_output_not_valid','passage_id':None})
        self.assertEqual(decisions[2], {'status':'specific_plan','passage_id':'P2-S2'})

    def test_gate_can_separate_proposals_and_exclude_a_distractor_span(self):
        groups = {1:[('P1-S1',{}),('P1-S2',{})],2:[('P2-S1',{})]}
        decisions = {1:[{'status':'substantive_action','passage_id':'P1-S2'}],
                     2:[{'status':'specific_plan','passage_id':'P2-S1'}]}
        gated, statuses = activity_groups(groups, decisions, False)
        self.assertEqual(gated, {1:[('P1-S2',{})]})
        self.assertEqual(set(activity_groups(groups, decisions, True)[0]), {1,2})

        def row(n, key, code):
            return {'paragraph':n, 'duplicate_key':str(n), 'shortlist':[
                {'section':code, 'score':.92, 'relative_weight':.42, 'quoted':False, 'passage_id':key},
                {'section':'U', 'score':.80, 'relative_weight':.12, 'quoted':False, 'passage_id':key}]}

        old = [row(1,'P1-S1','B'),row(2,'P2-S1','D')]
        features = combine_activity_features(old, [row(1,'P1-S2','C')], statuses)
        cfg = dict(isic_require_activity=True, isic_min_similarity=0, isic_min_margin=0,
                   isic_deduplicate=False,isic_quote_guard=False,
                   isic_min_primary_votes=1,isic_min_secondary_votes=1)
        result = sector_vote(features,cfg)
        self.assertEqual(result['primary']['section'], 'C')
        self.assertEqual(result['primary']['evidence'][0]['passage_id'], 'P1-S2')
        self.assertEqual(result['paragraph_votes'][1]['not_counted_reason'], 'no_substantive_activity')
        self.assertEqual(result['secondary'], [])


if __name__ == '__main__':
    unittest.main()
