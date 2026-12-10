"""Regression checks for source-aware replay and the per-observation readout."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from metadata_original_review import exact_committed_original_refs
from metadata_profile_native import read
from metadata_sample50_coverage import coverage
from metadata_sample50_worker import route_entry
from report_metadata_sample50 import flatten


class Sample50Tests(unittest.TestCase):
    def test_optional_faster_pdf_reader_preserves_page_locator(self):
        from test_metadata_profile_runner import pdf
        fields,_=read('pdf',pdf(),{'max_pdf_text_pages':1,'pdfium_text_pages':True})
        self.assertEqual(fields['page_count'][0],1)
        self.assertEqual(fields['page_count'][1],'pdf_document')

    def test_exact_archived_link_and_version_recover_preprint_without_ambiguity(self):
        original='https://www.biorxiv.org/content/10.64898/examplev2.full.pdf'
        exact={'origin':'first_party_source','artifact_kind':'full_text','source_url':original,
               'sha256':'b'*64,'s3_uri':'s3://test/example'}
        row={'source_record_id':'10.64898/example:v2','original_url':original,'raw_completeness_status':'complete',
             'raw_artifacts':[dict(exact,source_url=original.replace('v2','v1'),sha256='a'*64),exact]}
        refs,bound=exact_committed_original_refs(row,4)
        self.assertTrue(bound)
        self.assertEqual(refs,[exact])
        profile={'key':'biorxiv_medrxiv_preprints','profile':4}
        with TemporaryDirectory() as d:
            pdf=Path(d)/'original'
            pdf.write_bytes(b'%PDF-1.4 example')
            self.assertEqual(route_entry(profile,row,{'b'*64:pdf})['profile'],8)
            self.assertEqual(route_entry(profile,dict(row,source_record_id='10.64898/example:v1'),{'b'*64:pdf})['profile'],4)

    def test_per_record_report_does_not_count_no_original_as_metadata(self):
        row={'catalog_id':'011','source_key':'finlight','profile':1,'observation_id':'o',
             'provider_record_id':'i','status':'skipped_original_review','reason':'discovery_or_excerpt_only',
             'record_output':{'field_records':[{'field_path':'isic_section','status':'source_reported','value':'K'}]}}
        flat,packed=flatten(row)
        self.assertEqual(flat['assigned_tag_count'],0)
        self.assertIn('no_analytical_metadata_assigned',flat['missing_metadata_notes'])
        self.assertEqual(packed['assigned'],{})

    def test_exact_english_scope_records_a_local_span(self):
        quote='The study enrolled 24 patients.'
        class Gazetteer:
            def extract(self,pages):
                yield dict(field='population_coverage',locator=dict(start=19,end=30,quote='24 patients'))
        r=dict(status='processed_partial',catalog_id='027',observation_id='o',record_output={
            'observation_version_id':'v','english_segments':[dict(text=quote,source_language='en',
                method='original_english',evidence_id='e')],
            'evidence':[dict(evidence_id='e',artifact_id='a',locator_type='xml_path',
                locator=dict(path='/body',extracted_char_start=7,extracted_char_end=7+len(quote)))]})
        data=coverage(r,Gazetteer())
        self.assertEqual(data['field_records'][0]['value'][0]['label'],'24 patients')
        self.assertGreaterEqual(data['evidence'][0]['locator']['extracted_char_start'],7)
        self.assertEqual(data['evidence'][0]['locator']['extracted_char_end'],37)


if __name__=='__main__':
    unittest.main()
