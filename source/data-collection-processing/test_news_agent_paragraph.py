import unittest
from types import SimpleNamespace as Word

from news_agent_paragraph import (checked_thesis,dependency_subjects,evaluate_agents,evidence_packet,
    grouped_paragraphs,sector_vote)


class ArticleTests(unittest.TestCase):
    def test_subject_keeps_passive_voice_and_exact_span(self):
        words=[Word(id=1,text='Aster',upos='PROPN',head=2,deprel='nsubj:pass',start_char=0,end_char=5),
               Word(id=2,text='acquired',upos='VERB',head=0,deprel='root',start_char=6,end_char=14)]
        doc=Word(sentences=[Word(words=words)])
        it=list(dependency_subjects(doc,'Aster acquired'))
        self.assertEqual(it[0]['subject'],'Aster')
        self.assertEqual(it[0]['predicate'],'acquired')
        self.assertEqual(it[0]['grammatical_role'],'passive_subject')

    def article(self):
        return {'title':'Synthetic data','artifact_sha256':'a'*64,
                'paragraphs':[dict(id=i,text=t,locator={'path':f'/p[{i}]','quoted':q})
                              for i,t,q in [(1,'Aster reported three test results.',False),
                                            (2,'Aster said the release was imminent.',True),
                                            (3,'Lily opened a new office.',False)]]}

    def test_tone_and_thesis_independent_and_quote_not_author_tone(self):
        art=self.article()
        raw={'language':'en','subjects':[],'model_candidates':{'agents':[
             dict(name='Aster',kind='company',verb='reported',passage_id='P1-S1',thesis='Aster reported three test results.',
                  tone='positive',tone_passage_id='P2-S1')]}}
        cfg=dict(agent_mode='llm',require_dependency_if_available=False,allow_llm_only_subject=True,min_english=.6,min_nonneutral_weight=0)
        row=evaluate_agents(art,raw,cfg,lambda _:('en',1))['agents'][0]
        self.assertEqual(row['tone']['label'],'uncertain')
        self.assertEqual(row['thesis']['text'],'Aster reported three test results.')
        self.assertEqual(row['evidence']['passage_id'],'P1-S1')
        self.assertEqual(row['grammatical_role'],'model_subject_candidate')

    def test_no_false_reference_and_packet_preserves_original(self):
        a=self.article()
        p,_=grouped_paragraphs(a)
        packet=evidence_packet(a,p,[])
        self.assertEqual(packet['body']['P1-S1']['text'],a['paragraphs'][0]['text'])
        self.assertTrue(packet['body']['P2-S1']['quoted'])
        cfg=dict(agent_mode='llm', require_dependency_if_available=False,allow_llm_only_subject=True,min_english=.6,min_nonneutral_weight=0)
        res=evaluate_agents(a,{'language':'en','subjects':[],'model_candidates':{'agents':[{
              'name':'Lily','verb':'reported','passage_id':'P1-S1','thesis':'','kind':'unknown'}]}},cfg)
        self.assertEqual(res['agents'],[])
        self.assertEqual(res['rejected_agents'][0]['reason'],'subject_or_predicate_not_exact')

    def test_duplicate_paragraph_does_not_outvote_two_distinct_paragraphs(self):
        def row(i,top,x):
            return {'paragraph':i,'duplicate_key':x,'shortlist':[
                dict(section=top,score=.88,relative_weight=.12,passage_id=f'P{i}-S1',quoted=False),
                dict(section='T',score=.80,relative_weight=.06,passage_id=f'P{i}-S1',quoted=False)]}
        rows=[row(1,'A','same'),row(2,'A','same'),row(3,'A','same'),
              row(4,'B','different1'),row(5,'B','different2')]
        cfg=dict(isic_min_similarity=0,isic_min_margin=0,isic_deduplicate=True,isic_quote_guard=False,
                 isic_min_primary_votes=1,isic_min_secondary_votes=2)
        out=sector_vote(rows,cfg)
        self.assertEqual(out['primary']['section'],'B')
        self.assertEqual(out['primary']['votes'],2)
        self.assertEqual(out['secondary'],[])
        self.assertEqual(out['paragraph_votes'][1]['not_counted_reason'],'repeated_text')

    def test_selected_claim_must_not_add_numeric_detail(self):
        cfg=dict(thesis_numbers_must_match=True,thesis_require_attribution_on_quotes=True)
        self.assertEqual(checked_thesis('The issuer recorded 29 new holdings.','The issuer added to its holdings.',False,cfg),
                         'number_not_in_selected_body_passage')
        self.assertEqual(checked_thesis('The issuer now has 29 positions.','I said we have 29 positions.',True,cfg),
                         'quote_requires_speaker_attribution')
        self.assertIsNone(checked_thesis('The issuer said it has 29 positions.','I said we have 29 positions.',True,cfg))


if __name__=='__main__':
    unittest.main()
