"""Exercise proof, native article body, activity precedence, typing, and author origin."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace

from metadata_multipass import LOCATION, Multipass, exact_author_snapshot, publisher_candidates, source_plan
from metadata_profile_inventory import load_inventory
from metadata_profile_native import Blocked
from metadata_profile_runner import digest, process
from metadata_profile_sample_audit import run_record

URL='https://robohub.org/valid-article/'
SOURCE=dict(catalog_id='013',source_key='people_rss',dataset_key='news',observation_id='test-article',
            provider_record_id='project',committed_job_id='job-1',input_manifest_sha256='1'*64,
            available_at='2026-01-03T00:00:00+00:00',source_url=URL)
RAW=f'''<!doctype html><html lang="en"><head><link rel="canonical" href="{URL}">
<meta property="og:title" content="Acme Robotics Inc operates a battery energy storage facility">
<meta property="og:site_name" content="Robohub"><meta name="author" content="Sam Taylor"></head><body>
<a rel="author" href="/sam-taylor/">Sam Taylor</a>
<div class="col singlepost">
<p>Acme Robotics Inc operates a battery energy storage facility located in France. This standalone project handles dispatch for the local electricity network throughout the year.</p>
<p>Project CEO Maria Wilson told the council that this site serves large industrial meters and remains open to grid operators for testing and inspection every weekday.</p>
<aside><p>Related story. Click here for a completely unrelated commercial article.</p></aside>
<p>The station now combines control of multiple battery units with measurements reported by its operators and reviewed in the regulator filings.</p>
</div></body></html>'''.encode()
AUTHOR=dict(person_id='per_14fedf52-a2a3-4bbe-9115-6de069846a20',entity_type='person',review_status='verified',
            profile_url='https://robohub.org/sam-taylor/',known_at='2025-05-01T00:00:00+00:00',
            country_code='GB',geography_basis='verified_professional_location',
            reference='https://example.org/verified-author-assertion')


class MultipassTests(unittest.TestCase):
    def test_resolves_every_catalogue_entry_and_separates_inherited_modes(self):
        entries,_=load_inventory()
        for key,binding in entries.items():
            plan=source_plan(key,binding.source_key)
            self.assertIn('admit_original',plan['passes'])
        self.assertEqual(source_plan('013','people_rss')['mode'],'publisher_news')

    def run_article(self,raw=RAW,snapshot=(AUTHOR,)):
        return process(SOURCE,raw,dict(profile_id='ME-01@1.1.0',original_attested=True,raw_source_url=URL),
                       expected_sha=digest(raw),multipass=Multipass(
                           Path('sandbox/semiotic/hybrid-assets/assets'),snapshot))

    def test_preserves_industry_object_location_and_publisher_author_boundaries(self):
        out=self.run_article()
        self.assertEqual(out['processing_status'],'processed_partial')
        self.assertEqual(out['article_body_coverage']['paragraph_count'],3)
        self.assertEqual((out['isic_scope'],out['isic_section']),('object','D'))
        self.assertEqual(out['isic_assignment_evidence'][0]['kind'],'document_text')
        self.assertEqual(out['geographic_coverage'][0]['country_code'],'FR')
        self.assertIsNone(out['publisher_geography'])
        self.assertEqual(out['origin_geography']['country_code'],'GB')
        self.assertEqual(out['origin_geography']['basis'],'verified_professional_location')
        self.assertEqual({m['entity_type'] for m in out['entity_mentions']},{'person','organization','place'})
        ids={e['evidence_id'] for e in out['evidence']}
        self.assertTrue(all(set(x['evidence_ids'])<=ids for x in out['field_records']))

    def test_refuses_mismatched_canonical_and_access_gate(self):
        for raw,flag in ((RAW.replace(URL.encode(),b'https://robohub.org/other/'),
                           'publisher_canonical_article_mismatch_or_missing'),
                         (RAW.replace(b'<div class="col singlepost">',b'<div class="col singlepost"><div class="wkwp-content-blured"></div>'),
                          'publisher_article_access_gate')):
            out=self.run_article(raw)
            self.assertEqual(out['processing_status'],'blocked')
            self.assertIsNone(out.get('processed_at'))
            self.assertIn(flag,out['coverage_flags'])

    def test_author_identity_needs_exact_url_and_temporal_evidence(self):
        self.assertIsNone(exact_author_snapshot([AUTHOR],'https://robohub.org/different/',SOURCE['available_at']))
        self.assertIsNone(exact_author_snapshot([dict(AUTHOR,known_at='2026-03-01T00:00:00+00:00')],
                         AUTHOR['profile_url'],SOURCE['available_at']))

    def test_discovery_wrapper_is_not_a_publisher_original(self):
        o=dict(source_key='finlight',dataset='news',observation_id='f',source_record_id=URL,original_url=URL,
               raw_artifacts=[dict(source_url='https://api.finlight.me/v2/articles',origin='first_party_source',
                                   artifact_kind='provider_record')])
        self.assertEqual(publisher_candidates(o),[])
        result=run_record(dict(id='011',key='finlight',profile=1),o,{'job_id':'job-1'},None,{}, {},multipass=Multipass())
        self.assertEqual(result['status'],'skipped_original_review')
        self.assertIsNone(result['record_output'])

    def test_legacy_finlight_binding_uses_raw_capture_not_extracted_fulltext(self):
        dg='a'*64
        obs=dict(source_key='finlight',original_url=URL,
                 payload={'full_text':dict(status='captured',capture_basis='publisher_html',article_url=URL,
                    source_evidence=[{'source_url':URL,'key':'source_documents/finlight_fulltext/'+dg,'sha256':dg},
                                     {'source_url':URL,'key':'source_documents/finlight_article_content/'+dg,'sha256':dg}])})
        ref,=publisher_candidates(obs)
        self.assertEqual(ref['proof_route'],'committed_finlight_publisher_capture_receipt')
        self.assertTrue(ref['s3_uri'].endswith('/finlight_article_content/'+dg))
        obs['payload']['full_text']['article_url']='https://robohub.org/different/'
        self.assertEqual(publisher_candidates(obs),[])

    def test_incidental_body_industry_is_not_an_assignment(self):
        item=lambda x: (x,'html_path',{'path':'/p'})
        proposal,_,_=Multipass().industry(item('An editorial about the founder'),
                [item('A person talked about hobbies.'),item('The family moved.'),item('Others manufacture robots.')],'en')
        self.assertIsNone(proposal)

    def test_news_language_corroborates_conflicting_publisher_template(self):
        item=lambda x: (x,'html_path',{'path':'/p'})
        nlp=SimpleNamespace(engine=SimpleNamespace(language_score=lambda text: ('zh',.95)))
        self.assertEqual(Multipass().language_route({'lang':item('en')},
                          [item('媒体报道'),item('媒体采访')],nlp),('en','zh',.95))
        self.assertEqual(Multipass().language_route({'lang':item('en')},
                          [item('媒体报道')],nlp),('en','en',None))

    def test_venue_name_is_not_market_coverage(self):
        sentence='It will host an Investor Day on March 9, 2027, at the Nasdaq MarketSite in New York City.'
        self.assertEqual([(role,m[1]) for role,r in LOCATION for m in r.finditer(sentence)],
                         [('event_location','New York City')])


if __name__=='__main__':
    unittest.main()
