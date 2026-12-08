import unittest

from complete_news_central_registry import company_match, verify_trade_label
from news_agent_paragraph import grouped_paragraphs
from news_central_activity import activities, as_time, collect_mentions, declarations, fallback, registry_link, windows
from report_news_central_activity import grade_declaration, grade_isic, verify

class CentralActivityTests(unittest.TestCase):
    def setUp(self):
        self.a={'title':'A fund makes a trade','source_key':'test','artifact_sha256':'a'*64,
                'available_at':'2026-12-08T00:00:00+00:00','paragraphs':[
                    {'id':1,'text':'Aster Fund sold shares of Beryl Industries.','locator':{'path':'/p[1]'}},
                    {'id':2,'text':'“Beryl Industries is exceptionally well-run,” Imani Chen said.',
                     'locator':{'path':'/p[2]'}},
                    {'id':3,'text':'The regulator will consider a license next year.','locator':{'path':'/p[3]'}}]}
        self.pp,_=grouped_paragraphs(self.a)
        self.binding={'test':{'code':'J','reference':'fixed source registry'}}
        self.registry={'aster fund':[{'entity_uuid':'3862468a-f7d3-46c1-aaf7-ec60c53cd482','entity_type':'organization',
                    'verification':'verified','identity_reference':'verified name proof',
                    'isic_revision':5,'isic_status':'verified','isic_basis':'self_reported','isic_section':'L',
                    'known_at':'2025-01-01T00:00:00+00:00','isic_assertion_id':'industry-1','isic_reference':'filing'}]}
        self.act={'p':'P1-S1','x':'Aster Fund','v':'sold','o':'shares of Beryl Industries','f':'primary'}
        self.named=[{'p':'P1-S1','n':'Aster Fund','k':'fund','r':'actor'},
                    {'p':'P1-S1','n':'Beryl Industries','k':'company','r':'object'},
                    {'p':'P2-S1','n':'Imani Chen','k':'person','r':'speaker'}]
        self.d={'p':'P2-S1','q':'Beryl Industries is exceptionally well-run.','s':'Imani Chen','sp':'',
                't':'Beryl Industries','tp':'','m':'direct_statement','z':'assertion','y':'positive',
                'w':'exceptionally well-run'}
    def capture(self,**v):
        return [{'ids':list(self.pp),'value':v}]
    def test_actor_action_object_exact_and_no_cross_passage_evidence(self):
        a,j=activities(self.a,self.pp,self.capture(a=[self.act,{**self.act,'x':'Imani Chen'}]))
        self.assertEqual(len(a),1)
        self.assertEqual(j['activity_parts_not_all_exact'],1)
        self.assertEqual(a[0]['parts']['object']['quote_original'],'shares of Beryl Industries')
    def test_grounded_speaker_and_target_not_article_voice(self):
        m,_=collect_mentions(self.a,self.pp,self.capture(e=self.named),[])
        rows,j=declarations(self.a,self.pp,self.capture(d=[self.d]),m,True)
        self.assertFalse(j)
        d=rows[0]
        self.assertEqual(d['speaker']['surface_text'],'Imani Chen')
        self.assertEqual(d['speaker']['mention_ref'],'M3')
        self.assertEqual(d['target']['surface_text'],'Beryl Industries')
        self.assertEqual(d['tone']['label'],'positive')
        r,_=declarations(self.a,self.pp,self.capture(d=[{**self.d,'m':'journalist_reporting'}]),m,True)
        self.assertIsNone(r[0]['speaker'])
        self.assertEqual(r[0]['tone']['label'],'uncertain')
    def test_missing_or_wrong_passage_is_not_a_speaker(self):
        rows,j=declarations(self.a,self.pp,self.capture(d=[{**self.d,'sp':'P1-S1'}]),[],True)
        self.assertFalse(rows)
        self.assertEqual(j['attributed_speech_has_no_exact_speaker'],1)
    def test_integrated_provenance_and_registry_precedence(self):
        acts,_=activities(self.a,self.pp,self.capture(a=[self.act]))
        m,_=collect_mentions(self.a,self.pp,self.capture(e=self.named),acts)
        for x in m:x['registry']=registry_link(x,self.registry)
        r=fallback(self.a,[],m,self.registry,self.binding)
        self.assertEqual(r['assignment_path'],'entity_registry')
        self.assertEqual(r['section'],'L')
        underdated={**self.a,'available_at':'2024-01-01T00:00:00+00:00'}
        self.assertEqual(fallback(underdated,acts,m,self.registry,self.binding)['assignment_path'],'source_registry')
        content={'section':'L','assignment_path':'document_text','evidence':acts[0]['evidence']}
        d,_=declarations(self.a,self.pp,self.capture(d=[self.d]),m,True)
        verify(self.a,{'activities':acts,'entity_mentions':m,'declarations':d,'isic':{'primary':content,'secondary':[]}})
        grade=grade_isic({'primary':r,'secondary':[]},[],{'primary':'L','primary_paragraphs':{1},'secondary':[]})
        self.assertEqual(grade['content_primary_correct'],0)
        self.assertEqual(grade['registry_fallbacks'],1)
    def test_windows_cover_the_complete_body(self):
        emitted=[k for w in windows(self.pp,40) for k in w]
        self.assertEqual(emitted,list(self.pp))
    def test_clear_targeted_tone_beats_neutral_only_if_correct_voice(self):
        m,_=collect_mentions(self.a,self.pp,self.capture(e=self.named),[])
        d,_=declarations(self.a,self.pp,self.capture(d=[self.d]),m,True)
        stats,_=grade_declaration(d,{'paragraphs':'2','speaker':'Imani Chen','target':'Beryl Industries',
                                'voice':'direct_statement','status':'assertion','tone':'positive'})
        self.assertEqual(stats['grounded_nonneutral_hits'],1)
        self.assertEqual(stats['always_neutral_tone_hits_same_targets'],0)

    def test_etf_guard_uses_evidenced_trade_and_keeps_original_label(self):
        a={**self.a,'title':'Aster ETF sold shares of Beryl Industries'}
        acts,_=activities(a,self.pp,self.capture(a=[self.act]))
        original={'section':'C','assignment_path':'document_text','evidence':acts[0]['evidence']}
        result={'isic':{'primary':original,'secondary':[]},'activities':acts}
        verify_trade_label(a,result)
        self.assertEqual(result['isic']['primary']['section'],'L')
        self.assertEqual(result['isic']['primary']['model_primary_before_check']['section'],'C')
        result={'isic':{'primary':original,'secondary':[]},'activities':[]}
        verify_trade_label(a,result)
        self.assertEqual(result['isic']['primary']['section'],'C')

    def test_company_registry_time_and_ambiguity(self):
        m={'surface_text':'ACME, INC.','entity_type':'organization','entity_subtype':'company'}
        r={'company_uuid':'a','observed_at':'2026-10-01T00:00:00Z','company_observed_at':'2026-09-01T00:00:00Z',
           'valid_from':None,'valid_to':None}
        before=as_time('2026-09-28T00:00:00Z');after=as_time('2026-10-03T00:00:00Z')
        self.assertIsNone(company_match(m,before,{'acme inc':[r]}))
        self.assertIsNone(company_match(m,after,{'acme inc':[r,{**r,'company_uuid':'b'}]}))
        self.assertEqual(company_match(m,after,{'acme inc':[r]})['company_uuid'],'a')

if __name__=='__main__':unittest.main()
