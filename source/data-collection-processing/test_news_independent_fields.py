import unittest
from unittest.mock import patch
from news_agent_paragraph import grouped_paragraphs
from news_independent_fields import decide_claims, html_boundary, span_tuple, tone
from report_news_independent_fields import tone_metrics,strict_matches

class FieldBenchmarkTests(unittest.TestCase):
    def article(self,t):
        return {'title':'Aster’s projects','admission':'admitted','artifact_sha256':'a'*64,
                'paragraphs':[{'id':i,'text':x,'locator':{'path':f'/p[{i}]'}} for i,x in enumerate(t,1)]}

    def test_adjacent_repeat_is_exact_and_no_skipping(self):
        a=self.article(['Aster raised cash.','Aster sold the plant.','Aster bought a lot.'])
        p,_=grouped_paragraphs(a)
        x={'xp':'P1-S1','vp':'P2-S1','op':'P2-S1','x':'Aster','v':'sold','o':'the plant','bridge':'Aster'}
        self.assertEqual(span_tuple(a,p,x)['actor']['passage_id'],'P1-S1')
        self.assertIsNone(span_tuple(a,p,{**x,'vp':'P3-S1','op':'P3-S1','v':'bought','o':'a lot'}))
        self.assertIsNone(span_tuple(a,p,{**x,'x':'Imaginary'}))

    def test_offset_boundaries_do_not_alias_inside_words(self):
        self.assertFalse(html_boundary('Asterium',0,5))
        self.assertTrue(html_boundary('Aster,',0,5))
        self.assertTrue(html_boundary('上海市企业',0,2))

    def test_direct_statement_requires_copy_and_quote_span(self):
        a=self.article(['“We sold the facility last week,” Aster said.','Plant photos show the repairs.'])
        p,_=grouped_paragraphs(a)
        x={'i':'P1-S1','s':'Aster','t':'the facility','q':'We sold the facility last week',
           'm':'direct_statement','z':'completed'}
        with patch('news_independent_fields.request',return_value=({'d':[x,{**x,'q':'the facility was sold'}]},{'status':'ok'})):
            r=decide_claims(a,p,18088)
        self.assertEqual(len(r['predictions']),1)
        self.assertEqual(r['rejected'],['non_exact_proposition'])

    def test_claim_matching_checks_status_and_cannot_double_credit(self):
        x={'i':'P1-S1','s':'Aster','q':'We sold the facility last week','m':'direct_statement','z':'completed'}
        ref={'paragraphs':'1','speaker':'Aster','anchor':'sold the facility','voice':'direct_statement','status':'completed'}
        self.assertEqual(strict_matches({},[x,x,{**x,'z':'forecast'}],[ref]),{0:0})

    def test_tone_wrong_cue_and_missing_target_are_uncertain(self):
        with patch('news_independent_fields.request',return_value=({'T1':{'k':'positive','w':'strong'},
                        'T2':{'k':'positive','w':'excellent'}},{'status':'ok'})):
            result=tone([{'claim':'It was an excellent result.','target':'the study'},
                         {'claim':'It was an excellent result.','target':''}],18088)
        self.assertEqual({v['k'] for v in result['values'].values()},{'uncertain'})
        metrics=tone_metrics([{'gold':'negative','pred':'uncertain'},{'gold':'neutral','pred':'neutral'}])
        self.assertEqual(metrics['macro_f1'],.5)
        self.assertIn('mixed',metrics['not_represented'])

if __name__=='__main__':unittest.main()
