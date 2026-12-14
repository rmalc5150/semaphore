"""Verify both private listeners and interact with the deployed UI through the controller."""
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError,URLError
from urllib.request import Request,urlopen

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from metadata_profile_worker_controller import worker_connection,remote

BASE='http://127.0.0.1:8796'

def assert_loopback(output,port=8796):
    listeners=[l.split()[3] for l in output.splitlines()[1:] if l.startswith('LISTEN')]
    assert listeners==[f'127.0.0.1:{port}'],listeners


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


def click_diagram_stage(page, stage):
    diagram=page.locator('#workflow-diagram-image')
    coords=page.wait_for_function('''stage => {
        const area=document.querySelector(`#workflow-node-map area[data-stage="${stage}"]`);
        const {width,height}=document.querySelector('#workflow-diagram-image').getBoundingClientRect();
        const size=[width,height,width,height];
        const expected=area.dataset.bounds.split(',').map((value,i)=>Math.round(Number(value)*size[i])).join(',');
        return width>0 && area.coords===expected && expected;
    }''',arg=stage).json_value()
    x1,y1,x2,y2=map(int,coords.split(','))
    y=(y1+y2)/2
    diagram.evaluate('(img, y) => window.scrollBy(0,img.getBoundingClientRect().top+y-innerHeight/2)',y)
    image=diagram.bounding_box()
    page.mouse.click(image['x']+(x1+x2)/2,image['y']+y)


def verify_ui():
    from playwright.sync_api import sync_playwright,expect
    snapshot=get('/api/snapshot')
    baseline=next(x for x in snapshot['models'] if x['id']=='eodhd')['methods']['zero_change']['mae_by_horizon']
    registered={source['key'] for source in snapshot['sources']}
    observed={source['key'] for mode in ('daily','historical') for source in snapshot[mode]['sources']} | set(snapshot['datapoints']['sources'])
    catalogue_size=len(snapshot['sources'])+len(observed-registered)
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,args=['--no-sandbox']);page=browser.new_page(viewport={'width':1366,'height':900})
        page.set_default_timeout(9000)
        errors=[]; off_origin=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('request',lambda r:off_origin.append(r.url) if not r.url.startswith(BASE) else None)
        page.goto(BASE+'/',wait_until='networkidle')
        expect(page).to_have_title('Semaphore | Forecast operations')
        expect(page.locator('.brand')).to_have_text('Semaphore')
        expect(page.locator('.brand strong')).to_have_css('font-weight','300')
        expect(page.locator('#title')).to_have_css('font-weight','200')
        expect(page.locator('#subtitle')).to_have_css('font-weight','300')
        expect(page.locator('link[rel="icon"]')).to_have_attribute('href','/semaphoreLogo.webp')
        page.wait_for_function('document.querySelector(".brand img")?.naturalWidth === 48')
        assert page.evaluate('getComputedStyle(document.documentElement).backgroundColor') == 'oklch(0.129 0.042 264.695)'
        with urlopen(BASE+'/semaphoreLogo.webp',timeout=4) as logo:
            assert logo.headers.get_content_type() == 'image/webp'
            assert logo.read() == (HERE/'semaphoreLogo.webp').read_bytes()
        expect(page.locator('#live')).to_have_text('Live feed')
        expect(page.locator('#live')).to_have_css('font-weight','500')
        status_text='oklch(0.129 0.042 264.695)'
        expect(page.locator('#live')).to_have_css('background-color','oklch(0.765 0.177 163.223)')
        expect(page.locator('#live')).to_have_css('color',status_text)
        expect(page.locator('.nav-link[aria-current]')).to_have_css('background-color','oklch(0.372 0.044 257.287)')
        expect(page.locator('.nav-link[aria-current]')).to_have_css('box-shadow','none')
        caution=page.locator('#readiness .pill').filter(has_text='Synthetic only')
        expect(caution).to_have_css('background-color','oklch(0.828 0.189 84.429)')
        expect(caution).to_have_css('color',status_text)
        expect(page.locator('#cards .card')).to_have_count(4)
        expect(page.locator('#cards .big').first).to_have_css('font-weight','200')
        page.get_by_role('link',name='Metadata',exact=True).click()
        expect(page).to_have_url(BASE+'/#metadata')
        expect(page.locator('#title')).to_have_text('Metadata')
        expect(page.locator('#metadata > #metadata-batches')).to_be_visible()
        expect(page.locator('[data-engine-detail]')).to_have_count(27)
        expect(page.get_by_role('heading',name='Ten-record pilot',exact=True)).to_have_count(0)
        official_pdf=page.locator('[data-engine-detail="ME-08"]')
        official_pdf.locator('summary').click()
        expect(official_pdf).to_contain_text('ME-08@1.2.0-draft')
        expect(official_pdf).to_contain_text('RDS linkage')
        expect(official_pdf).to_contain_text('Associated data sources')
        announcements=page.locator('[data-engine-detail="ME-02"]')
        announcements.locator('summary').click()
        announcements.locator('a[href="#source-007"]').click()
        expect(page.locator('#source-table .engine-pilot-details')).to_contain_text('1,387,200 shares')
        expect(page.locator('#source-table .engine-pilot-details')).to_contain_text('Exchange regulator')
        page.get_by_role('link',name='Data sources',exact=True).click()
        expect(page.get_by_role('link',name='Batches',exact=True)).to_have_count(0)
        expect(page.locator('#sources #metadata-batches')).to_have_count(0)
        expect(page.locator('#metadata-batches')).to_be_hidden()
        expect(page.locator('#catalogue-total')).to_have_css('background-color','oklch(0.869 0.022 252.894)')
        expect(page.locator('#catalogue-total')).to_have_css('color',status_text)
        expect(page.get_by_role('columnheader',name='Daily collection',exact=True)).to_be_visible()
        expect(page.get_by_role('columnheader',name='Historical collection',exact=True)).to_be_visible()
        expect(page.locator('#source-table tr.clickrow')).to_have_count(catalogue_size)
        expect(page.locator('#source-table [data-status-mode="daily"] .pill')).to_have_count(catalogue_size)
        expect(page.locator('#source-table [data-status-mode="historical"] .pill')).to_have_count(catalogue_size)
        expect(page.locator('#source-table [data-metadata-processing] .pill')).to_have_count(catalogue_size)
        expect(page.get_by_role('combobox',name='Sort',exact=True)).to_have_count(0)
        expect(page.get_by_role('button',name='Next',exact=True)).to_have_count(0)
        expect(page.locator('#source-audit-summary')).to_contain_text(f"{snapshot['datapoints']['rows']:,}")
        expect(page.locator('#source-audit-summary')).to_contain_text(f"{snapshot['metadata_publication']['totals']['rows']:,}")
        columns=('Source','Daily collection','Historical collection','Profile','Metadata processing','Coverage','Collected rows','Metadata rows','Test rows','Proposed metatags')
        for index,label in enumerate(columns):
            numeric=6<=index<=8
            header=page.get_by_role('columnheader',name=label,exact=True)
            button=header.get_by_role('button',name=label,exact=True)
            directions=('descending','ascending') if index==0 or numeric else ('ascending','descending')
            for direction in directions:
                button.click()
                expect(header).to_have_attribute('aria-sort',direction)
                expect(button).to_be_focused()
                ordered=page.locator('#source-table tr.clickrow').evaluate_all('''(rows, {index, numeric, direction}) => {
                    const collator=new Intl.Collator('en',{numeric:true,sensitivity:'base'});
                    const values=rows.map(row=>index===0
                        ? row.cells[0].querySelector('button').textContent.trim().slice(0,-2)
                        : row.cells[index].textContent.trim());
                    const recorded=values.filter(value=>value!=='—');
                    if(values.slice(0,recorded.length).includes('—'))return false;
                    const sign=direction==='ascending'?1:-1;
                    return recorded.slice(1).every((value,i)=>{
                        const order=numeric?Number(recorded[i].replaceAll(',',''))-Number(value.replaceAll(',',''))
                            :collator.compare(recorded[i],value);
                        return order*sign<=0;
                    });
                }''',{'index':index,'numeric':numeric,'direction':direction})
                assert ordered,(label,direction)
        page.get_by_role('columnheader',name='Source',exact=True).get_by_role('button').click()
        page.get_by_label('Search sources').fill('eodhd')
        expect(page.locator('#source-table tbody tr')).not_to_have_count(0)
        page.locator('#source-table tr.clickrow button').first.click();expect(page.locator('#source-table .row-detail')).to_contain_text('Verified batch IDs')
        market=page.locator('#source-table [data-source="003"]')
        if market.get_attribute('aria-expanded') != 'true':
            market.click()
        stored=page.get_by_role('region',name='Stored datapoints',exact=True)
        part=snapshot['datapoints']['sources']['eodhd_market'][0]
        expect(stored).to_contain_text(f"{part['rows']:,} committed datapoints")
        expect(stored.get_by_role('link',name='Batch manifest')).to_have_count(1)
        stored.get_by_role('button',name='Browse records').click()
        first=stored.locator('.archive-records summary').first
        expect(first).to_be_visible(timeout=22000)
        name=first.inner_text()
        stored.get_by_role('button',name='Next records').click()
        expect(first).to_be_visible(timeout=22000)
        expect(first).not_to_have_text(name)
        first.click()
        expect(stored.locator('.archive-records details[open] pre')).to_contain_text('record')
        metadata=page.get_by_role('region',name='Metadata labels',exact=True)
        expect(metadata.get_by_role('table',name='Assigned metadata labels')).to_contain_text('measurements')
        expect(metadata).to_contain_text('ME-20@1.1.0')
        versions=snapshot['metadata_publication']['sources']['eodhd_market']['versions']
        assert versions
        latest=max(versions,key=lambda version: (versions[version]['latest_verified_at'],version))
        market_row=page.locator('#source-table tr.clickrow').filter(has=page.locator('[data-source="003"]'))
        expect(market_row.locator('[data-metadata-processing]')).to_contain_text(f'Processed · {latest}')
        expect(metadata).to_contain_text('Published metadata contract versions')
        overview=page.get_by_role('region',name='Source overview',exact=True)
        market_entry=next(source['overview'] for source in snapshot['sources'] if source['id']=='003')
        expect(overview.locator('dl > div')).to_have_count(len(market_entry['fields']))
        for index,(field,value) in enumerate(market_entry['fields']):
            detail=overview.locator('dl > div').nth(index)
            if field:
                expect(detail.locator('dt')).to_have_text(field)
            expect(detail.locator('dd')).to_have_text(value)
        expect(overview.locator('a[href^="https://s3.console.aws.amazon.com/"]').first).to_be_visible()
        expect(page.get_by_role('heading',name='Available data',exact=True)).to_be_visible()
        expect(page.get_by_role('heading',name='Processing route',exact=True)).to_be_visible()
        page.locator('[data-native-route="003"] summary').click()
        expect(page.get_by_role('table',name='Native metadata field coverage')).to_contain_text('measurements')
        expect(page.locator('#source-table .row-detail')).to_contain_text('listing-day qualification')
        page.get_by_role('combobox',name='Coverage',exact=True).select_option('committed');expect(page.locator('#source-table tbody tr')).not_to_have_count(0)
        page.get_by_label('Search sources').fill('source not found sentinel');expect(page.locator('#source-table')).to_contain_text('No source matches')
        page.get_by_role('combobox',name='Coverage',exact=True).select_option('')
        expect(page.get_by_role('link',name='Daily collection',exact=True)).to_have_count(0)
        expect(page.get_by_role('link',name='Historical collection',exact=True)).to_have_count(0)
        page.get_by_label('Search sources').fill('uspto_odp')
        page.locator('#source-table [data-source="040"]').click()
        expect(page.get_by_role('region',name='Source overview')).to_contain_text('Separate office batch')
        page.locator('#source-table [data-source="063"]').click()
        expect(page.get_by_role('region',name='Source overview')).to_contain_text('063 USPTO Office Actions [uspto_odp]')
        expect(page.get_by_role('region',name='Source overview')).not_to_contain_text('Separate office batch')
        page.get_by_label('Search sources').fill('finlight')
        finlight=page.locator('#source-table [data-source="011"]')
        row=page.locator('#source-table tr.clickrow').filter(has=page.locator('[data-source="011"]'))
        expect(row.locator('[data-status-mode="daily"] .pill')).to_be_visible()
        expect(row.locator('[data-status-mode="historical"] .pill')).to_be_visible()
        finlight.click()
        expect(page.get_by_role('region',name='Metadata labels').get_by_text('news.article_id',exact=True)).to_be_visible()
        expect(page.get_by_role('region',name='Source overview')).to_contain_text('011 Finlight news [finlight]')
        daily=page.locator('[data-collection="daily:011"]')
        daily.locator('summary').click()
        expect(daily).to_contain_text('News capture checkpoint')
        expect(daily).to_contain_text('Athena route verified')
        expect(daily).to_contain_text('Last checked')
        historical=page.locator('[data-collection="historical:011"]')
        historical.locator('summary').click()
        expect(historical).to_contain_text('Earlier capture checkpoint')
        expect(historical).to_contain_text('Next cursor')
        expect(historical).to_contain_text('i-08311762628a9830f')
        page.get_by_label('Search sources').fill('marketaux')
        marketaux=page.locator('#source-table tr.clickrow')
        expect(marketaux).to_have_count(1)
        expect(marketaux).to_contain_text('Collection only')
        expect(marketaux.locator('[data-status-mode="historical"] .pill')).to_have_text('No record')
        marketaux.get_by_role('button').click()
        expect(page.get_by_role('region',name='Source overview')).to_contain_text('No matching entry')
        page.locator('[data-collection="daily:collection:marketaux"] summary').click()
        expect(page.locator('[data-collection="daily:collection:marketaux"]')).to_contain_text('News capture checkpoint')
        page.get_by_label('Search sources').fill('500 Global portfolio and cohorts')
        page.locator('#source-table [data-source="138"]').click()
        proposed=page.get_by_role('region',name='Proposed metatags')
        expect(proposed.get_by_text('publication_context.intended_audiences[].code',exact=True)).to_be_visible()
        expect(proposed.get_by_text('html.canonical_url',exact=True)).to_be_visible()
        assert proposed.evaluate('''plan => [...plan.querySelectorAll('.engine-tag-group')].every(group =>
          group.querySelector('h4').getBoundingClientRect().bottom <= group.querySelector('ul').getBoundingClientRect().top)''')
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Source catalogue has horizontal document overflow on mobile'
        assert proposed.evaluate('''plan => plan.clientWidth <= plan.closest('.table-scroll').clientWidth'''), 'Proposed tags exceed the visible catalogue width'
        page.set_viewport_size({'width':1366,'height':900})
        page.evaluate("location.hash='history'")
        expect(page).to_have_url(BASE+'/#sources')
        page.get_by_role('link',name='ML workflow',exact=True).click()
        expect(page.locator('#workflow-jobs .workflow-job')).to_have_count(18)
        expect(page.locator('#workflow-detail')).to_contain_text('Point-in-time evidence store')
        page.get_by_role('button',name='Add configuration',exact=True).click()
        editor=page.get_by_role('dialog',name='Add configuration')
        expect(editor.get_by_label('Configuration name')).to_be_visible()
        expect(editor.get_by_label('Start from')).to_have_value('1@1')
        editor.get_by_role('button',name='Cancel').click()
        page.get_by_role('button',name='Edit node').click()
        editor=page.get_by_role('dialog',name='Edit Point-in-time evidence store')
        expect(editor.get_by_label('Implementation')).to_have_value('forecast_workflow.store_point_in_time_evidence@1')
        expect(editor.get_by_role('button',name='Save new revision')).to_be_visible()
        editor.get_by_role('button',name='Cancel').click()
        expect(page.get_by_role('button',name='Delete configuration')).to_be_visible()
        diagram=page.locator('#workflow-diagram-image')
        expect(diagram).to_have_attribute('alt',re.compile('18 stages and 27 connections'))
        page.wait_for_function('document.querySelector("#workflow-diagram-image")?.naturalWidth > 0')
        diagram_section=page.get_by_role('region',name='Workflow diagram',exact=True)
        expect(diagram_section).to_have_css('background-color','rgba(0, 0, 0, 0)')
        expect(diagram_section.get_by_role('heading')).to_have_count(0)
        expect(page.locator('#workflow-diagram')).to_have_css('overflow','visible')
        expect(page.locator('#workflow-diagram')).to_have_css('max-height','none')
        assert diagram.evaluate('(img) => img.height') > page.viewport_size['height']
        expect(page.get_by_role('button',name=re.compile('^(Zoom (in|out)|Fit (width|all))$'))).to_have_count(0)
        expect(page.get_by_role('link',name='Download SVG')).to_be_visible()
        page.get_by_text('Mermaid source',exact=True).click()
        expect(page.locator('.diagram-source pre')).to_contain_text('J -.->|Next eligible update| H')
        expect(page.locator('.diagram-source pre')).to_have_css('overflow','visible')
        click_diagram_stage(page,'R')
        expect(page.locator('#workflow-detail h2')).to_have_text('Calibration and evaluation')
        expect(page.locator('#workflow-detail')).to_be_focused()
        page.locator('#workflow-jobs [data-stage="H"]').click()
        expect(page.locator('#workflow-detail')).to_contain_text('Next eligible update')
        page.locator('#workflow-detail [data-stage="J"]').click()
        expect(page.locator('#workflow-detail h2')).to_have_text('Latent graph')
        page.goto(BASE+'/#batches')
        expect(page).to_have_url(BASE+'/#metadata-batches')
        expect(page.get_by_role('link',name='Metadata',exact=True)).to_have_attribute('aria-current','page')
        batch_picker=page.locator('#metadata-batch-picker')
        batch_picker.get_by_role('combobox',name='Source',exact=True).select_option('003')
        batch_picker.get_by_role('button',name='Browse datapoints').click()
        batch_picker.locator('[data-batch-record]').first.check(timeout=22000)
        selection=page.get_by_role('table',name='Selected datapoints and engines')
        expect(selection.get_by_role('checkbox',name=re.compile('ME-20@1.1.0'))).to_be_checked()
        expect(page.get_by_role('button',name='Run metadata batch')).to_be_enabled()
        selection.get_by_role('button',name='Remove').click()
        expect(page.get_by_role('button',name='Run metadata batch')).to_be_disabled()
        expect(page.locator('#metadata-batch-results')).to_be_visible()
        page.locator('#publication-batches summary').click()
        page.get_by_role('combobox',name='Outcome',exact=True).select_option('committed')
        page.locator('#batch-table button').first.click();expect(page.locator('#batch-table .row-detail')).to_contain_text('Athena query ID')
        page.get_by_role('link',name='ML experiments',exact=True).click()
        expect(page.get_by_role('combobox',name='Test',exact=True)).to_have_value('A')
        expect(page.locator('#model-detail')).to_contain_text('First workflow execution')
        expect(page.locator('#model-detail')).to_contain_text('Blocked')
        problem=page.locator('#model-detail .pill').filter(has_text='Blocked')
        expect(problem).to_have_css('background-color','oklch(0.712 0.194 13.428)')
        expect(problem).to_have_css('color',status_text)
        page.get_by_role('combobox',name='Configuration',exact=True).select_option('2@1')
        page.get_by_role('combobox',name='Horizon',exact=True).select_option('5')
        expect(page.locator('#model-detail')).to_contain_text(f"{baseline['5']:.2f}");expect(page.locator('#model-detail')).to_contain_text('EODHD price-only holdout')
        page.get_by_role('combobox',name='Horizon',exact=True).select_option('1');expect(page.locator('#model-detail')).to_contain_text(f"{baseline['1']:.2f}")
        page.get_by_role('combobox',name='Configuration',exact=True).select_option('3@1')
        expect(page.locator('#model-detail')).to_contain_text('Synthetic inputs and targets')
        page.get_by_role('link',name='ML workflow',exact=True).click()
        expect(page.get_by_role('combobox',name='Configuration',exact=True)).to_have_value('3@1')
        expect(page.locator('#workflow-jobs .workflow-job')).to_have_count(6)
        expect(diagram).to_have_attribute('alt',re.compile('6 stages and 7 connections'))
        page.get_by_role('combobox',name='Configuration',exact=True).select_option('1@1')
        page.wait_for_function('document.querySelector("#workflow-diagram-image")?.naturalWidth > 0')
        page.screenshot(path='/tmp/optima-forecast-mermaid-check.png',full_page=False)
        page.set_viewport_size({'width':390,'height':844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Workflow mobile page has horizontal overflow'
        assert diagram.evaluate('(img) => img.width < img.naturalWidth'), 'Diagram did not resize to mobile width'
        click_diagram_stage(page,'R')
        expect(page.locator('#workflow-detail h2')).to_have_text('Calibration and evaluation')
        page.set_viewport_size({'width':1366,'height':900})
        page.get_by_role('link',name='Overview',exact=True).click()
        page.screenshot(path='/tmp/optima-forecast-dashboard-check.png',full_page=True)
        page.set_viewport_size({'width':390,'height':844});page.screenshot(path='/tmp/optima-forecast-dashboard-mobile-check.png',full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile document has horizontal overflow'
        assert not errors,errors
        assert not off_origin,off_origin
        browser.close()


def verify_controls():
    from playwright.sync_api import sync_playwright, expect

    def submit(page, label):
        with page.expect_response(lambda response: response.url.endswith('/api/cockpit/jobs') and response.request.method=='POST') as pending:
            page.get_by_role('button', name=label, exact=True).click()
        reply = pending.value
        assert reply.status == 202, reply.json()
        return reply.json()['id']

    def wait_job(identifier):
        for _ in range(45):
            job = next(j for j in get('/api/cockpit')['jobs'] if j['id']==identifier)
            if job['state'] not in {'queued','running','cancelling'}:
                assert job['state']=='complete', job
                return job['result']
            time.sleep(1)
        raise AssertionError('Control validation job failed to complete in time')

    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,args=['--no-sandbox'])
        page=browser.new_page(viewport={'width':1366,'height':900})
        page.set_default_timeout(11000)
        page.goto(BASE+'/#workflow',wait_until='networkidle')
        expect(page.locator('#workflow-node-map area')).to_have_count(18)
        click_diagram_stage(page,'B')
        expect(page.locator('#workflow-detail h2')).to_have_text('Point-in-time evidence store')
        expect(page.locator('#workflow-detail')).to_be_focused()
        page.locator('#stage-controls [name=test]').fill('Cockpit-check')
        evidence=submit(page,'Run stage')
        assert wait_job(evidence)['jobs']['B']['metrics']['eligible']>0
        page.locator('#workflow-jobs [data-stage="K"]').click()
        page.locator('#stage-controls [name=test]').fill('Cockpit-check')
        page.locator('#stage-controls [name=iterations]').fill('5')
        regime=wait_job(submit(page,'Run stage'))['jobs']['K']['metrics']
        assert regime['market_run']=='DAM' and regime['holdout_rows']>0
        assert abs(sum(regime['latest_filtered_state'])-1)<1e-8

        page.get_by_role('combobox',name='Configuration',exact=True).select_option('3@1')
        page.locator('#workflow-jobs [data-stage="FUSED"]').click()
        page.locator('#stage-controls [name=test]').fill('Cockpit-check')
        page.locator('#stage-controls [name=epochs]').fill('1')
        result=wait_job(submit(page,'Run holdout calibration'))
        assert result['settings']['epochs']==1 and result['metrics']['holdout_rows']>0
        page.get_by_role('link',name='ML experiments',exact=True).click()
        page.get_by_role('combobox',name='Test',exact=True).select_option('Cockpit-check')
        expect(page.locator('#model-detail')).to_contain_text('Synthetic inputs and targets')

        page.get_by_role('link',name='ML workflow',exact=True).click()
        page.locator('#workflow-config').select_option('2@1')
        page.locator('#workflow-jobs [data-stage="TFT"]').click()
        page.locator('#stage-controls [name=test]').fill('Cockpit-check')
        page.locator('#stage-controls [name=epochs]').fill('1')
        market=wait_job(submit(page,'Run holdout calibration'))
        assert market['metrics']['scope']=='retrospective' and market['metrics']['holdout_rows']>0

        page.get_by_role('link',name='Data sources',exact=True).click()
        page.get_by_label('Search sources').fill('eodhd_market')
        page.locator('#source-table [data-source="003"]').click()
        page.get_by_role('button',name='Tag controls',exact=True).click()
        page.locator('#source-controls [name=field]').fill('measurements')
        page.locator('#source-controls [name=limit]').fill('1')
        replay=wait_job(submit(page,'Recheck metadata tag'))
        assert replay['checked']==1 and replay['rows_with_tag']==1, replay
        browser.close()
    print('Clickable Mermaid nodes, evidence execution, regime and benchmark calibrations, and source tag replay verified.',flush=True)


def main():
    for _ in range(10):
        try:
            assert get('/healthz')['binding']=='loopback';break
        except URLError:
            time.sleep(1)
    else:raise AssertionError('controller tunnel did not become reachable')
    assert_loopback(subprocess.check_output(['ss','-lnt','( sport = :8796 )'],text=True))
    with worker_connection() as s:
        assert_loopback(remote(s,['ss','-lnt','( sport = :8796 )'],capture_output=True,text=True,check=True).stdout)
        assert_loopback(remote(s,['ss','-lnt','( sport = :8797 )'],capture_output=True,text=True,check=True).stdout,8797)
        remote(s,['systemctl','is-active','optima-forecast-dashboard.service'],check=True)
    subprocess.run(['systemctl','is-active','optima-forecast-dashboard-mirror.service'],check=True)
    for path,headers,status in [('/healthz',{'Host':'not-local.invalid'},403),('/controller-feed.json',{},404)]:
        try:get(path,**headers)
        except HTTPError as e: assert e.code==status,(path,e.code)
        else:raise AssertionError(f'Unexpectedly exposed {path}')
    live=ensure_heartbeat()
    assert_loopback(subprocess.check_output(['ss','-lnt','( sport = :8797 )'],text=True),8797)
    assert len(live['sources'])==live['status']['catalogue_rows']>200
    audit=live['source_audit']['summary']
    assert audit['catalogue_routes']==len(live['sources'])
    assert audit['audited_rows']==sum(source['audit']['audited'] for source in live['sources'])
    verify_ui()
    if '--controls' in sys.argv:
        verify_controls()
    assert len(live['workflow']['stages']) == 18 and len(live['workflow']['connections']) == 27
    configs=live['workflow_configurations']
    recorded = {(c['key'],t['test'],t['state']) for c in configs for t in c['tests']}
    assert {('1@1','A','blocked'),('2@1','A','complete'),('3@1','A','complete')} <= recorded
    print(json.dumps({'status':'passed','private_listeners':2,'fresh_feed_verified':True,'browser_views_verified':6,
                      'historical_sources':len(live['historical']['sources']),'daily_sources':len(live['daily']['sources']),
                      'catalogue_rows':len(live['sources']),'source_keys_committed':live['status']['fresh_sources'],
                      'committed_observations':live['status']['fresh_committed_observations'],'processing_state':live['status']['status']},indent=2))

if __name__=='__main__':main()
