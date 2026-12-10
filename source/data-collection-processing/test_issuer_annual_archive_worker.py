import hashlib
import unittest
from issuer_annual_archive_worker import (
    SEC, choose, evidence_pass, parse, ref, scope,
)


class AnnualArchiveTests(unittest.TestCase):
    def test_business_and_segment_same_original(self):
        html=b"""<html><body><h1>Item 1. Business</h1>
        <p>The principal activities of the group include electricity generation and distribution of power to commercial customers.</p>
        <h1>Operating Segments</h1><p>Revenue from external customers by operating segment.</p>
        <table><tr><th>Business</th><th>2025</th></tr><tr><td>Revenue - domestic power</td><td>123</td></tr></table>
        <h1>Item 1A. Risk Factors</h1><p>Our competitors operate casinos.</p></body></html>"""
        f={'source':SEC,'source_url':'https://www.sec.gov/Archives/edgar/data/2525/000000252526000008/a.htm',
           'filing_id':'0000002525-26-000008','issuer_key':'0000002525'}
        u,t=parse(html,f)
        e=evidence_pass(u)
        self.assertEqual(len(t),1)
        self.assertEqual(t[0]['rows'][0]['cells'],['Revenue - domestic power','123'])
        result,reason=choose({'filing_date':'2026-02-08'},{'business_passages':e,'scope':scope(e[0]['text'])},{'35':('D','35','Utilities')})
        self.assertIsNone(reason)
        self.assertEqual((result['isic_code'],result['scope']),('35','consolidated_group'))

    def test_bind_sec_primary_to_identity(self):
        raw=b'<html><body><p>Original</p></body></html>'
        with self.assertRaisesRegex(ValueError,'issuer_accession'):
            parse(raw,{'source':SEC,'source_url':'https://www.sec.gov/Archives/edgar/data/1/000000000126000001/x.htm',
                       'filing_id':'0000000001-26-000001','issuer_key':'0000000002'})

    def test_archive_key_resolution_no_unverified_source(self):
        h=hashlib.sha256(b'a').hexdigest()
        self.assertIn('research-data/source_documents',ref({'key':'source_documents/test/'+h,'sha256':h})['uri'])
        self.assertIsNone(ref({'s3_uri':'s3://unrelated/research-data/a','sha256':h}))
        self.assertIsNone(ref({'key':'source_documents/test/'+h}))

    def test_reviewed_mixed_activity_does_not_stage_an_incidental_cue(self):
        p={'filing_date':'2026-02-23'}
        x={'segment_review':{'hold':'near_even_external_sales'},'business_passages':[
            {'text':'The principal activity of the Company is property development.',
             'scope':'legal_entity','explicit_principal_activity':True,'locator':{},
             'isic_cues':[{'division':'68','exact_cue':'property development'}]}]}
        self.assertEqual(choose(p,x,{'68':('M','68','Real estate activities')}),(None,'near_even_external_sales'))

    def test_report_year_not_substituted_for_unknown_filing_date(self):
        p={'filing_date':None,'report_year':2025}
        x={'segment_review':{'code':'G','scope':'consolidated_group','basis':'verified external sales','evidence':[]}}
        c,reason=choose(p,x,{'G':('G','','Wholesale and retail trade')})
        self.assertIsNone(reason)
        self.assertEqual((c['isic_division'],c['filing_date_status']),(None,'not_recorded'))

    def test_scopes_do_not_conflate_entity_and_group(self):
        self.assertEqual(scope('The principal activities of the Company are selling vehicles.'),'legal_entity')
        self.assertEqual(scope('The Group manufactures equipment.'),'consolidated_group')
        self.assertEqual(scope('We manufacture equipment.'),'scope_unconfirmed')

if __name__=='__main__':unittest.main()
