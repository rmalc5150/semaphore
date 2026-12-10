"""Regression tests for the v1.1 reader-to-language, table and graph integrations."""
import json
from itertools import permutations
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from metadata_profile_graph import aggregate
from metadata_profile_nlp import LocalNLP
from metadata_profile_runner import digest, process, stable
from test_metadata_profile_runner import META, SEC, workbook


def run(number, raw, overrides=None, **kw):
    spec = {'profile_id':f'ME-{number:02d}@1.1.0','original_attested':True,**(overrides or {})}
    meta = {**META, 'provider_record_id':kw.pop('record','record-1')}
    return process(meta,raw,spec,expected_sha=digest(raw),**kw)


class EnrichmentTests(TestCase):
    def test_non_english_tokens_and_original_quote_are_not_conflated(self):
        raw = ('<html lang="de"><meta charset="UTF-8"><article>Das Unternehmen meldet einen Umsatz von 15 Millionen. '
               'Der Bericht beschreibt diese Zahl als vorläufiges Ergebnis der laufenden Auswertung.</article></html>').encode()
        class TestLanguage:
            def __init__(self, assets):
                self.assets = assets
                self.translation_version = 'fixture-model'
            def language_score(self, text):
                return ('de' if text.startswith(('Das','Der')) else 'en',.99)
            def translate(self, texts, code):
                return ['The company reports revenue of 15 million. This preliminary result is explicitly described in the source.']
        quote = 'Das Unternehmen meldet einen Umsatz von 15 Millionen.'
        def test_ask(page, start, end, task, *_args, **_kw):
            self.assertIn(quote,page['text'])
            start = page['text'].index(quote)
            return {'value':'The company reports preliminary revenue of 15 million.' if task=='thesis' else 'neutral',
                    'locator':{'start':start,'end':start+len(quote),'quote':quote}}
        with tempfile.TemporaryDirectory() as temp, patch('metadata_profile_nlp.Language',TestLanguage), patch(
                'metadata_profile_nlp.ask',test_ask):
            root=Path(temp)
            (root/'m2m-int8').mkdir()
            (root/'m2m-int8'/'model.bin').touch()
            result = run(9,raw,nlp=LocalNLP(root,model='fixture-thesis'))
        counts = {(r['language'],r['normalized_token']):r['count'] for r in result['token_counts']}
        self.assertEqual(counts['de','umsatz'],1)
        self.assertEqual(counts['en','revenue'],1)
        self.assertNotIn(('en','umsatz'),counts)
        self.assertEqual(result['defining_quote']['text_original'],quote)
        self.assertEqual(result['language_segments'][0]['original_language'],'de')
        self.assertEqual(result['svo'],[])
        self.assertEqual(next(x for x in result['field_records'] if x['field_path']=='english_thesis')['status'],'model_candidate')

    def test_table_keeps_reported_zero_and_native_cell_and_units(self):
        html = (b'<html lang="en"><main><p>Data from facility meters.</p><table><caption>Capacity</caption>'
                b'<tr><th>Region</th><th>Installed (MW)</th></tr><tr><td>West</td>'
                b'<td>0</td></tr><tr><td>East</td><td>21</td></tr></table></main></html>')
        result = run(9,html,{'table_methodology_quote':'Data from facility meters.'})
        table, = result['tables']
        self.assertEqual(table['title'],'Capacity')
        self.assertEqual(table['methodology']['description'],'Data from facility meters.')
        self.assertEqual(table['summary']['sample_size'],2)
        val = next(c for c in table['cells'] if c['header']=='Installed (MW)')
        self.assertEqual((val['numeric_value'],val['unit']),(0,'MW'))
        ev = next(e for e in result['evidence'] if e['evidence_id']==val['evidence_id'])
        self.assertTrue(ev['locator']['path'].endswith('td[2]'))
        graph = aggregate([result],stable)
        self.assertIn('contains_table',{e['predicate'] for e in graph['evidence_edges']})
        out = run(16,workbook())
        table, = out['tables']
        val = next(c for c in table['cells'] if c['numeric_value']==0)
        ev = next(e for e in out['evidence'] if e['evidence_id']==val['evidence_id'])
        self.assertEqual((ev['locator']['sheet'],ev['locator']['cell']),('Results','B2'))

    def test_no_promotion_semantic_duplicate_and_intake_graph_gate(self):
        n1='Acme appointed Avery Morgan as permanent CEO effective 2024-09-09.'
        n2='The filing states Acme appointed Avery Morgan as permanent CEO effective 2024-09-09.'
        n3='According to the release, Acme appointed Avery Morgan as permanent CEO effective 2024-09-09.'
        n4='Acme appointed Jordan Ellis as interim CEO effective 2024-08-13.'
        rows = []
        for idx, (txt,name,role,day) in enumerate(((n1,'Avery Morgan','permanent','2024-09-09'),
                (n2,'Avery Morgan','permanent','2024-09-09'),(n3,'Avery Morgan','permanent','2024-09-09'),
                (n4,'Jordan Ellis','interim','2024-08-13'))):
            profile = (2,5,1,2)[idx]
            opts = {}
            if idx==1:
                raw = SEC.replace(b'The complete filing includes a disclosure.',txt.encode())
                opts['submission_identity'] = {'accession':'0000000001-26-000001','ciks':['1'],'form':'8-K'}
            else:
                raw = f'<html lang="en"><article>{txt}</article></html>'.encode()
            opts['reviewed_graph'] = {'artifact_sha256':digest(raw),'annotations':[
                {'quote':txt,'predicate':'announces_appointment','literal_value':name,
                 'provenance_root':('release','filing','release','interim')[idx],
                 'event':{'event_type':'personnel.appointment','canonical_key':['Acme',name,role,'CEO'],
                          'identity_anchors':['Acme',name,role,'CEO',day],'effective_at':day}}]}
            rows.append(run(profile,raw,opts,record='fixture-'+str(idx)))
        graph = aggregate(rows,stable)
        for order in permutations(rows):
            self.assertEqual(aggregate(order,stable),graph)
        self.assertEqual(len(graph['events']),2)
        main = next(e for e in graph['events'] if len(e['observations'])==3)
        self.assertEqual(len(main['corroboration_group_ids']),2)
        self.assertEqual(main['independence_status'],'undetermined')
        self.assertEqual(len(graph['assertions']),4)
        raw = json.dumps({'abstract':n1}).encode()
        wrong = run(4,raw,{'text_pointer':'/abstract','reviewed_graph':{'artifact_sha256':digest(raw),
                    'annotations':[{'quote':n1,'predicate':'appoints','literal_value':'Avery Morgan'}]}},
                    role='discovery')
        self.assertFalse(wrong['assertions'])

    def test_changed_or_repeated_graph_quote_does_not_link(self):
        quote = 'An issuer reports progress.'
        raw = ('<html><article>'+quote+' '+quote+'</article></html>').encode()
        spec = {'reviewed_graph':{'artifact_sha256':digest(raw),'annotations':[
                    {'quote':quote,'predicate':'reports_status','literal_value':'progress'}]}}
        result = run(2,raw,spec)
        self.assertFalse(result['assertions'])
        self.assertIn('graph_review_quote_missing_or_ambiguous',result['coverage_flags'])
