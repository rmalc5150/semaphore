"""Check a v1.1 archive replay against observations verified in the provider originals."""
from argparse import ArgumentParser
import json
from pathlib import Path


def verify(output):
    assert output['contract_version'] == '1.1.0'
    assert output['environment'] == 'sandbox'
    by = {o['catalog_id']:o for o in output['observations']}
    assert set(by) == {'084','085','094','066'}
    for o in by.values():
        assert o['processing_status'] == 'processed_partial'
        assert o['publication']['status'] == 'not_published'
        refs = {e['evidence_id']:e for e in o['evidence']}
        for row in o['field_records']:
            assert set(row['evidence_ids']) <= refs.keys()
    assert any(a['predicate']=='reports_year_over_year_value_added_growth' and a['literal_value']=='同比增长15.7%'
               for a in by['094']['assertions'])
    f = by['066']['measurements'][0]
    assert (f['numeric_value'],f['period_start'],f['period_end']) == (122.6503,'2026-11-13','2026-11-13')
    geo = by['085']
    table, = geo['tables']
    assert table['row_count'] is None and table['extracted_row_count'] >= 1
    cells = {(c['row'],c['column']):c for c in table['cells']}
    china, = [c['row'] for c in table['cells'] if c['raw_value']=='China']
    references = {e['evidence_id']:e['locator'] for e in geo['evidence']}
    assert 'national experts' in table['methodology']['description']
    assert references[table['methodology']['evidence_id']]['page'] == 15
    for col, count in ((3,34.54),(4,78.07)):
        cell = cells[china,col]
        assert (cell['numeric_value'],cell['unit']) == (count,'GW')
        loc = references[cell['evidence_id']]
        assert loc['page']==15 and len(loc['bbox'])==4
    assert any(e['event_type']=='document.release' and len(e['observations'])==1
               and e['observations'][0]['effective_at']=='2025-08-14'
               and not e['observations'][0]['historically_eligible'] for e in output['evidence_graph']['events'])
    for ident,lang in (('084','de'),('094','zh'),('085','en')):
        assert {s['original_language'] for s in by[ident]['language_segments']} == {lang}
    assert not by['066']['language_segments']
    assert any((s['subject'],s['verb'],s['object'])==('PV market','break','several records')
               for s in geo['svo'])


if __name__ == '__main__':
    p = ArgumentParser(description=__doc__)
    p.add_argument('run',type=Path)
    verify(json.loads(p.parse_args().run.read_bytes()))
    print('PASS: reviewed native claims, table cells and methodology, graph linkage, three languages, English SVO')
