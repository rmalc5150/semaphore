import unittest

from news_calibration import evidence_policy
from news_calibration_rules import check_editorial_roundup, check_issuer_activity, repair_dateline_mentions
from news_isic_benchmark import numbered_passages
from news_joint_model import checked_entities, checked_fields, anchor
from news_shared_entity_model import check_company_basis
from score_news_calibration import exact_entity_target


class CalibrationGuards(unittest.TestCase):
    def labelled(self, lines, section, activity, reason, title='Aster Chips: quarterly earnings', entities=()):
        art={'title':title,'artifact_sha256':'b'*64,'paragraphs':[
            {'id':i,'text':s,'locator':{'path':f'/p[{i}]','quoted':False}} for i,s in enumerate(lines,1)]}
        p=numbered_passages(art)
        q={'industry':{'candidate_section':section,'candidate_activity':activity,
                       'candidate_scope':'object','model_reason':reason,
                       'model_status':'anchored_candidate','evidence':anchor(art,p,'P1-S1')},
           'entities':{'accepted':[]}}
        mentions=checked_entities([{'name':v,'kind':t,'passage_id':'P1-S1'} for v,t in entities],
                                  art,p,earliest_exact_span=True)
        q['entities']['accepted']=[{**v,'mention_ref':f'M{i}'}
                                   for i,v in enumerate(mentions['accepted'],1)]
        return art,q

    def setUp(self):
        body = [
            ('Dream Labs上线。Dream Labs提供服务。', False),
            ('“We are changing everything,” the CEO said.', False),
            ('The firm posted revenue. Analysts had published their estimates.', False),
            ('By clicking Submit you agree to the terms.', False),
            ('Some reported detail.', True),
        ]
        self.article = dict(artifact_sha256='a'*64, paragraphs=[
            dict(id=i,text=text,locator=dict(path=f'/p[{i}]',quoted=quoted))
            for i,(text,quoted) in enumerate(body,1)])
        self.passages = numbered_passages(self.article)

    def test_retains_original_ids_and_separates_quote_led_passages(self):
        got=evidence_policy(self.passages)
        self.assertNotIn('P4-S1',got)
        self.assertTrue(got['P2-S1']['locator']['quoted'])
        self.assertTrue(got['P5-S1']['locator']['quoted'])
        self.assertFalse(self.passages['P2-S1']['locator']['quoted'])
        self.assertEqual(got['P3-S1'],self.passages['P3-S1'])

    def test_continued_quote_keeps_attribution_on_later_spans(self):
        p={'P1-S1':{'text':'“We will thrive,” the CEO said. “A long quotation',
                    'paragraph':1,'locator':{'quoted':False}},
           'P1-S2':{'text':'continues to this closing marker.”',
                    'paragraph':1,'locator':{'quoted':False}},
           'P2-S1':{'text':'The company published results.',
                    'paragraph':2,'locator':{'quoted':False}}}
        self.assertFalse(evidence_policy(p)['P1-S2']['locator']['quoted'])
        check=evidence_policy(p,continued_quotes=True)
        self.assertTrue(check['P1-S2']['locator']['quoted'])
        self.assertFalse(check['P2-S1']['locator']['quoted'])

    def test_bilingual_repeat_gets_first_exact_span_only_when_enabled(self):
        q={'name':'Dream Labs','kind':'company','passage_id':'P1-S1'}
        self.assertEqual(checked_entities([q],self.article,self.passages)['rejected'],1)
        self.assertTrue(exact_entity_target('Dream Labs',self.passages['P1-S1']['text']))
        r=checked_entities([q,q],self.article,self.passages,earliest_exact_span=True)
        self.assertEqual(len(r['accepted']),1)
        e=r['accepted'][0]['evidence']
        self.assertEqual(e['quote_original'],'Dream Labs')
        self.assertEqual(e['locator']['extracted_char_start'],0)
        self.assertEqual(e['locator']['extracted_char_end'],10)
        nonstandalone={**q,'name':'ream Labs'}
        caps={'name':'Drea','kind':'company','passage_id':'P1-S1'}
        self.assertEqual(checked_entities([nonstandalone,caps],self.article,self.passages,
                                          earliest_exact_span=True)['rejected'],2)

    def test_main_claim_can_have_quote_but_tone_and_framing_cannot(self):
        score=lambda x:('en',.98)
        q={'thesis':{'text':'The company promises radical changes','passage_id':'P2-S1'},
           'tone':{'label':'positive','passage_id':'P2-S1'},
           'framing':{'text':'Emphasis on a radical change','passage_id':'P2-S1'}}
        r=checked_fields(q,self.article,evidence_policy(self.passages),score,author_framing_only=True)
        self.assertEqual(r['thesis']['status'],'anchored_candidate')
        self.assertEqual(r['tone']['status'],'rejected')
        self.assertEqual(r['framing']['status'],'rejected')

    def test_named_focal_repair_does_not_infer_an_identity(self):
        label={'model_status':'anchored_candidate','evidence':anchor(self.article,self.passages,'P1-S1')}
        href={'kind':'named_company_activity','ref':'','company_name':'Dream Labs','passage_id':'P3-S1'}
        inv=[]
        old=check_company_basis(href,self.article,self.passages,inv,label)
        self.assertEqual(old['status'],'unresolved_required')
        got=check_company_basis(href,self.article,self.passages,inv,label,exact_repair=True)
        self.assertEqual(got['status'],'staged_missing')
        self.assertEqual(got['company_passage_id'],'P1-S1')
        self.assertEqual(got['company_locator_repair']['model_passage_id'],'P3-S1')
        self.assertEqual(inv[0]['surface_text'],'Dream Labs')
        self.assertNotIn('entity_id',inv[0])
        res=check_company_basis({**href,'company_name':'Imagined Firm'},self.article,self.passages,
                                inv,label,exact_repair=True)
        self.assertEqual(res['status'],'unresolved_required')

    def test_earnings_only_recovery_needs_explicit_operation_and_named_issuer(self):
        en=['Aster Chips posted quarterly earnings.','The chipmaker reported sales.']
        a,q=self.labelled(en,'L','Report earnings','Earnings release',entities=[('Aster Chips','company')])
        guarded=check_issuer_activity(q,a,{'C':'Manufacturing'})
        self.assertEqual(guarded['industry']['candidate_scope'],'actor')
        self.assertEqual(guarded['industry']['candidate_section'],'C')
        self.assertEqual(guarded['industry']['evidence']['passage_id'],'P2-S1')
        self.assertEqual(guarded['focal']['company_passage_id'],'P1-S1')
        self.assertEqual(check_issuer_activity({**q,'entities':{}},a,{'C':'Manufacturing'})
                         ['industry']['model_status'],'held_for_activity_evidence')
        en[1]='The chipmaker began trading on Nasdaq.'
        a,q=self.labelled(en,'L','Report earnings and listing','The issuer began trading after earnings.',
                         entities=[('Aster Chips','company')])
        self.assertIs(check_issuer_activity(q,a,{'C':'Manufacturing'}),q)

    def test_roundup_and_dateline_require_explicit_source_cues(self):
        a,q=self.labelled(['Our roundup covers a range of industries.'],'J','Publishing a list','Editorial roundup')
        self.assertEqual(check_editorial_roundup(q,a)['industry']['model_status'],'abstained')
        a,q=self.labelled(['A publisher announced a new product line.'],'J','Publishing trade periodicals','Media business')
        self.assertIs(check_editorial_roundup(q,a),q)
        a,q=self.labelled(['YORK, England (AP) — YORK, England (AP) — Aster Chips posted earnings.'],
                         'L','Reporting earnings','Earnings',entities=[('YORK','company'),('Aster Chips','company')])
        self.assertEqual(repair_dateline_mentions(q,a)['entities']['accepted'][0]['entity_type'],'place')
        self.assertEqual(q['entities']['accepted'][0]['entity_type'],'organization')

if __name__=='__main__':
    unittest.main()
