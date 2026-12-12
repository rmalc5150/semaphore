'use strict';
const $ = id => document.getElementById(id);
const fmt = new Intl.NumberFormat('en-US');
const count = v => Number.isFinite(v) ? fmt.format(v) : '—';
const dec = v => Number.isFinite(v) ? v.toFixed(2) : '—';
const pct = v => Number.isFinite(v) ? `${(100*v).toFixed(1)}%` : '—';
const esc = v => String(v ?? '—').replace(/[&<>"']/g, a=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[a]));
const words = v => String(v || 'Unknown').replace(/[_:]+/g,' ').replace(/^./,c=>c.toUpperCase());
const utc = v => v ? String(v).slice(0,19).replace('T',' ')+' UTC' : '—';
const pill = (label, cls='') => `<span class="pill ${esc(cls)}">${esc(label)}</span>`;
const progress = (v,m,label,green=false) => `<progress${green?' class="progress-green"':''} aria-label="${esc(label)}" value="${Math.max(0, Math.min(Number(m)||1,Number(v)||0))}" max="${Math.max(1,Number(m)||1)}"></progress>`;
const no = v => `<div class="empty">${esc(v)}</div>`;
const tabs={overview:['Overview','Forecast operations','Follow source evidence through metadata, publication, and model testing.'],
  sources:['Data sources','Data sources','See the profile, receipts, and admission outcome for each catalogue route.'],
  batches:['Batches','Batch ledger','Separate intake and extraction attempts from verified RDS and Athena releases.'],
  models:['ML experiments','ML experiments','Compare forecasts on the same holdout. Keep synthetic tests separate from market evidence.']};
const sourceLabels={committed:'Committed',not_admitted:'Checked, no admission',pending:'Pending review',no_receipt:'No receipt found',held:'On hold'};
const batchLabels={committed:'Committed',no_admission:'No admission',processing:'Processing',planned:'Reading receipts',pending_publish:'Publishing'};
const stages=[['Read receipts','Check committed input'],['Check originals','Verify and parse source bytes'],['Extract metadata','Apply versioned tags and links'],['Publish and verify','Read back RDS and Athena'],['Calibrate ML','Compare on a locked holdout']];
const modelLabels={zero_change:'Zero change',ridge_market_only:'Ridge · market only',tft_style_market_only:'TFT-style · market only',
  ridge_market:'Ridge · market only',ridge_all_signals:'Ridge · all factors',tft_style_market:'TFT-style · market only',tft_style_all_signals:'TFT-style · fused factors'};
const sourcePageSize=20;
let data=null, view='overview', lastSignature='', sourcePage=0, sourceOpen=null, batchOpen=null, requestRunning=false;
function updateNav() {
  const route=location.hash.slice(1); view=Object.hasOwn(tabs,route)?route:'overview';
  for (const a of document.querySelectorAll('[data-view]')) {
    if(a.dataset.view===view)a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current');
  }
  for(const route of Object.keys(tabs))$(route).hidden=route!==view;
  $('location').textContent=tabs[view][0].toUpperCase(); $('title').textContent=tabs[view][1]; $('subtitle').textContent=tabs[view][2];
  if(data)renderView();
  window.scrollTo(0,0);
}
function paintConnection(value,msg) {
  const live=$('live'); const label={live:'Live feed',stale:'Feed delayed',waiting:'Connecting',held:'Disconnected'};
  if(live.textContent!==label[value]){live.textContent=label[value];live.className=`pill ${value}`;}
  $('last-sync').textContent=msg;
}
function notice(msg='') {$('notice').hidden=!msg;$('notice').textContent=msg;}
function metric(title,icon,num,sub,n=null,m=null,okay=false){
  return `<article class="card"><div class="card-top">${esc(title)}<span class="metric-icon" aria-hidden="true">${esc(icon)}</span></div><strong class="big">${count(num)}</strong>${m?progress(n,m,title,okay):''}<small>${esc(sub)}</small></article>`;
}
function readiness(){
  const real=data.models.find(e=>e.id==='eodhd'), mock=data.models.find(e=>e.id==='synthetic');
  return `<div class="ready-line"><div><strong>EODHD raw closes</strong><small>${real?`${count(real.holdout_rows)} holdout outputs · price only`:'No result received'}</small></div>${pill(real?'Benchmarked':'Awaiting result',real?'green':'')}</div>
  <div class="ready-line"><div><strong>Neural factor fusion</strong><small>Separate channels feed a TFT-style temporal model</small></div>${pill(mock?'Synthetic only':'Awaiting result','blue')}</div>
  <div class="ready-line"><div><strong>Metadata and graph inputs</strong><small>Need dated listing matches and evidence available at the forecast cutoff</small></div>${pill('Not evaluated','waiting')}</div>`;
}
function details(items){return `<dl>${items.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>`;}
function batchTable(xs,interactive=true){
  if(!xs.length)return no('No batches match this view.');
  return `<div class="table-scroll"><table><thead><tr><th scope="col">Batch</th><th scope="col">Outcome</th><th scope="col" class="num">Candidates</th><th scope="col" class="num">Admitted</th><th scope="col" class="num">Committed</th><th scope="col" class="num">Sources</th></tr></thead><tbody>${xs.map(b=>{
    const open=interactive&&batchOpen===b.id;
    return `<tr class="clickrow"><td>${interactive?`<button class="expand" data-batch="${esc(b.id)}" aria-expanded="${open}">${esc(b.id)} ${open?'−':'+'}</button>`:`<strong>${esc(b.id)}</strong>`}<small class="key">${esc(utc(b.seen_at))}</small></td><td>${pill(batchLabels[b.status]||words(b.status),b.status)}</td><td class="num">${count(b.candidates)}</td><td class="num">${count(b.admitted)}</td><td class="num">${count(b.committed)}</td><td class="num">${b.status==='committed'?count(b.source_count):'—'}</td></tr>${open?`<tr class="row-detail"><td colspan="6">${details([['Input lane',b.input_lane],['Input receipts',count(b.receipts)],['Sources in sampling plan',count(b.sources_in_plan)],['Assertions',count(b.assertions)],['Producer',b.version],['Athena query ID',b.athena_query_id],['Top sample failures',b.top_failures.map(([k,n])=>`${words(k)} (${count(n)})`).join(' · ')||'None recorded']])}</td></tr>`:''}`;
  }).join('')}</tbody></table></div>`;
}
function renderOverview(){
  const s=data.status, active=data.active;
  $('cards').innerHTML=[metric('Committed observations','↗',s.fresh_committed_observations,`${count(s.target)} row target${s.observation_target_met?' reached':''}`,s.fresh_committed_observations,s.target,s.observation_target_met),
    metric('Distinct sources committed','▤',s.fresh_sources,`${count(s.minimum_distinct_sources)} minimum · ${count(s.stretch_distinct_sources)} stretch`,s.fresh_sources,s.minimum_distinct_sources,s.source_target_met),
    metric('Verified batches','⇄',s.fresh_batches,`${count(s.fresh_assertions_committed)} versioned assertions`),
    metric('Free-text records','≡',s.fresh_free_text_records,'Records with the free-text extraction pass')].join('');
  const running=s.status==='running'||s.status==='alternate_archive_admission';
  const halted=s.status&&s.status.includes('before');
  $('run-state').className=`pill ${running?'blue':halted?'waiting':'green'}`;
  $('run-state').textContent=running?(s.observation_target_met&&!s.source_target_met?'Source coverage pass':'Run active'):({direct_source_routes_exhausted_before_source_target:'Source routes exhausted',direct_inventory_exhausted_before_targets:'Direct inventory exhausted',volume_and_minimum_source_target_met:'Minimum targets met',volume_and_stretch_source_target_met:'Stretch targets met'}[s.status]||words(s.status));
  const phase=active?.phase;
  $('steps').innerHTML=stages.map(([title,hint],i)=>`<div class="step ${title===phase?'hot':''}"><span class="step-num">0${i+1}</span><strong>${esc(title)}</strong><small>${esc(hint)}</small></div>`).join('');
  $('active-run').hidden=!active;
  if(active){const p=active.progress;$('active-run').innerHTML=`<div><strong>${esc(active.id)} · ${esc(active.phase)}</strong><small>${esc(active.progress_label||(active.candidates!=null?`${count(active.candidates)} frame candidates`:'Waiting for batch counters'))}</small></div>${p?`<div>${progress(p[0],p[1],active.progress_label)}<small>${count(p[0])} / ${count(p[1])}</small></div>`:''}`;}
  const totals={}; for(const src of data.sources)totals[src.state]=(totals[src.state]||0)+1;
  $('coverage').innerHTML=Object.entries(sourceLabels).map(([key, label])=>`<div class="cov-line"><span>${esc(label)}</span><strong>${count(totals[key]||0)}</strong>${progress(totals[key],data.sources.length,label,key==='committed')}</div>`).join('')+
    `<small class="muted">${count(data.sources.length)} catalogue routes · ${count(s.distinct_source_keys)} distinct source keys in inventory</small>`;
  $('readiness').innerHTML=readiness();
  $('recent').innerHTML=batchTable(data.batches.slice(-5).reverse(),false);
}
function reloadProfiles(){
  const p=$('source-profile'), value=p.value;
  const profiles=[...new Set(data.sources.map(s=>s.profile).filter(Boolean))].sort();
  const options='<option value="">All profiles</option>'+profiles.map(v=>`<option>${esc(v)}</option>`).join('');
  if(p.dataset.options!==options){p.innerHTML=options;p.value=profiles.includes(value)?value:'';p.dataset.options=options;}
}
function renderSources(){
  reloadProfiles();
  const query=$('source-search').value.trim().toLowerCase(), stage=$('source-state').value, profile=$('source-profile').value, sort=$('source-sort').value;
  let result=data.sources.filter(s=>(!stage||s.state===stage)&&(!profile||s.profile===profile)&&(!query||[s.id,s.key,s.name,s.profile,s.blocker,words(s.blocker),s.next_action,words(s.next_action)].some(v=>String(v||'').toLowerCase().includes(query))));
  result.sort((a,b)=>(sort==='volume'?b.committed-a.committed:sort==='blockers'?b.not_admitted-a.not_admitted:0)||String(a.name).localeCompare(String(b.name)));
  const pages=Math.max(1,Math.ceil(result.length/sourcePageSize));sourcePage=Math.min(sourcePage,pages-1);
  const base=sourcePage*sourcePageSize,current=result.slice(base,base+sourcePageSize);
  $('catalogue-total').textContent=`${count(data.sources.length)} catalogue routes`;
  $('source-summary').textContent=result.length?`Showing ${count(base+1)}–${count(base+current.length)} of ${count(result.length)} routes`:'0 matching routes';
  $('source-table').innerHTML=!result.length?no('No source matches these filters. Try a broader search.'):`<div class="table-scroll"><table><thead><tr><th scope="col">Source</th><th scope="col">Profile</th><th scope="col">Coverage</th><th scope="col" class="num">Receipts sampled</th><th scope="col" class="num">Committed rows</th></tr></thead><tbody>${current.map(s=>{
    const open=sourceOpen===s.id;
    return `<tr class="clickrow"><td><button class="expand" data-source="${esc(s.id)}" aria-expanded="${open}">${esc(s.name||s.key)} ${open?'−':'+'}</button><small class="key">${esc(s.id)} · ${esc(s.key)}</small></td><td>${esc(s.profile||'—')}</td><td>${pill(sourceLabels[s.state]||words(s.state),s.state)}</td><td class="num">${count(s.receipts_sampled)}</td><td class="num">${count(s.committed)}</td></tr>${open?`<tr class="row-detail"><td colspan="5">${details([['Source configuration',words(s.configured_state)],['Receipts in bounded inventory',count(s.available_receipts)],['Frame candidates',count(s.candidates)],['Sampled records not admitted',count(s.not_admitted)],['Alternate archive routes checked',count(s.alternate_paths)],['Observed blocker',s.blocker?words(s.blocker):'—'],['Next action',s.next_action?words(s.next_action):'—'],['Verified batch IDs',s.batches.join(', ')||'—']])}</td></tr>`:''}`;
  }).join('')}</tbody></table></div>`;
  $('source-pager').innerHTML=pages>1?`<button data-page="-1" ${sourcePage===0?'disabled':''}>Previous</button><span>Page ${sourcePage+1} of ${pages}</span><button data-page="1" ${sourcePage+1>=pages?'disabled':''}>Next</button>`:'';
}
function renderBatches(){
  const status=$('batch-state').value;
  $('batch-table').innerHTML=batchTable(data.batches.filter(b=>!status||b.status===status||(status==='active'&&['processing','planned','pending_publish'].includes(b.status))).slice().reverse());
  const xs=data.failure_counts;
  $('failures').innerHTML=!xs.length?no('No admission failures recorded.'): `<div class="failure-list">${xs.map(([k,n])=>`<div class="failure-item"><span>${esc(words(k))}</span>${progress(n,xs[0][1],words(k))}<strong>${count(n)}</strong></div>`).join('')}</div>`;
}
function options(element,html,previous,fallback){
  if(element.dataset.options!==html){element.innerHTML=html;element.dataset.options=html;}
  const values=new Set(Array.from(element.options,o=>o.value));
  if(values.has(previous))element.value=previous; else if(values.has(fallback))element.value=fallback;
}
function renderModels(){
  $('model-stages').innerHTML=`<section class="panel"><div class="eyebrow">EXPERIMENT STATUS</div><h2>From baseline to factor fusion</h2><div class="readiness funnel-caption">${readiness()}</div></section><section class="panel"><div class="eyebrow">MODEL PATH</div><h2>How the signals combine</h2><p class="model-status">Market, evidence, graph, and context factors use independent inputs and versioned clocks. The fusion prototype learns how to combine their activations before temporal attention estimates 1-, 5-, and 20-bar returns.</p><p class="callout">Next calibration: compare market-only, evidence-augmented, and graph-augmented variants on the same real, time-ordered holdout. Drop each factor in turn.</p></section>`;
  const ex=$('model-exp'), ho=$('model-horizon');
  if(!data.models.length){$('model-detail').innerHTML=no('No experiment results received.');return;}
  options(ex,data.models.map(m=>`<option value="${esc(m.id)}">${esc(m.label)}</option>`).join(''),ex.value,'eodhd');
  const m=data.models.find(z=>z.id===ex.value)||data.models[0];
  options(ho,m.horizons.map(h=>`<option value="${esc(h)}">${esc(h)} ${m.id==='eodhd'?'observed bars':'simulated sessions'}</option>`).join(''),ho.value,'5');
  const h=ho.value, base=m.methods.zero_change?.mae_by_horizon?.[h];
  const methods=Object.entries(m.methods), max=Math.max(.001,...methods.map(([,v])=>Number(v.mae_by_horizon?.[h])||0));
  const note=m.id==='eodhd'?'Retrospective EODHD diagnostic. Price inputs only. This is not a point-in-time backtest of graph or metadata signals.':'Synthetic inputs and targets. This checks the model architecture, not stock-price prediction accuracy.';
  const gates=methods.filter(([,v])=>Array.isArray(v.mean_gate_activation));
  $('model-detail').innerHTML=`<div class="subhead">${pill(m.id==='eodhd'?'Archived EODHD prices':'Synthetic test',m.id==='eodhd'?'green':'blue')}<span class="version">${esc(m.version)}</span></div><p class="muted">${count(m.train_rows)} train · ${count(m.validation_rows)} validation · ${count(m.holdout_rows)} holdout${m.holdout_listings?` across ${count(m.holdout_listings)} listings`:''}${m.holdout_start?` from ${esc(m.holdout_start)}`:''}</p><p class="callout">${esc(note)}</p>
  <div class="table-scroll"><table><thead><tr><th scope="col">Method</th><th scope="col">Error scale</th><th scope="col" class="num">MAE (pp) ↓</th><th scope="col" class="num">vs zero (pp)</th><th scope="col" class="num">Pinball ↓*</th><th scope="col" class="num">Interval coverage*</th></tr></thead><tbody>${methods.map(([k,v])=>{
    const x=v.mae_by_horizon?.[h];const delta=Number.isFinite(x)&&Number.isFinite(base)?x-base:null;
    return `<tr><td><strong>${esc(modelLabels[k]||words(k))}</strong></td><td class="score-bar">${progress(x,max,`${modelLabels[k]||k} mean absolute error`,delta!=null&&delta<0)}</td><td class="num">${dec(x)}</td><td class="num">${k==='zero_change'||delta===null?'—':`${delta>0?'+':''}${dec(delta)}`}</td><td class="num">${dec(v.pinball)}</td><td class="num">${pct(v.interval_coverage)}</td></tr>`;
  }).join('')}</tbody></table></div><p class="muted">* Pinball loss and interval coverage are aggregated across horizons. MAE is in percentage points.</p>`+
  (gates.length?`<div class="callout"><strong>Mean gate activations</strong>${gates.map(([k,v])=>`<div>${esc(modelLabels[k]||words(k))} · ${v.mean_gate_activation.map((z,i)=>`slot ${i+1} ${pct(z)}`).join(' · ')}</div>`).join('')}<small>These weights show model behavior, not causal influence.</small></div>`:'');
}
function renderView(){if(view==='overview')renderOverview();if(view==='sources')renderSources();if(view==='batches')renderBatches();if(view==='models')renderModels();}
async function refresh(){
  if(requestRunning)return;
  requestRunning=true;
  try{
    const response=await fetch('/api/snapshot',{cache:'no-store',signal:AbortSignal.timeout(7000)});
    if(!response.ok)throw new Error(response.status===503?'Waiting for the controller feed.':'The private dashboard did not return a feed.');
    data=await response.json();
    const {synced_at,server_at,feed_age_seconds,...rest}=data;
    const key=JSON.stringify(rest);const stale=feed_age_seconds>30;
    $('run-id').textContent=data.run_id||'Run not available';
    paintConnection(stale?'stale':'live',`Synced ${utc(synced_at).slice(11)}`);
    notice(stale?'The controller feed is delayed. Displaying the last received snapshot.':'');
    if(lastSignature!==key){lastSignature=key;renderView();}
  } catch(e){
    paintConnection(data?'stale':'waiting',data?'Showing last received data':'No feed yet');
    notice(data?'Live refresh failed. Check the SSH tunnel and controller mirror.':e.message);
  } finally{requestRunning=false;}
}
for(const id of ['source-search','source-state','source-profile','source-sort'])$(id).addEventListener(id==='source-search'?'input':'change',()=>{sourcePage=0;sourceOpen=null;if(data)renderSources();});
$('batch-state').addEventListener('change',()=>{batchOpen=null;if(data)renderBatches();});
for(const id of ['model-exp','model-horizon'])$(id).addEventListener('change',()=>{if(data)renderModels();});
$('source-table').addEventListener('click',e=>{const b=e.target.closest('[data-source]');if(!b||!data)return;const id=b.dataset.source;sourceOpen=sourceOpen===id?null:id;renderSources();$('source-table').querySelector(`[data-source="${CSS.escape(id)}"]`)?.focus();});
$('batch-table').addEventListener('click',e=>{const b=e.target.closest('[data-batch]');if(!b||!data)return;const id=b.dataset.batch;batchOpen=batchOpen===id?null:id;renderBatches();$('batch-table').querySelector(`[data-batch="${CSS.escape(id)}"]`)?.focus();});
$('source-pager').addEventListener('click',e=>{const b=e.target.closest('[data-page]');if(!b||!data)return;sourcePage+=Number(b.dataset.page);sourceOpen=null;renderSources();});
window.addEventListener('hashchange',updateNav);
updateNav();refresh();setInterval(refresh,4000);
