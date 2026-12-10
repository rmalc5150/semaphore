"""Inventory, native source mapping, and artifact boundary regressions."""
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import metadata_profile_inventory as inventory
from metadata_profile_runner import digest, process
from test_metadata_profile_runner import META, package, pdf


def raw(value):
    return json.dumps(value).encode()


def run(catalog_id, key, record, body, spec=None, **kw):
    return process({**META,'catalog_id':catalog_id,'source_key':key,'provider_record_id':record},
                   body,spec or {},expected_sha=digest(body),**kw)


class SourceFieldsTest(TestCase):
    def test_inventory_applies_to_269_and_overrides_conflicting_manual_source_setting(self):
        d,_=inventory.load_inventory()
        self.assertEqual(len(d),269)
        row=run('098','south_korea_fss_opendart','id',raw({'probe':1}),{
          'source_isic_fallback':{'code':'K','reference':'do-not-override-inventory'}})
        self.assertEqual(row['isic_section'],'L')
        ev,=row['isic_assignment_evidence']
        self.assertEqual((ev['kind'],ev['source_key'],ev['catalog_id'],ev['mapping_version']),
            ('source_registry','south_korea_fss_opendart','098','source-isic-fallbacks@1.0.0'))
        self.assertEqual(row['isic_evidence_ids'],ev['evidence_ids'])
        k=run('001','gleif_legal_entities','id',raw({'probe':1}))
        self.assertEqual(k['isic_section'],'K')
        self.assertNotIn('provisional_source_isic',k['coverage_flags'])
        self.assertEqual(k['isic_assignment_evidence'][0]['kind'],'source_registry')
        with self.assertRaisesRegex(ValueError,'do not match'):
            run('005','sec_companyfacts','id',raw({}))
        unknown=run('999','brand_new_source','id',raw({}),{'profile_id':'ME-14@1.1.0'})
        self.assertEqual(unknown['isic_assignment_evidence'][0]['kind'],'routing_policy')
        self.assertIn('provisional_source_isic',unknown['coverage_flags'])

    def test_inventory_with_missing_fallback_fails_validation(self):
        with TemporaryDirectory() as d:
            out=Path(d)/'inventory.txt'
            out.write_text('ISIC REV. 5 SOURCE FALLBACK KEY | source-isic-fallbacks@1.0.0\n'
                           '001 X [thing]\n    Metadata version       ME-14@1.1.0\n')
            with self.assertRaisesRegex(ValueError,'source inventory entry 001'):
                inventory.load_inventory(out)

    def test_explicit_native_object_precedes_exact_actor_assertion_and_fallback(self):
        base={'profile_id':'ME-14@1.1.0','identifiers':[{'pointer':'/cik','namespace':'CIK','role':'actor'}]}
        uuid='65839389-06fa-4f07-a357-d395bda531c6'
        row={'verified':True,'entity_type':'organization','entity_id':uuid,'isic_assertion_id':'received-a',
             'isic_reference':'registry:received-a','isic_revision':5,'isic_status':'verified','isic_code':'28',
             'isic_basis':'self_reported','known_at':'2026-11-28T00:00:00Z'}
        data=raw({'cik':'12','object_code':'35'})
        result=run('999','sandbox_source','id',data,{**base,'object_isic_pointer':'/object_code'},
                   registry={'CIK:0000000012':row})
        self.assertEqual(result['isic_section'],'D')
        self.assertEqual(result['isic_assignment_evidence'][0]['kind'],'native_field')
        actor=run('999','sandbox_source','id',data,base,registry={'CIK:0000000012':row})
        self.assertEqual(actor['isic_assignment_evidence'][0]['entity_uuid'],uuid)
        self.assertEqual(actor['isic_assignment_evidence'][0]['registry_assertion_id'],'received-a')
        future=run('999','sandbox_source','id',data,base,registry={
                   'CIK:0000000012':{**row,'known_at':'2026-12-22T00:00:00Z'}})
        self.assertEqual(future['isic_assignment_evidence'][0]['kind'],'routing_policy')

    def test_document_text_mapping_requires_exact_original_and_unique_quote(self):
        def row(body):
            return run('094','china_miit_electronics_and_battery_statistics','id',body,{
                        'original_attested':True,'object_reviewed_isic_text':{'artifact_sha256':digest(body),
                        'mapping_version':'review@1','quote':'Electricity supply increased','code':'35'}})
        hit=row(b'<html><main>Electricity supply increased.</main></html>')
        ev, = hit['isic_assignment_evidence']
        self.assertEqual(ev['kind'],'document_text')
        self.assertEqual(ev['reference']['quote_original'],'Electricity supply increased')
        dup=row(b'<html><main>Electricity supply increased. Electricity supply increased.</main></html>')
        self.assertEqual(dup['isic_assignment_evidence'][0]['kind'],'source_registry')

    def test_usgs_feature_uses_exact_id_and_original_array_index(self):
        def feature(key,m):
            return {'id':key,'geometry':{'type':'Point','coordinates':[0,0]},'properties':{'mag':m,'magType':'ml'}}
        doc=raw({'type':'FeatureCollection','features':[feature('one',2),feature('two',3)]})
        out=run('077','usgs_earthquakes','two',doc)
        self.assertEqual(out['geospatial']['geometry_ref'],'/features/1/geometry')
        self.assertEqual(out['measurements'][0]['numeric_value'],3)
        self.assertEqual(run('077','usgs_earthquakes','unknown',doc)['processing_status'],'blocked')
        dup=raw({'features':[feature('two',3),feature('two',4)]})
        self.assertEqual(run('077','usgs_earthquakes','two',dup)['processing_status'],'blocked')

    def test_openalex_gzip_admits_discovery_without_making_abstract_full_text(self):
        lines=[{'id':'https://openalex.org/W1','display_name':'Other'},
               {'id':'https://openalex.org/W2','display_name':'Target','abstract_inverted_index':{'words':[0]}}]
        body=gzip.compress(b'\n'.join(map(raw,lines)))
        o=run('142','openalex_scholarly_graph','https://openalex.org/W2',body,role='discovery')
        self.assertEqual(o['processing_status'],'intake_only')
        self.assertEqual(o['scholarly_discovery']['title_original'],'Target')
        self.assertIsNone(o['english_thesis'])
        loc=next(e['locator'] for e in o['evidence'] if e['locator'].get('path')=='/display_name')
        self.assertEqual(loc['ndjson_line'],2)

    def test_caiso_archive_uses_bound_interval_and_records_member_and_row(self):
        header='NODE,INTERVALSTARTTIME_GMT,INTERVALENDTIME_GMT,MARKET_RUN_ID,LMP_TYPE,XML_DATA_ITEM,MW'
        selection='N,2024-01-01T00:00:00Z,2024-01-01T01:00:00Z,DAM,MCL,LMP_LOSS_PRC,-1.5'
        data=dict(zip(header.split(','),selection.split(',')))
        body=package({'prices.csv':(header+'\n'+selection.replace('-1.5','12')+'\n'+selection+'\n').encode()})
        o=run('056','caiso_prices','event-hash',body,{'record_context':data})
        self.assertEqual(o['market']['symbol_as_reported'],'N')
        self.assertEqual(o['measurements'][0]['numeric_value'],-1.5)
        loc={e['evidence_id']:e['locator'] for e in o['evidence']}[o['measurements'][0]['evidence_id']]
        self.assertEqual((loc['archive_member_path'],loc['row']),('prices.csv',3))
        self.assertEqual(run('056','caiso_prices','event-hash',body)['processing_status'],'blocked')

    def test_edinet_pdf_is_not_claimed_as_xbrl(self):
        out=run('008','edinet_filings','S1234567',pdf(),{'original_attested':True,
                'raw_source_url':'https://api.edinet-fsa.go.jp/api/v2/documents/S1234567?type=2'})
        self.assertEqual(out['requested_metadata_profile_id'],'ME-06@1.1.0')
        self.assertEqual(out['metadata_profile_id'],'ME-07@1.1.0')
        self.assertEqual(out['disclosure']['filing_id'],'S1234567')
        self.assertNotIn('xbrl',out)

    def test_companyfacts_cik_padding_and_zero_are_preserved_with_fact_context(self):
        fact={'end':'2025-04-30','start':'2025-02-01','val':0,'accn':'0000000123-25-000021'}
        data={'cik':123,'facts':{'us-gaap':{'Measure':{'units':{'shares':[dict(fact,start='2025-01-01'),fact]}}}}}
        original=raw(data)
        spec={'record_context':{'cik':'0000000123','namespace':'us-gaap','concept':'Measure',
                                  'unit':'shares','fact':fact}}
        out=run('006','sec_companyfacts','identity',original,spec)
        self.assertEqual(out['measurements'][0]['numeric_value'],0)
        key={x['evidence_id']:x['locator'] for x in out['evidence']}
        self.assertEqual(key[out['measurements'][0]['evidence_id']]['path'],'/facts/us-gaap/Measure/units/shares/1/val')
        spec['record_context']['cik']='0000000124'
        self.assertEqual(run('006','sec_companyfacts','identity',original,spec)['processing_status'],'blocked')

    def test_customs_uses_numeric_month_identity_not_default_first_row(self):
        body='年度,月份,出口總值(新臺幣千元)\n104,7,120\n104,8,140\n'.encode()
        r=run('101','taiwan_customs_trade_statistics','104:08',body)
        self.assertEqual(r['delimited']['logical_row_number'],3)
        self.assertEqual(r['measurements'][0]['numeric_value'],140)

    def test_nist_specialized_content_selector_excludes_navigation(self):
        body=(b'<html lang="en"><div>Unrelated navigation</div><section class="nist-page__content">'
              b'<p>The original method is described in this release.</p></section></html>')
        o=run('045','nist_robotics_methods','id',body,{'original_attested':True,
                  'raw_source_url':'https://www.nist.gov/example'})
        self.assertEqual(o['processing_status'],'processed_partial')
        self.assertIn('method',[t['normalized_token'] for t in o['token_counts']])
        self.assertNotIn('navigation',[t['normalized_token'] for t in o['token_counts']])

    def test_twse_monthly_revenue_uses_secondary_profile_and_exact_company_period(self):
        records=[{'公司代號':'2453','資料年月':'11509','營業收入-當月營收':'10'},
                 {'公司代號':'2453','資料年月':'11510','營業收入-當月營收':'20'}]
        o=process({**META,'catalog_id':'100','source_key':'taiwan_twse_mops_issuer_and_revenue_archives',
                   'provider_record_id':'2453:11510','dataset_key':'twse_monthly_revenue'},
                  raw(records),{},expected_sha=digest(raw(records)))
        self.assertEqual(o['metadata_profile_id'],'ME-12@1.1.0')
        self.assertEqual(o['measurements'][0]['numeric_value'],20)
        ref=o['isic_assignment_evidence'][0]['evidence_ids'][0]
        eid={e['evidence_id']:e['artifact_id'] for e in o['evidence']}[ref]
        self.assertEqual(next(a['role'] for a in o['artifacts'] if a['artifact_id']==eid),'classification_reference')
