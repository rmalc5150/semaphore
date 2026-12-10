"""Sandbox acceptance fixtures exercise real native readers, without AWS or model calls."""
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from metadata_profile_runner import PROFILES, digest, process, run_manifest
from metadata_profile_native import Blocked
from metadata_profile_source_fields import ilostat_rds, unwrap


class IlostatFormatTests(unittest.TestCase):
    def test_ilostat_route_does_not_infer_rds_from_gzip_alone(self):
        data=gzip.compress(b'header\nraw,example')
        self.assertEqual(unwrap(data,'gzip',{'source_key':'other'},24)[0],'gzip')
        self.assertEqual(unwrap(data,'gzip',{'source_key':'ilostat_labor_statistics'},24)[0],'ilostat_rds_gzip')
        with self.assertRaisesRegex(Blocked,'expected_ilostat_rds_serialization'):
            ilostat_rds(data)

META = dict(catalog_id='999', source_key='fixture', dataset_key='sandbox', provider_record_id='fixture-1',
            committed_job_id='synthetic-job', input_manifest_sha256='1' * 64,
            available_at='2026-11-30T10:00:00+00:00')
HTML = b'<html lang="en"><head><title>Example title</title><meta name="author" content="A. Author"><meta name="release:id" content="release-7"><link rel="canonical" href="https://example.org/original"></head><body><article>Our facility publishes its full notice. Nothing else is stated.</article></body></html>'
XML = b'<article><front><article-id>work-1</article-id></front><body><p>The full study documents its sample.</p></body></article>'
SEC = b'''<SEC-DOCUMENT>original.txt
<SEC-HEADER>
ACCESSION NUMBER: 0000000001-26-000001
CONFORMED SUBMISSION TYPE: 8-K
CENTRAL INDEX KEY: 1
FILED AS OF DATE: 20261130
</SEC-HEADER>
<DOCUMENT>
<TYPE>8-K
<FILENAME>main.html
<TEXT><html><body>The complete filing includes a disclosure.</body></html></TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<FILENAME>exhibit.html
<TEXT><html><body>The exhibit contains the official announcement.</body></html></TEXT>
</DOCUMENT>
</SEC-DOCUMENT>'''
WARC = (b'WARC/1.0\r\nWARC-Type: response\r\nWARC-Record-ID: <urn:uuid:record-a>\r\n'
        b'WARC-Date: 2026-11-29T11:00:00Z\r\nWARC-Target-URI: https://example.org/original\r\n'
        b'Content-Length: 3\r\n\r\nabc')
CSV = b'id,value\nrow-1,0\n'


def payload(data):
    return json.dumps(data).encode()


def pdf():
    from pypdf import PdfWriter
    book = PdfWriter()
    book.add_blank_page(width=72, height=72)
    book.add_metadata({'/Title': 'Original PDF'})
    stream = io.BytesIO()
    book.write(stream)
    return stream.getvalue()


def workbook():
    import openpyxl
    book = openpyxl.Workbook()
    book.active.title = 'Results'
    book.active.append(['key', 'value'])
    book.active.append(['row-1', 0])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def package(members):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        for key, value in members.items():
            z.writestr(key, value)
    return stream.getvalue()


def run(n, raw, case_spec=None, **kwargs):
    spec = {'profile_id':f'ME-{n:02d}@1.1.0', 'original_attested':True, **(case_spec or {})}
    return process(META, raw, spec, expected_sha=digest(raw), **kwargs)


def fixture_cases():
    cases = {
        1:(HTML, {}, 'news.byline_original', 'A. Author'),
        2:(HTML, {}, 'announcement.release_id', 'release-7'),
        3:(XML, {'field_paths':{'pmcid':'front/article-id/text()'}}, 'article.pmcid', 'work-1'),
        5:(SEC, {'submission_identity':{'accession':'0000000001-26-000001','ciks':['1'],'form':'8-K'}},
           'sec.exhibit_types', ['EX-99.1']),
        8:(pdf(), {}, 'pdf.page_count', 1),
        9:(HTML, {}, 'html.canonical_url', 'https://example.org/original'),
        15:(CSV, {'field_paths':{'row_key':'id'}}, 'delimited.row_key', 'row-1'),
        16:(workbook(), {}, 'workbook.sheet_name', 'Results'),
        17:(package({'report.csv':CSV, '../escape.txt':b'no'}), {'members':{'report.csv':{'profile_id':'ME-15@1.1.0'}}},
            'package.valid_member_count', 1),
        18:(payload({'id':'a','type':'Feature','geometry':{'type':'Point','coordinates':[4,6]}}),
            {'field_paths':{'geometry_type':'/geometry/type'}}, 'geospatial.geometry_type', 'Point'),
        26:(WARC, {}, 'capture.payload_size', 3),
        27:(CSV, {}, 'routing.selected_profile_id', 'ME-15@1.1.0'),
    }
    for n, field, data, pointer, want in (
        (4, 'scholarly_discovery.doi', {'message':{'DOI':'fixture-doi','abstract':'A citation only'}}, '/message/DOI', 'fixture-doi'),
        (6, 'xbrl.concept_qname', {'facts':{'us-gaap':{'Revenues':{'name':'Revenues'}}}}, '/facts/us-gaap/Revenues/name', 'Revenues'),
        (7, 'disclosure.filing_id', {'rcept_no':'receipt-1'}, '/rcept_no', 'receipt-1'),
        (10, 'regulated_record.registry_or_case_id', {'protocolSection':{'identificationModule':{'nctId':'NCT01234567'}}}, '/protocolSection/identificationModule/nctId', 'NCT01234567'),
        (11, 'procurement.notice_id', {'noticeIdentifier':'ted-1'}, '/noticeIdentifier', 'ted-1'),
        (12, 'series.series_key', {'series_id':'SER-1','value':0}, '/series_id', 'SER-1'),
        (13, 'sdmx.dataflow_id', {'data':{'dataflow':'FLOW-1'}}, '/data/dataflow', 'FLOW-1'),
        (14, 'native_record.record_key', {'record':{'id':'rec-1'}}, '/record/id', 'rec-1'),
        (19, 'catalogue.catalogue_item_id', {'entry':{'id':'entry-1'}}, '/entry/id', 'entry-1'),
        (20, 'market.symbol_as_reported', {'symbol':'ACME'}, '/symbol', 'ACME'),
        (21, 'patent.publication_id', {'publicationNumber':'PUB-1','abstract':'Index text'}, '/publicationNumber', 'PUB-1'),
        (22, 'social.platform_post_id', {'id':'post-1','body':'The original post.'}, '/id', 'post-1'),
        (23, 'advertising.platform_ad_id', {'library_id':'ad-1'}, '/library_id', 'ad-1'),
        (24, 'survey.wave_id', {'wave':'2025a','weight':0}, '/wave', '2025a'),
        (25, 'registry_record.legal_name', {'entity':{'legalName':'Example Ltd'}}, '/entity/legalName', 'Example Ltd'),
    ):
        spec = {'field_paths':{field.split('.')[1]:pointer}}
        if n == 22:
            spec['text_pointer'] = '/body'
        cases[n] = (payload(data), spec, field, want)
    return cases


def write_fixture_batch(target):
    target.mkdir(parents=True, exist_ok=True)
    records = []
    for n, (raw, spec, _, _) in sorted(fixture_cases().items()):
        name = f'evidence-{n:02d}.raw'
        (target / name).write_bytes(raw)
        records.append({'metadata':{**META, 'provider_record_id':f'fixture-{n:02d}'},
                        'artifact_path':name, 'artifact_role':'discovery' if n in (4,19) else 'original',
                        'artifact_sha256':digest(raw),
                        'source_profile':{'profile_id':f'ME-{n:02d}@1.1.0','original_attested':True,**spec}})
    artifact = {'environment':'sandbox','contract_version':'1.1.0','records':records}
    (target / 'manifest.json').write_text(json.dumps(artifact, indent=2)+'\n')
    return artifact


class ProfileAcceptanceTests(unittest.TestCase):
    def test_each_profile_returns_exact_native_assignment_and_evidence(self):
        cases = fixture_cases()
        self.assertEqual(set(cases), set(PROFILES))
        for n, (raw, spec, field, wanted) in cases.items():
            with self.subTest(profile=n):
                out = run(n, raw, spec, role='discovery' if n in (4,19) else 'original')
                self.assertIn(out['processing_status'], {'processed_partial','intake_only'}, out['coverage_flags'])
                group, key = field.split('.')
                self.assertEqual(out[group][key], wanted)
                record, = [r for r in out['field_records'] if r['field_path'] == field]
                self.assertTrue(set(record['evidence_ids']) <= {e['evidence_id'] for e in out['evidence']})
                self.assertTrue(record['evidence_ids'])
                self.assertEqual(out['isic_section'], 'K')
                self.assertIsNone(out['isic_division'])
                self.assertEqual(out['publication']['status'], 'not_published')

    def test_each_profile_rejects_unsupported_or_unadmitted_input(self):
        for n in PROFILES:
            with self.subTest(profile=n):
                out = run(n, b'\0unsupported')
                self.assertEqual(out['processing_status'], 'blocked')
                self.assertNotIn('english_thesis', out)

    def test_excerpt_is_not_article_and_discovery_does_not_assign_prose(self):
        self.assertEqual(run(1, HTML, role='snippet')['processing_status'], 'blocked')
        out = run(4, payload({'abstract':'Company plans a project'}), {'text_pointer':'/abstract'}, role='discovery')
        self.assertIsNone(out['english_thesis'])
        self.assertEqual(out['commitments'], [])
        self.assertEqual(out['activity_stages'], [])

    def test_isic_object_actor_source_default_order_and_geography(self):
        raw = payload({'object':'35','actor':'28','site':'Spain'})
        base = {'verified_publisher_geography':{'country_code':'GB','reference':'fixture:publisher'},
                'geographic_coverage':[{'pointer':'/site','role':'project_site'}],
                'source_isic_fallback':{'code':'J','reference':'fixture:source'}}
        for obj, actor, configured, scope, division in (
                ('/object','/actor',True,'object','35'), ('/unused','/actor',True,'actor','28'),
                ('/unused','/unused',True,'source',None), ('/unused','/unused',False,'source',None)):
            spec = {**base, 'object_isic_pointer':obj, 'actor_isic_pointer':actor}
            if not configured:
                spec.pop('source_isic_fallback')
            out = run(14, raw, spec)
            self.assertEqual((out['isic_scope'],out['isic_division']), (scope,division))
            self.assertEqual(out['publisher_geography']['country_code'],'GB')
            self.assertEqual(out['geographic_coverage'][0]['name'],'Spain')
            self.assertIsNone(out['collected_at'])

    def test_exact_id_reuses_known_uuid_and_otherwise_remains_candidate(self):
        raw = payload({'nctId':'NCT01234567'})
        spec = {'identifiers':[{'pointer':'/nctId','namespace':'ClinicalTrials.gov'}]}
        uuid = '65839389-06fa-4f07-a357-d395bda531c6'
        registry = {'ClinicalTrials.gov:NCT01234567':{'verified':True,'entity_id':uuid,'entity_type':'study'}}
        good = run(10, raw, spec, registry=registry)
        new = run(10, raw, spec)
        self.assertEqual(good['entity_links'][0]['entity_id'], uuid)
        self.assertEqual(good['entity_mentions'][0]['entity_subtype'],'clinical_trial')
        self.assertEqual(new['entity_links'][0]['registry_status'], 'candidate')
        self.assertEqual(new['entity_links'],run(10,raw,spec)['entity_links'])

    def test_stage_and_constraint_require_explicit_native_support(self):
        raw = payload({'stage':'pilot','activity':'battery testing','factor':'permit','action':'start work',
                       'direction':'inhibiting'})
        spec = {'context_fields':{
            'activity_stages':[{'stage_original':'/stage','stage_code':'/stage','activity_text':'/activity'}],
            'action_conditions':[{'factor_text':'/factor','affected_action_text':'/action','direction':'/direction'}]}}
        out = run(14, raw, spec)
        self.assertEqual(out['activity_stages'][0]['stage_code'],'pilot')
        self.assertEqual(out['action_conditions'][0]['direction'],'inhibiting')
        self.assertEqual(out['activity_stages'][0]['known_at'],META['available_at'])
        self.assertEqual(out['expectations'],[])
        self.assertEqual(run(12,raw,spec)['activity_stages'],[])

    def test_commitment_and_setback_need_attribution_and_in_body_quote(self):
        quote = 'Issuer 1 committed to July after the May opening was delayed.'
        data = {'issuer':'1','body':quote,'quote':quote,
                'action':'open in July','commitment_kind':'pledge','commitment_status':'announced',
                'object':'facility opening','reference':'May opening','setback_kind':'delay',
                'setback_status':'reported'}
        spec = {'identifiers':[{'pointer':'/issuer','namespace':'CIK'}], 'text_pointer':'/body',
                'context_fields':{
                    'commitments':[{'actor_mention_id':'/issuer','action_text':'/action',
                        'commitment_kind':'/commitment_kind','commitment_status':'/commitment_status','quote_original':'/quote'}],
                    'setbacks':[{'affected_actor_mention_id':'/issuer','affected_object_text':'/object',
                        'reference_text':'/reference','setback_kind':'/setback_kind','setback_status':'/setback_status',
                        'quote_original':'/quote'}]}}
        out = run(14, payload(data), spec)
        self.assertEqual(out['commitments'][0]['commitment_kind'],'pledge')
        self.assertEqual(out['setbacks'][0]['setback_kind'],'delay')
        self.assertIsNone(out['commitments'][0]['actor_entity_id'])
        self.assertIsNone(out['setbacks'][0]['linked_commitment_id'])
        for change in ({'quote':'not the original body'}, {'issuer':'not an identifier'}):
            out = run(14, payload({**data, **change}), spec)
            self.assertEqual(out['commitments'],[])
            self.assertEqual(out['setbacks'],[])

    def test_v1_0_route_is_not_silently_relabeled(self):
        with self.assertRaisesRegex(ValueError,'explicit ME-xx'):
            process(META, CSV, {'profile_id':'ME-15@1.0.0'}, expected_sha=digest(CSV))

    def test_zero_is_retained_when_reported_but_missing_is_not_zero(self):
        out = run(24, payload({'weight':0}), {'field_paths':{'weight_value':'/weight'}})
        self.assertEqual(out['survey']['weight_value'],0)
        self.assertIsNone(out['survey']['standard_error'])

    def test_artifact_integrity_and_staged_batch_paths(self):
        with self.assertRaisesRegex(ValueError,'checksum'):
            process(META, CSV, {'profile_id':'ME-15@1.1.0'}, expected_sha='0'*64)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            manifest = write_fixture_batch(path)
            out = run_manifest(manifest,path)
            self.assertEqual(len(out['observations']),27)
            manifest['records'][0]['artifact_path'] = '../outside'
            with self.assertRaisesRegex(ValueError,'outside staging'):
                run_manifest(manifest,path)

    def test_revision_keeps_observation_id(self):
        a = run(14,payload({'id':'a','v':0}))
        b = run(14,payload({'id':'a','v':1}))
        self.assertEqual(a['observation_id'],b['observation_id'])
        self.assertNotEqual(a['observation_version_id'],b['observation_version_id'])


if __name__ == '__main__':
    unittest.main()
