"""Check that two news calls share one typed intake and cannot create a second list."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from metadata_multipass import Multipass
from metadata_profile_runner import digest, process
from news_entity_intake import candidate_rows
from news_isic_benchmark import MODEL, numbered_passages, taxonomy
from news_shared_entity_model import VERSION, check_company_basis, check_labels, inspect_shared
from test_metadata_multipass import RAW, SOURCE, URL

BODY = {'title':'Acme begins trading','admission':'admitted','artifact_sha256':'a'*64,'paragraphs':[
    {'id':1,'text':'Acme Robotics began trading under the ticker “AGLT.”','locator':{'path':'/p[1]'}},
    {'id':2,'text':'Beta Tools makes hand tools. Beta Tools reported a new line.','locator':{'path':'/p[2]'}},
]}
INDUSTRY={'scope':'object','section':'L','activity':'Traded securities','passage_id':'P1-S1','reason':'Listing.'}
SEM={'thesis':{'text':'Acme Robotics began publicly trading its shares.','passage_id':'P1-S1'},
     'tone':{'label':'neutral','passage_id':'P1-S1'},'framing':{'text':'Focuses on the market debut.','passage_id':'P1-S1'}}
NONE={'kind':'activity_only','ref':'','company_name':'','passage_id':''}
COMPANY={**NONE,'kind':'named_company_activity','company_name':'Acme Robotics','passage_id':'P1-S1'}


def english(_):
    return 'en',.99


def completion(value):
    return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps(value)}}]}


class SharedEntityModelTests(unittest.TestCase):
    def run_calls(self,basis,entities=None,industry=None):
        if entities is None:
            entities=[{'name':'Acme Robotics','kind':'company','passage_id':'P1-S1'},
                      {'name':'AGLT','kind':'product','passage_id':'P1-S1'}]
        if industry is None:
            industry=INDUSTRY
        post=Mock(side_effect=[{'tokens':[0]},completion({'semiotics':SEM,'entities':entities}),
                               {'tokens':[0]},completion({'primary':{'industry':industry,'basis':basis},'secondary':[]})])
        categories,guide,_=taxonomy()
        with patch('news_joint_model.local_request',post),patch('news_shared_entity_model.local_request',post):
            output=inspect_shared(BODY,MODEL,18086,categories,guide,english)
        return output,post

    def test_isic_receives_exactly_the_validated_semiotic_inventory(self):
        result,post=self.run_calls({**COMPANY,'ref':'M1'})
        self.assertEqual(result['method'],VERSION)
        self.assertEqual(result['completion_calls'],2)
        self.assertEqual(result['semiotic_inventory_count'],2)
        self.assertEqual((result['focal']['status'],result['focal']['reference']),('reused','M1'))
        self.assertEqual(result['focal']['company_evidence']['passage_id'],'P1-S1')
        self.assertEqual(len(result['entities']['accepted']),2)
        sem=post.call_args_list[1].args[1]
        isic=post.call_args_list[3].args[1]
        sem_input=json.loads(sem['messages'][1]['content'])
        isic_input=json.loads(isic['messages'][1]['content'])
        self.assertEqual(sem_input['body'],isic_input['body'])
        self.assertIn('entities',sem['response_format']['schema']['properties'])
        self.assertNotIn('entities',isic['response_format']['schema']['properties'])
        self.assertEqual([m['ref'] for m in isic_input['shared_mentions']],['M1','M2'])
        ticker=isic_input['shared_mentions'][1]
        self.assertEqual((ticker['name'],ticker['type'],ticker['subtype']),
                         ('AGLT','financial_listing','exchange_listing'))

    def test_missing_focal_entity_only_appends_one_validated_mention(self):
        result,_=self.run_calls({**NONE,'kind':'named_company_activity','company_name':'Beta Tools','passage_id':'P2-S1'},
                               industry={**INDUSTRY,'section':'C','activity':'Makes hand tools','passage_id':'P2-S1'})
        self.assertEqual((result['focal']['status'],result['focal']['reference']),('staged_missing','M3'))
        gap=result['entities']['accepted'][-1]
        self.assertEqual((gap['surface_text'],gap['mention_source']),('Beta Tools','isic_focal_gap'))
        self.assertEqual(gap['evidence']['locator']['extracted_char_start'],0)
        repeated,_=self.run_calls(COMPANY)
        self.assertEqual((repeated['focal']['status'],repeated['focal']['reference']),('reused','M1'))
        self.assertEqual(len(repeated['entities']['accepted']),2)

    def test_hold_bad_reference_and_unanchored_company_name(self):
        for response in ({**COMPANY,'company_name':'Nonexistent','passage_id':'P2-S1'},
                         {**COMPANY,'company_name':'AGLT','ref':'M2'}):
            result,_=self.run_calls(response)
            self.assertEqual(result['focal']['status'],'unresolved_required')
            self.assertEqual(result['industry']['model_status'],'held_for_focal_basis')
            self.assertEqual(result['held_industry']['candidate_section'],'L')
            self.assertEqual(len(result['entities']['accepted']),2)

    def test_wrong_reference_is_never_used_but_valid_original_name_is_recovered(self):
        result,_=self.run_calls({**COMPANY,'ref':'M2'})
        self.assertEqual(result['focal']['reference'],'M1')
        self.assertEqual(result['focal']['ignored_reference'],'M2')
        result,_=self.run_calls({**COMPANY,'company_name':'Beta Tools','passage_id':'P2-S1','ref':'M1'})
        self.assertEqual(result['focal']['status'],'staged_missing')
        self.assertEqual(result['focal']['ignored_reference'],'M1')

    def test_company_reference_alone_requires_same_activity_passage(self):
        basis={**NONE,'kind':'named_company_activity','ref':'M1'}
        result,_=self.run_calls(basis)
        self.assertEqual(result['focal']['company_name'],'Acme Robotics')
        restricted,_=self.run_calls(basis,industry={**INDUSTRY,'passage_id':'P2-S1'})
        self.assertEqual(restricted['focal']['reason'],'company_reference_not_in_activity_passage')

    def test_an_activity_can_have_no_focal_entity(self):
        result,_=self.run_calls(NONE)
        self.assertEqual(result['focal']['status'],'not_needed')
        self.assertEqual(len(result['entities']['accepted']),2)

    def test_activity_only_cannot_hide_explicit_reliance_on_a_named_company(self):
        ind={**INDUSTRY,'reason':"Acme Robotics' business sector determines this label."}
        result,_=self.run_calls(NONE,industry=ind)
        self.assertEqual(result['industry']['model_status'],'held_for_focal_basis')
        self.assertEqual(result['focal']['reason'],'activity_only_rationale_names_inventory_organization')
        result,_=self.run_calls(NONE,entities=[],
                               industry={**INDUSTRY,'reason':"Beta Tools’ manufacturing activity is the basis.",
                                         'passage_id':'P2-S1'})
        self.assertEqual(result['focal']['reason'],'activity_only_rationale_contains_named_company_cue')

    def test_native_company_name_staged_on_repeated_original_script_occurrence(self):
        article={**BODY,'paragraphs':[{'id':1,'text':'博济医药提供研究服务。博济医药开展临床研究。','locator':{'path':'/p[1]'}}]}
        inventory=[]
        result=check_company_basis({**COMPANY,'company_name':'博济医药'},article,numbered_passages(article),inventory,
                                   {'model_status':'anchored_candidate'})
        self.assertEqual(result['status'],'staged_missing')
        self.assertEqual(inventory[0]['evidence']['locator']['extracted_char_start'],0)

    def test_translated_company_rationale_requires_original_company_proof(self):
        article={**BODY,'paragraphs':[{'id':1,'text':'博济医药开展临床研究。','locator':{'path':'/p[1]'}}]}
        pmap=numbered_passages(article)
        from news_isic_benchmark import validate_passage
        industry=validate_passage({**INDUSTRY,'reason':"Boji Medicine's provision of clinical research services."},
                                  article,taxonomy()[0],pmap)
        inventory=[]
        result=check_company_basis(NONE,article,pmap,inventory,industry)
        self.assertEqual(result['reason'],'activity_only_rationale_requires_original_company_evidence')
        self.assertEqual(inventory,[])

    def test_abstention_requires_neither_focal_name_nor_registry_link(self):
        result,_=self.run_calls({**NONE,'kind':'abstention'},industry={
            'scope':'abstain','section':'','activity':'','reason':'No single activity.','passage_id':''})
        self.assertEqual(result['industry']['model_status'],'abstained')
        self.assertEqual(result['focal']['basis'],'abstention')

    def test_object_is_primary_and_two_secondaries_have_independent_evidence(self):
        article={**BODY,'paragraphs':[*BODY['paragraphs'],
            {'id':3,'text':'The site generates electricity for the grid.','locator':{'path':'/p[3]'}}]}
        entries=[
            {'basis':{**NONE,'kind':'named_company_activity','company_name':'Beta Tools','passage_id':'P2-S1'},
             'industry':{**INDUSTRY,'scope':'actor','section':'C','activity':'Tool manufacturing','passage_id':'P2-S1'}},
            {'basis':NONE,'industry':INDUSTRY},
            {'basis':NONE,'industry':{**INDUSTRY,'section':'D','activity':'Electricity generation','passage_id':'P3-S1'}},
        ]
        inventory=[]
        result=check_labels({'primary':entries[0],'secondary':entries[1:]},article,
                           numbered_passages(article),inventory,taxonomy()[0])
        self.assertEqual(result['industry']['candidate_section'],'L')
        self.assertEqual(result['input_rank'],2)
        self.assertEqual([x['industry']['candidate_section'] for x in result['secondary']],['D','C'])
        self.assertEqual([x['industry']['evidence']['passage_id'] for x in result['secondary']],['P3-S1','P2-S1'])
        self.assertEqual(result['secondary'][1]['focal']['status'],'staged_missing')
        self.assertEqual(len(inventory),1)

    def test_invalid_and_duplicate_secondaries_do_not_stage_entities_or_erase_primary(self):
        label={'basis':NONE,'industry':INDUSTRY}
        extras=[{'basis':COMPANY,'industry':INDUSTRY},
                {'basis':{**COMPANY,'company_name':'Invented'},'industry':{**INDUSTRY,'section':'C','activity':'Making goods'}}]
        inventory=[]
        result=check_labels({'primary':label,'secondary':extras},BODY,numbered_passages(BODY),inventory,taxonomy()[0])
        self.assertEqual(result['industry']['candidate_section'],'L')
        self.assertEqual(result['secondary'],[])
        self.assertEqual(inventory,[])
        self.assertEqual([r['reason'] for r in result['rejected_labels']],
                         ['duplicate_section_or_activity','company_name_not_in_nominated_passage'])
        with self.assertRaisesRegex(ValueError,'invalid_primary_or_secondary_shape'):
            check_labels({'primary':label,'secondary':extras+[label]},BODY,numbered_passages(BODY),[],taxonomy()[0])

    def test_abstention_does_not_infer_label_from_extra_or_stage_company(self):
        abstain={'basis':{**NONE,'kind':'abstention'},'industry':{
            'scope':'abstain','section':'','activity':'','reason':'No supported activity.','passage_id':''}}
        inventory=[]
        result=check_labels({'primary':abstain,'secondary':[{'basis':COMPANY,'industry':INDUSTRY}]},
                            BODY,numbered_passages(BODY),inventory,taxonomy()[0])
        self.assertEqual(result['industry']['model_status'],'abstained')
        self.assertEqual(result['secondary'],[])
        self.assertEqual(inventory,[])

    @patch('news_shared_entity_model.inspect_shared')
    def test_profile_emits_stable_reference_and_stages_one_intake_row(self,run_model):
        nlp=SimpleNamespace(model=MODEL,port=18086,model_attempts=0,
                            engine=SimpleNamespace(language_score=english),
                            parse_segment=lambda *_:SimpleNamespace(sentences=[]),
                            enrich=lambda *_args,**_kwargs:None)
        def result(article,*_):
            passages=numbered_passages(article)
            from news_joint_model import checked_entities
            from news_isic_benchmark import validate_passage
            match=next(k for k,p in passages.items() if 'Acme Robotics Inc' in p['text'])
            entities=checked_entities([{'name':'Acme Robotics Inc','kind':'company','passage_id':match}],article,passages)
            inventory=[{**m,'mention_ref':'M1','mention_source':'semiotic_inventory'} for m in entities['accepted']]
            industry=validate_passage({**INDUSTRY,'passage_id':match},article,taxonomy()[0],passages)
            secondary=validate_passage({**INDUSTRY,'section':'D','activity':'Power generation',
                                        'passage_id':match},article,taxonomy()[0],passages)
            return {'method':VERSION,'status':'validated_fields','completion_calls':2,'seconds':.2,
                    'semiotic_inventory_count':1,'passages':len(passages),'paragraphs':len(article['paragraphs']),
                    'semiotic_completion_calls':1,'isic_completion_calls':1,
                    'industry':industry,'focal':{'status':'reused','reference':'M1','basis':'named_company_activity',
                                                 'company_name':'Acme Robotics Inc','company_passage_id':match},
                    'secondary':[{'industry':secondary,'focal':{'status':'not_needed','basis':'activity_only'}}],
                    'semiotics':{},'entities':{'accepted':inventory,'rejected':0}}
        run_model.side_effect=result
        output=process(SOURCE,RAW,dict(profile_id='ME-01@1.1.0',original_attested=True,raw_source_url=URL),
                       expected_sha=digest(RAW),multipass=Multipass(shared_entity_news_model=True),nlp=nlp)
        run_model.assert_called_once()
        self.assertEqual(output['isic_section'],'D')
        self.assertEqual(output['publication']['status'],'not_published')
        mention,=output['entity_model_mentions']
        self.assertEqual(output['isic_model_candidate']['focal_mention_id'],mention['mention_id'])
        self.assertEqual(output['isic_model_candidate']['assignment_basis_kind'],'named_company_activity')
        self.assertEqual(output['isic_model_primary'],output['isic_model_candidate'])
        other,=output['isic_model_secondary']
        self.assertEqual((other['section'],other['classification_role']),('D','secondary_activity'))
        ids={r['evidence_id'] for r in output['evidence']}
        self.assertIn(other['evidence_id'],ids)
        self.assertEqual(output['shared_entity_model_trace']['isic_focal_status'],'reused')
        row,=candidate_rows({'record_output':output,'status':'processed_partial'})
        self.assertEqual(row[0],mention['mention_id'])
        self.assertIsNone(row[13])
        self.assertTrue(row[11].endswith('/semiotic_inventory'))


if __name__=='__main__':
    unittest.main()
