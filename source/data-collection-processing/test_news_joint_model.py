"""Check shared context, independent evidence lookups, and final ISIC isolation."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from metadata_multipass import Multipass
from metadata_profile_native import cell
from metadata_profile_runner import digest, process
from news_isic_benchmark import MODEL, numbered_passages, taxonomy
from news_joint_model import ENTITY_VERSION, checked_entities, checked_fields, inspect
from test_metadata_multipass import SOURCE, RAW, URL

ROW={'title':'Robots in factories','admission':'admitted','artifact_sha256':'a'*64,'paragraphs':[
    {'id':1,'text':'The company manufactures high precision robots.','locator':{'path':'/p[1]','quoted':False}},
    {'id':2,'text':'The author warns that factory production is under pressure.','locator':{'path':'/p[2]','quoted':False}},
    {'id':3,'text':'The factory works perfectly and everyone is pleased.','locator':{'path':'/p[3]','quoted':True}},
]}
INDUSTRY={'scope':'object','section':'C','activity':'Manufacturing robots','passage_id':'P1-S1','reason':'On making goods.'}
SEM={'thesis':{'text':'The company makes precision robots under difficult operating conditions.','passage_id':'P1-S1'},
     'tone':{'label':'negative','passage_id':'P2-S1'},
     'framing':{'text':'Frames production as operating under pressure.','passage_id':'P2-S1'}}


def english(_):
    return 'en',.99


class JointModelTests(unittest.TestCase):
    def mock_api(self,post,result):
        post.side_effect=[{'tokens':[0]},{'choices':[{'finish_reason':'stop','message':{'content':json.dumps(result)}}]}]

    @patch('news_joint_model.local_request')
    def test_one_completion_with_independent_passage_ids(self,post):
        categories,guide,_=taxonomy()
        self.mock_api(post,{'industry':INDUSTRY,'semiotics':SEM})
        out=inspect(ROW,MODEL,18086,categories,guide,english)
        self.assertEqual([c.args[0] for c in post.call_args_list],['/tokenize','/v1/chat/completions'])
        request=post.call_args.args[1]
        body=json.loads(request['messages'][1]['content'])
        self.assertEqual(body['body']['P1-S1'],ROW['paragraphs'][0]['text'])
        self.assertEqual(body['quoted_party_passages'],['P3-S1'])
        self.assertEqual(out['completion_calls'],1)
        self.assertEqual(out['industry']['candidate_section'],'C')
        self.assertEqual(out['semiotics']['thesis']['evidence']['passage_id'],'P1-S1')
        self.assertEqual(out['semiotics']['tone']['evidence']['passage_id'],'P2-S1')
        self.assertNotIn('token_counts',out)
        self.assertNotIn('P3-S1',request['response_format']['schema']['properties']['semiotics']['properties']['tone']
                         ['properties']['passage_id']['enum'])

    def test_quoted_tone_and_missing_framing_do_not_discard_thesis(self):
        broken={**SEM,'tone':{'label':'positive','passage_id':'P3-S1'},'framing':{'text':'','passage_id':''}}
        out=checked_fields(broken,ROW,numbered_passages(ROW),english)
        self.assertEqual(out['thesis']['status'],'anchored_candidate')
        self.assertEqual(out['tone']['status'],'rejected')
        self.assertEqual(out['framing']['status'],'abstained')

    @patch('news_joint_model.local_request')
    def test_optional_entities_are_in_the_same_completion_and_mapped_to_numeric_offsets(self,post):
        categories,guide,_=taxonomy()
        entities=[{'name':'Acme Robotics','kind':'company','passage_id':'P1-S1'},
                  {'name':'Jordan Rivera','kind':'person','passage_id':'P2-S1'}]
        article={**ROW,'paragraphs':[
            {'id':1,'text':'Last year Acme Robotics built a plant.', 'locator':{'path':'/p[1]'}},
            {'id':2,'text':'Jordan Rivera said the plant is open.', 'locator':{'path':'/p[2]'}},
            ROW['paragraphs'][2],
        ]}
        self.mock_api(post,{'industry':INDUSTRY,'semiotics':SEM,'entities':entities})
        out=inspect(article,MODEL,18086,categories,guide,english,include_entities=True)
        self.assertEqual(out['method'],ENTITY_VERSION)
        self.assertEqual(out['completion_calls'],1)
        first,second=out['entities']['accepted']
        self.assertEqual((first['entity_type'],first['entity_subtype']),('organization','company'))
        self.assertEqual(second['entity_type'],'person')
        loc=first['evidence']['locator']
        self.assertEqual(article['paragraphs'][0]['text'][loc['extracted_char_start']:loc['extracted_char_end']],
                         'Acme Robotics')
        self.assertNotIn('entity_id',first)

    def test_entity_tokens_cannot_match_an_invented_name_or_partial_word(self):
        example={'title':'Facilities','artifact_sha256':'a'*64,'paragraphs':[
            {'id':1,'text':'GammaPlant at River City closed.','locator':{'path':'/p[1]'}}]}
        out=checked_entities([{'name':'Plant','kind':'company','passage_id':'P1-S1'},
                              {'name':'Invented','kind':'company','passage_id':'P1-S1'}],
                             example,numbered_passages(example))
        self.assertEqual(out,{'accepted':[],'rejected':2})

    @patch('news_joint_model.local_request')
    def test_invalid_industry_does_not_discard_semiotics(self,post):
        categories,guide,_=taxonomy()
        self.mock_api(post,{'industry':{**INDUSTRY,'section':'24'},'semiotics':SEM})
        out=inspect(ROW,MODEL,18086,categories,guide,english)
        self.assertEqual(out['industry']['model_status'],'rejected_or_failed')
        self.assertEqual(out['semiotics']['framing']['status'],'anchored_candidate')

    @patch('news_joint_model.local_request')
    def test_over_context_and_unadmitted_no_completion(self,post):
        categories,guide,_=taxonomy()
        post.return_value={'tokens':[0]*11500}
        out=inspect(ROW,MODEL,18086,categories,guide,english)
        self.assertEqual(out['status'],'not_run_article_exceeds_context')
        self.assertEqual(out['completion_calls'],0)
        post.reset_mock()
        out=inspect({**ROW,'admission':'blocked'},MODEL,18086,categories,guide,english)
        self.assertEqual(out['status'],'not_run_original_not_admitted')
        post.assert_not_called()

    @patch('news_joint_model.inspect')
    def test_maps_to_real_profile_and_never_overwrites_existing_rules(self,inspect_model):
        template=SimpleNamespace(model=MODEL,port=18086,model_attempts=0,
                            engine=SimpleNamespace(language_score=english),
                            parse_segment=lambda *_:SimpleNamespace(sentences=[]))
        def deterministic(env,_source,prose,_stable,**_kwargs):
            self.assertIsNone(template.model)
            for k,val in [('token_counts',[{'normalized_token':'battery','count':1}]),
                          ('role_counts',[{'grammatical_role':'subject','count':1}])]:
                env.assign(k,val,status='deterministically_derived',evidence=[env.evidence(prose[0])])
        template.enrich=deterministic
        def example(article,*_,**_kwargs):
            passages=numbered_passages(article)
            from news_isic_benchmark import validate_passage
            candidates=checked_fields(SEM,article,passages,english)
            industry=validate_passage({**INDUSTRY,'section':'L','activity':'Bank lending'},article,taxonomy()[0],passages)
            return {'industry':industry,'semiotics':candidates,'status':'validated_fields','completion_calls':1,
                    'method':ENTITY_VERSION,'entities':{'accepted':[],'rejected':0},
                    'seconds':1.0,'passages':len(passages),'paragraphs':len(article['paragraphs'])}
        inspect_model.side_effect=example
        out=process(SOURCE,RAW,dict(profile_id='ME-01@1.1.0',original_attested=True,raw_source_url=URL),
                    expected_sha=digest(RAW),multipass=Multipass(joint_news_model=True),nlp=template)
        inspect_model.assert_called_once()
        self.assertEqual(template.model_attempts,1)
        self.assertEqual(out['isic_section'],'D')
        self.assertEqual(out['isic_model_candidate']['section'],'L')
        self.assertNotEqual(out['english_thesis']['evidence_id'],out['tone']['evidence_id'])
        self.assertEqual(out['joint_news_model_trace']['completion_calls'],1)
        self.assertEqual(out['token_counts'][0]['normalized_token'],'battery')
        self.assertEqual(out['role_counts'][0]['grammatical_role'],'subject')
        self.assertEqual(out['publication']['status'],'not_published')
        ids={e['evidence_id'] for e in out['evidence']}
        self.assertTrue(all(set(f['evidence_ids'])<=ids for f in out['field_records']))


if __name__=='__main__':
    unittest.main()
