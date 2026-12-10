"""Test admission-facing invariants and the classifier's evidence validation."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from news_isic_benchmark import (
    DEFAULT_EVIDENCE_MODE, classify, numbered_passages, report, taxonomy, validate_passage, validate_quote,
)

BODY = 'The company plans to manufacture battery cells in a new factory.'
CASE = dict(observation_id='x', source_key='people_rss', admission='admitted', title='Battery factory',
            artifact_sha256='a'*64, paragraphs=[dict(id=1,text=BODY,locator={'path':'/p[1]'})])
OK = dict(scope='object',section='C',activity='Manufacturing battery cells',paragraph=1,
          quote='manufacture battery cells',reason='The lead describes making goods.')


class NewsIsicBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.categories,self.guide,self.digest=taxonomy()

    def test_official_section_set(self):
        self.assertEqual(len(self.categories),22)
        self.assertIn('Manufacturing',self.categories['C'])
        self.assertIn('Financial',self.categories['L'])
        self.assertIn('technical',self.categories['N'])

    def test_quote_gets_reversible_original_offset(self):
        value=validate_quote(OK,CASE,self.categories)
        e=value['evidence']
        a,b=e['locator']['extracted_char_start'],e['locator']['extracted_char_end']
        self.assertEqual((value['candidate_scope'],BODY[a:b]),('object',OK['quote']))

    def test_title_hallucination_ambiguous_and_division_rejected(self):
        for edit in (dict(paragraph=0),dict(quote='invented text'),dict(section='01')):
            with self.assertRaises(ValueError):
                validate_quote({**OK,**edit},CASE,self.categories)
        with self.assertRaises(ValueError):
            validate_quote(OK,{**CASE,'paragraphs':[dict(CASE['paragraphs'][0],text=BODY+' '+BODY)]},self.categories)

    def test_abstention_cannot_sneak_in_a_section(self):
        skip=dict(scope='abstain',section='',paragraph=0,quote='',activity='',reason='No economic activity.')
        self.assertEqual(validate_quote(skip,CASE,self.categories)['model_status'],'abstained')
        with self.assertRaises(ValueError):
            validate_quote({**skip,'section':'J'},CASE,self.categories)

    def test_numbered_passage_recovers_offsets_even_with_repeated_text(self):
        paragraphs = [dict(id=i,text='  '+BODY+'  ',locator={'path':f'/p[{i}]'}) for i in (1,2)]
        source = {**CASE,'paragraphs':paragraphs}
        passages = numbered_passages(source)
        self.assertEqual(list(passages), ['P1-S1', 'P2-S1'])
        answer = {k:v for k,v in OK.items() if k not in {'paragraph','quote'}}
        evidence = validate_passage({**answer,'passage_id':'P2-S1'},source,self.categories,passages)['evidence']
        self.assertEqual((evidence['paragraph'], evidence['locator']['path'], evidence['quote_original']),
                         (2,'/p[2]',BODY))
        self.assertEqual(evidence['locator']['extracted_char_start'],2)
        with self.assertRaisesRegex(ValueError,'passage_id_not_in_submitted_body'):
            validate_passage({**answer,'passage_id':'P9-S7'},source,self.categories,passages)

    def test_numbered_spans_cover_long_multilingual_original(self):
        body='已经制造电池。产品仍在销售。'*80 + ' ' + BODY
        passages = numbered_passages({**CASE,'paragraphs':[dict(id=1,text=body,locator={'path':'/p[1]'})]})
        previous = 0
        for part in passages.values():
            a,b = (part['locator'][k] for k in ('extracted_char_start','extracted_char_end'))
            self.assertFalse(body[previous:a].strip())
            self.assertEqual(body[a:b],part['text'])
            previous=b
        self.assertFalse(body[previous:].strip())

    @patch('news_isic_benchmark.local_request')
    def test_default_model_request_selects_id_and_does_not_ask_for_quote(self,post):
        answer={k:v for k,v in OK.items() if k not in {'quote','paragraph'}}
        answer['passage_id']='P1-S1'
        post.side_effect=[{'tokens':[0]},{'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]}]
        out=classify(CASE,'model',18086,self.categories,self.guide)
        request=post.call_args.args[1]
        schema=request['response_format']['schema']
        self.assertEqual(out['evidence_mode'],DEFAULT_EVIDENCE_MODE)
        self.assertEqual(out['evidence']['quote_original'],BODY)
        self.assertNotIn('quote',schema['properties'])
        self.assertEqual(schema['properties']['passage_id']['enum'],['','P1-S1'])
        self.assertEqual(json.loads(request['messages'][1]['content'])['body'],{'P1-S1':BODY})

    def test_numbered_default_abstains_without_evidence_only(self):
        answer=dict(scope='abstain',section='',activity='',passage_id='',reason='No dominant activity.')
        self.assertEqual(validate_passage(answer,CASE,self.categories,numbered_passages(CASE))['model_status'],'abstained')
        with self.assertRaisesRegex(ValueError,'invalid_scope_or_section'):
            validate_passage({**answer,'passage_id':'P1-S1'},CASE,self.categories,numbered_passages(CASE))

    @patch('news_isic_benchmark.local_request')
    def test_unverified_original_never_reaches_model(self, post):
        out=classify({**CASE,'admission':'blocked'},'model',18086,self.categories,self.guide)
        self.assertEqual(out['model_status'],'not_run_original_not_admitted')
        post.assert_not_called()

    @patch('news_isic_benchmark.local_request')
    def test_over_context_gets_no_assignment(self,post):
        post.return_value={'tokens':[0]*12000}
        out=classify(CASE,'model',18086,self.categories,self.guide)
        self.assertEqual(out['model_status'],'not_run_article_exceeds_context')
        self.assertEqual(out['paragraphs_submitted'],0)
        self.assertEqual(post.call_count,1)

    def test_failures_are_not_scored_as_correct_abstentions(self):
        with TemporaryDirectory() as work:
            d=Path(work)
            output,base,review,results,summary=[d/name for name in ('out','base','review','results','summary')]
            output.write_text(json.dumps(dict(observation_id='x',source_key='people_rss',
                admission='admitted',model_status='rejected_or_failed'))+'\n')
            base.write_text('observation_id,isic_scope,isic_section\nx,source,J\n')
            review.write_text('observation_id,review_scope,review_section,review_note,difficulty\nx,abstain,,No clear activity,clear\n')
            report(SimpleNamespace(baseline=base,output=output,review=review,csv=results,summary=summary))
            stats=json.loads(summary.read_text())
            self.assertEqual(stats['reviewed_section_matches_or_abstentions'],0)
            self.assertEqual(stats['reviewed_baseline_section_matches_or_fallbacks'],1)
            with results.open() as f:
                self.assertEqual(next(csv.DictReader(f))['review_section_match'],'False')


if __name__=='__main__':
    unittest.main()
