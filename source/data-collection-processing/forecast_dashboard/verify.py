"""Verify both private listeners and interact with the deployed UI through the controller."""
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError,URLError
from urllib.request import Request,urlopen

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from metadata_profile_worker_controller import worker_connection,remote

BASE='http://127.0.0.1:8796'

def assert_loopback(output):
    listeners=[l.split()[3] for l in output.splitlines()[1:] if l.startswith('LISTEN')]
    assert listeners==['127.0.0.1:8796'],listeners


def get(path,**headers):
    with urlopen(Request(BASE+path,headers=headers),timeout=4) as r:return json.load(r)


def ensure_heartbeat():
    initial=get('/api/snapshot')
    for _ in range(12):
        time.sleep(1)
        latest=get('/api/snapshot')
        if latest['synced_at']>initial['synced_at']:
            assert latest['feed_age_seconds']<12
            return latest
    raise AssertionError('controller feed did not refresh')


def verify_ui():
    from playwright.sync_api import sync_playwright,expect
    baseline=next(x for x in get('/api/snapshot')['models'] if x['id']=='eodhd')['methods']['zero_change']['mae_by_horizon']
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,args=['--no-sandbox']);page=browser.new_page(viewport={'width':1366,'height':900})
        page.set_default_timeout(9000)
        errors=[]; off_origin=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:off_origin.append(r.url) if not r.url.startswith(BASE) else None)
        page.goto(BASE+'/',wait_until='networkidle')
        expect(page.locator('#live')).to_have_text('Live feed')
        expect(page.locator('#cards .card')).to_have_count(4)
        page.get_by_role('link',name='Data sources',exact=True).click()
        page.get_by_label('Search sources').fill('eodhd')
        expect(page.locator('#source-table tbody tr')).not_to_have_count(0)
        page.locator('#source-table button').first.click();expect(page.locator('#source-table .row-detail')).to_contain_text('Verified batch IDs')
        page.get_by_role('combobox',name='Coverage',exact=True).select_option('committed');expect(page.locator('#source-table tbody tr')).not_to_have_count(0)
        page.get_by_label('Search sources').fill('source not found sentinel');expect(page.locator('#source-table')).to_contain_text('No source matches')
        page.get_by_role('link',name='Batches',exact=True).click()
        page.get_by_role('combobox',name='Outcome',exact=True).select_option('committed')
        page.locator('#batch-table button').first.click();expect(page.locator('#batch-table .row-detail')).to_contain_text('Athena query ID')
        page.get_by_role('link',name='ML experiments',exact=True).click()
        page.get_by_role('combobox',name='Experiment',exact=True).select_option('eodhd');page.get_by_role('combobox',name='Horizon',exact=True).select_option('5')
        expect(page.locator('#model-detail')).to_contain_text(f"{baseline['5']:.2f}");expect(page.locator('#model-detail')).to_contain_text('Archived EODHD prices')
        page.get_by_role('combobox',name='Horizon',exact=True).select_option('1');expect(page.locator('#model-detail')).to_contain_text(f"{baseline['1']:.2f}")
        page.get_by_role('combobox',name='Experiment',exact=True).select_option('synthetic');expect(page.locator('#model-detail')).to_contain_text('Synthetic inputs and targets')
        page.get_by_role('link',name='Overview',exact=True).click()
        page.screenshot(path='/tmp/optima-forecast-dashboard-check.png',full_page=True)
        page.set_viewport_size({'width':390,'height':844});page.screenshot(path='/tmp/optima-forecast-dashboard-mobile-check.png',full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile document has horizontal overflow'
        assert not errors,errors
        assert not off_origin,off_origin
        browser.close()


def main():
    assert_loopback(subprocess.check_output(['ss','-lnt','( sport = :8796 )'],text=True))
    for _ in range(10):
        try:
            assert get('/healthz')['binding']=='loopback';break
        except URLError:
            time.sleep(1)
    else:raise AssertionError('controller tunnel did not become reachable')
    with worker_connection() as s:
        assert_loopback(remote(s,['ss','-lnt','( sport = :8796 )'],capture_output=True,text=True,check=True).stdout)
        remote(s,['systemctl','is-active','optima-forecast-dashboard.service'],check=True)
    subprocess.run(['systemctl','is-active','optima-forecast-dashboard-mirror.service'],check=True)
    for path,headers,status in [('/healthz',{'Host':'not-local.invalid'},403),('/controller-feed.json',{},404)]:
        try:get(path,**headers)
        except HTTPError as e: assert e.code==status,(path,e.code)
        else:raise AssertionError(f'Unexpectedly exposed {path}')
    live=ensure_heartbeat()
    assert len(live['sources'])==live['status']['catalogue_rows']>200
    verify_ui()
    print(json.dumps({'status':'passed','private_listeners':2,'fresh_feed_verified':True,'browser_views_verified':4,
                      'catalogue_rows':len(live['sources']),'source_keys_committed':live['status']['fresh_sources'],
                      'committed_observations':live['status']['fresh_committed_observations'],'processing_state':live['status']['status']},indent=2))

if __name__=='__main__':main()
