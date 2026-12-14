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
const progress = (v,m,label,tone='neutral') => `<progress data-tone="${esc(tone)}" aria-label="${esc(label)}" value="${Math.max(0, Math.min(Number(m)||1,Number(v)||0))}" max="${Math.max(1,Number(m)||1)}"></progress>`;
const no = v => `<div class="empty">${esc(v)}</div>`;
const tabs={overview:['Overview','Forecast operations','Follow source evidence through metadata, publication, and model testing.'],
  sources:['Data sources','Data sources','See daily and historical collection status, metadata profiles, and coverage by source.'],
  metadata:['Metadata','Metadata','Run batches with selected engine profiles and review their results.'],
  workflow:['ML workflow','ML workflow','Choose a configuration to see its model sequence, dependencies, and job receipts.'],
  models:['ML experiments','ML experiments','Choose a configuration and test to inspect its evaluation results.'],
  runs:['Worker jobs','Worker jobs','Monitor workflow runs, parser replays, and recorded repairs.']};
const sourceLabels={committed:'Committed',not_admitted:'Checked, no admission',pending:'Pending review',no_receipt:'No receipt found',held:'On hold'};
const batchLabels={committed:'Committed',no_admission:'No admission',processing:'Processing',planned:'Reading receipts',pending_publish:'Publishing'};
const stages=[['Read receipts','Check committed input'],['Check originals','Verify and parse source bytes'],['Extract metadata','Apply versioned tags and links'],['Publish and verify','Read back RDS and Athena'],['Calibrate ML','Compare on a locked holdout']];
const modelLabels={zero_change:'Zero change',ridge_market_only:'Ridge · market only',tft_style_market_only:'TFT-style · market only',
  ridge_market:'Ridge · market only',ridge_all_signals:'Ridge · all factors',tft_style_market:'TFT-style · market only',tft_style_all_signals:'TFT-style · fused factors'};
let data=null, view='overview', lastSignature='', sourceOpen=null, batchOpen=null, requestRunning=false;
let selectedStage='B', selectedConfiguration=null;
function updateNav() {
  const route=location.hash.slice(1);
  const batchLink=['batches','metadata-batches'].includes(route);
  const sourceRoute=route.match(/^source-([0-9]+)$/)?.[1];
  const collectionLink=['daily','history'].includes(route);
  const metadataLink=batchLink||route==='engines';
  view=metadataLink?'metadata':collectionLink||sourceRoute?'sources':Object.hasOwn(tabs,route)?route:'overview';
  if(route==='batches')history.replaceState(null,'','#metadata-batches');
  if(route==='engines'||collectionLink)history.replaceState(null,'',`#${view}`);
  if(sourceRoute){
    sourceOpen=sourceRoute;
    for(const id of ['source-search','source-state','source-profile'])$(id).value='';
  }
  for (const a of document.querySelectorAll('[data-view]')) {
    if(a.dataset.view===view)a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current');
  }
  for(const route of Object.keys(tabs))$(route).hidden=route!==view;
  $('location').textContent=tabs[view][0].toUpperCase(); $('title').textContent=tabs[view][1]; $('subtitle').textContent=tabs[view][2];
  if(data)renderView();
  if(batchLink)$('metadata-batches').scrollIntoView();
  else if(sourceRoute&&data)sourceRow(sourceRoute)?.scrollIntoView({block:'center'});
  else window.scrollTo(0,0);
}
function paintConnection(value,msg) {
  const live=$('live'); const label={live:'Live feed',stale:'Feed delayed',waiting:'Connecting',disconnected:'Disconnected'};
  if(live.textContent!==label[value]){live.textContent=label[value];live.className=`pill ${value}`;}
  $('last-sync').textContent=msg;
}
function notice(msg='',tone='caution') {$('notice').hidden=!msg;$('notice').textContent=msg;$('notice').dataset.tone=tone;}
function metric(title,icon,num,sub,n=null,m=null,okay=false){
  return `<article class="card"><div class="card-top">${esc(title)}<span class="metric-icon" aria-hidden="true">${esc(icon)}</span></div><strong class="big">${count(num)}</strong>${m?progress(n,m,title,okay?'good':'caution'):''}<small>${esc(sub)}</small></article>`;
}
function readiness(){
  const real=data.models.find(e=>e.id==='eodhd'), mock=data.models.find(e=>e.id==='synthetic');
  return `<div class="ready-line"><div><strong>EODHD raw closes</strong><small>${real?`${count(real.holdout_rows)} holdout outputs · price only`:'No result received'}</small></div>${pill(real?'Benchmarked':'Awaiting result',real?'green':'waiting')}</div>
  <div class="ready-line"><div><strong>Neural factor fusion</strong><small>Separate channels feed a TFT-style temporal model</small></div>${pill(mock?'Synthetic only':'Awaiting result','waiting')}</div>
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
  const statusColor=s.status?.includes('before')?'waiting':s.observation_target_met&&s.source_target_met?'green':'held';
  $('run-state').className=`pill ${running?'active':statusColor}`;
  $('run-state').textContent=running?(s.observation_target_met&&!s.source_target_met?'Source coverage pass':'Run active'):({direct_source_routes_exhausted_before_source_target:'Source routes exhausted',direct_inventory_exhausted_before_targets:'Direct inventory exhausted',volume_and_minimum_source_target_met:'Minimum targets met',volume_and_stretch_source_target_met:'Stretch targets met'}[s.status]||words(s.status));
  const phase=active?.phase;
  $('steps').innerHTML=stages.map(([title,hint],i)=>`<div class="step ${title===phase?'hot':''}"><span class="step-num">0${i+1}</span><strong>${esc(title)}</strong><small>${esc(hint)}</small></div>`).join('');
  $('active-run').hidden=!active;
  if(active){const p=active.progress;$('active-run').innerHTML=`<div><strong>${esc(active.id)} · ${esc(active.phase)}</strong><small>${esc(active.progress_label||(active.candidates!=null?`${count(active.candidates)} frame candidates`:'Waiting for batch counters'))}</small></div>${p?`<div>${progress(p[0],p[1],active.progress_label)}<small>${count(p[0])} / ${count(p[1])}</small></div>`:''}`;}
  const totals={}; for(const src of data.sources)totals[src.state]=(totals[src.state]||0)+1;
  $('coverage').innerHTML=Object.entries(sourceLabels).map(([key, label])=>`<div class="cov-line"><span>${esc(label)}</span><strong>${count(totals[key]||0)}</strong>${progress(totals[key],data.sources.length,label,key==='committed'?'good':'caution')}</div>`).join('')+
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

const sourceTagLabels = {
  purpose: 'Publication purpose', isic_verified: 'Reviewed observation ISIC', isic_associated: 'Candidate ISIC',
  isic_actor_object_candidate: 'Actor or activity ISIC candidates', isic_product_context: 'Product-context ISIC candidates',
  isic_source_group: 'Source-level ISIC grouping', entity_mention: 'Entity mentions', free_text_mentions: 'Free-text mentions',
  registry_uuid: 'Resolved registry identity', native_profile_fields: 'Native field records', measurements: 'Structured measurements',
  dated_numeric_measurements: 'Numeric measurements with their own date', measurements_with_unit: 'Measurements with reported unit or currency',
  relationship_assertions: 'Documented relationships'
};

function countedEntries(values) {
  return Object.entries(values||{}).map(([key,n])=>`${key} (${count(n)})`).join(' · ') || '—';
}

function sourceAuditCards() {
  const section=$('source-audit-summary');
  const archive=data.datapoints, metadata=data.metadata_publication;
  section.hidden=false;
  section.innerHTML=[
    metric('Committed datapoints','▤',archive?.rows,`${count(archive?.partitions)} verified dataset partitions`),
    metric('Published metadata rows','≡',metadata?.totals?.rows,`${count(metadata?.totals?.source_count)} source keys`),
    metric('Catalogue routes','⇄',data.sources.length,`${count(data.source_audit?.summary?.audited_routes)} with audited test observations`),
    metric('Test observations','↗',data.source_audit?.summary?.audited_rows,`Cutoff ${utc(data.source_audit?.cutoff)}`)
  ].join('');
}

function nativeTagTable(audit) {
  const fields=(audit.native_fields||[]).slice().sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0]));
  return `<details class="source-tag-disclosure" data-native-route="${esc(audit.catalogue_id)}"><summary>Native metadata fields · ${count(fields.length)} observed field paths</summary>
  ${fields.length?`<div class="table-scroll source-tag-scroll"><table aria-label="Native metadata field coverage">
    <thead><tr><th scope="col">Field path</th><th scope="col" class="num">With value</th><th scope="col" class="num">With value at cutoff</th><th scope="col" class="num">Evidence refs</th><th scope="col" class="num">Missing</th><th scope="col" class="num">N/A</th><th scope="col" class="num">Failed</th></tr></thead>
    <tbody>${fields.map(([field,...values])=>`<tr><td><button class="expand" data-source-control="tag" data-tag="${esc(field)}">${esc(field)}</button></td>${values.map(n=>`<td class="num">${count(n)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:no('No native metadata fields were observed for this route in the audited sandbox releases.')}</details>`;
}

function sourceOverviewField(source,label){
  return source.overview?.fields.find(([field])=>field===label)?.[1];
}

function storedPartitions(source){
  const partitions=data.datapoints?.sources?.[source.key]||[];
  return source.audit?.shared_source_key?partitions.filter(part=>source.audit.datasets.includes(part.dataset)):partitions;
}

function storedRowCount(source,partitions){
  if(partitions.length)return partitions.reduce((total,part)=>total+part.rows,0);
  const raw=sourceOverviewField(source,'Athena')?.match(/^([\d,]+) committed rows\b/);
  return raw?Number(raw[1].replaceAll(',','')):source.audit?.inventory.athena_committed_rows;
}

function storedObjectLink(bucket,key){
  return `https://s3.console.aws.amazon.com/s3/object/${encodeURIComponent(bucket)}?region=us-east-1&prefix=${encodeURIComponent(key)}`;
}

function storedDatapoints(source,partitions,processing){
  const rows=storedRowCount(source,partitions);
  const archive=data.datapoints;
  return `<section class="stored-datapoints" aria-label="Stored datapoints">
    <h3>Stored datapoints</h3>
    <p class="muted">${esc(partitions.length?`${count(rows)} committed datapoints · verified ${utc(archive.verified_at)}`
      :Number.isFinite(rows)?`${count(rows)} collected rows reported in the source overview`:'Collected row count unavailable')}
      · ${count(processing.verifiedRows)} published metadata rows${source.audit?.shared_source_key?' across the shared source key':''}</p>
    ${partitions.length?`
      <ul class="stored-datasets">${partitions.map(part=>`<li><code>${esc(part.dataset)}</code>
        <span>${count(part.rows)} rows</span>
        <a class="link" href="${esc(storedObjectLink(archive.bucket,part.manifest_key))}" target="_blank" rel="noopener noreferrer">Batch manifest</a></li>`).join('')}</ul>
      <form class="filters archive-browser" data-archive-source="${esc(source.key)}"
        data-archive-revision="${esc(partitions.map(part=>part.sha256).join(','))}">
        <label>Dataset<select name="partition">${partitions.map(part=>`<option value="${esc(part.dataset)}">${esc(part.dataset)}</option>`).join('')}</select></label>
        <label>Batch<input name="batch" type="number" min="1" required value="1"></label>
        <button type="submit" class="control-primary">Browse records</button>
        <div class="archive-results" data-archive-results aria-live="polite"></div>
      </form>`:''}
  </section>`;
}

async function browseDatapoints(form,offset=0){
  const dataset=form.elements.partition.value;
  const source=form.dataset.archiveSource;
  const part=data.datapoints.sources[source].find(item=>item.dataset===dataset);
  const query=new URLSearchParams({source,dataset,digest:part.sha256,batch:form.elements.batch.value,offset});
  const result=form.querySelector('[data-archive-results]');
  form.querySelector('button[type="submit"]').disabled=true;
  result.textContent='Reading stored records…';
  try{
    const response=await fetch('/api/datapoints?'+query,{signal:AbortSignal.timeout(22000)});
    const page=await response.json();
    if(!response.ok)throw new Error(page.error);
    if(form.elements.partition.value!==dataset||form.elements.batch.value!==query.get('batch')||
        form.dataset.archiveSource!==source)return;
    form.elements.batch.max=page.batch_count;
    result.innerHTML=`<div class="archive-page">
      <span>Batch ${esc(query.get('batch'))} of ${count(page.batch_count)}</span>
      <a class="link" href="${esc(storedObjectLink(page.bucket,page.batch_key))}" target="_blank" rel="noopener noreferrer">Open batch in S3</a>
      ${page.next_offset===null?'':`<button type="button" class="dependency" data-record-offset="${page.next_offset}">Next records</button>`}
      ${Number(query.get('batch'))<page.batch_count?'<button type="button" class="dependency" data-next-batch>Next batch</button>':''}
    </div><ol class="archive-records">${page.records.map((record,index)=>`<li><details>
      <summary>${esc(record.id||`Record ${index+1}`)} ${record.date?`<small>${esc(record.date)}</small>`:''}</summary>
      <pre>${esc(record.preview)}</pre>${record.truncated?'<small>Open the batch for the complete record.</small>':''}
      </details>${form.hasAttribute('data-batch-picker')?batchRecordControl(form,record,query):''}</li>`).join('')}</ol>`;
  }catch(error){result.textContent=error.message||'Unable to read stored records.';}
  finally{form.querySelector('button[type="submit"]').disabled=false;}
}

function sourceProcessing(source){
  const publication=data.metadata_publication?.sources?.[source.key];
  const versions=Object.entries(publication?.versions||{}).sort((a,b)=>
    b[1].latest_verified_at.localeCompare(a[1].latest_verified_at)||b[0].localeCompare(a[0]));
  const profiles=Object.entries(source.audit?.profiles_executed||{}).sort((a,b)=>b[1]-a[1]);
  const shared=source.audit?.shared_source_key;
  const overviewCount=sourceOverviewField(source,'Labelled')?.match(/^([\d,]+) (?:labelled )?rows\b/);
  const verifiedRows=publication?.rows||Number(overviewCount?.[1].replaceAll(',',''))||source.audit?.inventory.verified_metadata_rows||0;
  if(profiles.length&&(shared||!verifiedRows)){
    return {label:`Audited · ${profiles[0][0]}`,tone:'green',verifiedRows,versions,profiles};
  }
  if(verifiedRows){
    const versionLabel=versions.length?`${versions[0][0]}${versions.length>1?` +${versions.length-1}`:''}`:'Version unavailable';
    return {label:`${shared?'Source-wide':'Processed'} · ${versionLabel}`,tone:'green',verifiedRows,versions,profiles};
  }
  return {label:'No verified output',tone:'held',verifiedRows,versions,profiles};
}

function engineKey(profile){return String(profile||'').match(/ME-\d{2}/)?.[0];}
function sourceRow(id){return $('source-table').querySelector(`[data-source="${CSS.escape(id)}"]`);}
function sourceEngine(source){return engineKey(source.audit?.configured_profile||source.profile);}
function engineTagPlan(registry,profile){
  const codes=[...registry.common_groups,...new Set((profile.groups+' '+profile.additional_routing.groups).match(/\b[DLVEBXACFSRQP]\b/g)||[])];
  return codes.map(code=>registry.groups[code]);
}
function proposedTagLabels(source){
  const registry=data.metadata_engines;
  const profile=registry?.profiles?.[sourceEngine(source)];
  if(!profile)return null;
  const groups=engineTagPlan(registry,profile);
  return registry.source_focus[source.id]||['RDS entities','ISIC','Purpose & audience',...groups.slice(4,8).map(group=>group.label)];
}
function proposedSourceTags(source,full=false){
  const registry=data.metadata_engines, key=sourceEngine(source);
  const profile=registry?.profiles?.[key];
  if(!profile)return full?'':'<small class="key">Engine routing needed</small>';
  const focus=registry.source_focus[source.id];
  const groups=engineTagPlan(registry,profile);
  if(!full)return `<small class="key proposed-source-tags">${esc(proposedTagLabels(source).join(' · '))}</small>`;
  const pilot=data.metadata_engine_pilot?.records?.find(item=>item.catalogue_id===source.id);
  return `<section class="engine-source-plan" aria-label="Proposed metatags"><h3>Proposed metatags</h3>
    <p class="muted">${esc(profile.proposed_version)} · ${esc(profile.groups)} · Forecasting context ${esc(profile.additional_routing.groups)}</p>
    ${focus?`<ul>${focus.map(tag=>`<li>${esc(tag)}</li>`).join('')}</ul>`:''}
    ${engineFields(groups,profile.native_fields)}
    ${pilot?pilotSourceDetail(pilot):''}
  </section>`;
}
function pilotSourceDetail(pilot){
  const entities=pilot.entities||[], event=pilot.event;
  const tags=Object.entries(pilot.facts||{}).map(([key,value])=>[words(key),value]);
  if(pilot.isic)tags.push(['ISIC Rev. 5',`${pilot.isic.primary||'Requires review'} · ${words(pilot.isic.basis)}`]);
  if(pilot.publication_context)tags.push(['Publication purpose',words(pilot.publication_context.purpose)]);
  else if(pilot.reason)tags.push(['Hold reason',pilot.reason]);
  if(event)tags.push(['Event',`${words(event.type)} · ${words(event.status)}`]);
  if(pilot.tone)tags.push(['Tone',`${words(pilot.tone.label)} · ${pilot.tone.speaker_role} toward ${pilot.tone.target}`]);
  for(const audience of pilot.audience_edges||[])tags.push(['Audience',`${words(audience.audience_code)} · ${words(audience.basis)}`]);
  tags.push(['Evidence location',pilot.locator],['Reviewed checks',`${pilot.passed} / ${pilot.checked}`]);
  return `<div class="engine-pilot-details"><h3>Pilot assignment · ${esc(pilot.engine)}</h3>
    <p>${esc(pilot.summary)}</p>
    ${details(tags)}
    ${entities.length?`<h3>Entity mentions checked against RDS</h3>
      <ul>${entities.map(entity=>`<li>${esc(entity.text_original)} · ${esc(words(entity.type))} · ${esc(words(entity.resolution.status))}</li>`).join('')}</ul>`:''}
    ${String(pilot.archive_uri).startsWith('https://s3.console.aws.amazon.com/s3/object/')?`<a href="${esc(pilot.archive_uri)}" target="_blank" rel="noreferrer">Archived evidence</a>`:''}
  </div>`;
}
function expandTagPaths(fields){
  const prefixes=[], paths=[];
  for(const token of fields.split(/([{},])/)){
    const field=token.trim();
    if(!field||field===','||field==='{')continue;
    if(field==='}')prefixes.pop();
    else if(field.endsWith('.'))prefixes.push(field);
    else paths.push(prefixes.join('')+field);
  }
  return paths;
}
function engineFields(groups,native){
  const tagGroups=[...groups,{label:'Native fields',fields:native.join(', ')}];
  return `<div class="engine-tag-groups">${tagGroups.map(group=>`<div class="engine-tag-group">
    <h4>${esc(group.label)}</h4>
    <ul role="list">${expandTagPaths(group.fields).map(field=>`<li><code>${esc(field).replaceAll('.','.<wbr>')}</code></li>`).join('')}</ul>
  </div>`).join('')}</div>`;
}
function renderEngines(){
  const container=$('metadata-engine-list'), registry=data.metadata_engines;
  if(!registry){container.innerHTML=no('Metadata engine proposals are unavailable.');return;}
  const pilot=data.metadata_engine_pilot;
  const opened=new Set([...container.querySelectorAll('details[open]')].map(item=>item.dataset.engineDetail));
  container.innerHTML=`<section class="panel"><h2>Shared assignment rules</h2>
    <dl class="engine-fields">${Object.entries(registry.rules).map(([label,rule])=>`<div><dt>${esc(label)}</dt><dd>${esc(rule)}</dd></div>`).join('')}</dl>
  </section>
  <section class="panel"><h2>Engine catalogue</h2>
    <div class="engine-catalogue">${Object.entries(registry.profiles).map(([key,profile])=>{
      const sources=data.sources.filter(source=>sourceEngine(source)===key||source.audit?.secondary_profiles?.some(version=>engineKey(version)===key));
      const measurements=(pilot?.records||[]).filter(item=>engineKey(item.engine)===key&&item.checked);
      const admitted=measurements.filter(item=>item.state==='admitted');
      const recorded=admitted.length?admitted:measurements;
      const total=recorded.reduce((sum,item)=>sum+item.checked,0), passed=recorded.reduce((sum,item)=>sum+item.passed,0);
      const measured=admitted.length?`${count(passed)}/${count(total)} pilot checks · ${count(admitted.length)} originals`
        :total?`${count(passed)}/${count(total)} hold checks · No admitted original`:'Accuracy unmeasured';
      return `<details data-engine-detail="${esc(key)}" ${opened.has(key)?'open':''}>
        <summary><span><strong>${esc(key)} · ${esc(profile.name)}</strong><small>${esc(profile.contract_version)} · ${esc(profile.proposed_version)}</small></span>
          <span>${measured}<small>${count(sources.length)} associated routes</small></span></summary>
        <div class="engine-detail"><p>${esc(profile.observation)}</p>
          <p class="muted">Groups ${esc(profile.groups)} · Forecasting context ${esc(profile.additional_routing.groups)}. ${esc(profile.additional_routing.condition)}</p>
          ${engineFields(engineTagPlan(registry,profile),profile.native_fields)}
          <h3>Associated data sources</h3>
          ${sources.length?`<ul class="engine-sources">${sources.map(source=>`<li><a href="#source-${esc(source.id)}">${esc(source.name||source.key)}</a></li>`).join('')}</ul>`:'<p class="muted">No current catalogue routes</p>'}
        </div></details>`;
    }).join('')}</div>
  </section>`;
}

function sourceMetadataLabels(source,processing){
  const audit=source.audit;
  const profileId=audit?.configured_profile||source.profile;
  const profileNumber=audit?.supported_profile||Number(profileId?.match(/^ME-(\d{2})@/)?.[1]);
  const profile=data.source_audit?.profiles?.[profileNumber];
  const sourceIsic=sourceOverviewField(source,'ISIC fallback')||audit?.source_isic;
  const assigned=[...(audit?.semantic_fields||[]),...(audit?.native_fields||[])]
    .filter(([,withValue])=>withValue>0).sort(([a],[b])=>a.localeCompare(b));
  const configured=profile?.native_fields||[];
  const settings=[['Assigned profile',profileId],['Secondary profiles',audit?.secondary_profiles?.join(', ')],
    ['Source ISIC fallback',sourceIsic],
    ['Verified published rows',processing.verifiedRows&&count(processing.verifiedRows)],
    ['Published metadata contract versions',processing.versions.map(([version,row])=>`${version} (${count(row.rows)} rows)`).join(' · ')],
    ['Profiles run in audit',processing.profiles.map(([version,rows])=>`${version} (${count(rows)} rows)`).join(' · ')]].filter(([,value])=>value);
  return `<section class="source-metadata-labels" aria-label="Metadata labels">
    <h3>Metadata labels</h3>
    ${settings.length?details(settings):''}
    ${source.audit?.shared_source_key&&processing.verifiedRows?`<p class="muted">Publication counts and contract versions cover the shared source key.</p>`:''}
    ${assigned.length?`
      <p class="muted">${count(assigned.length)} labels with values across ${count(audit.audited)} audited observations</p>
      <table aria-label="Assigned metadata labels">
        <thead><tr><th scope="col">Label</th><th scope="col" class="num">Rows with value</th><th scope="col" class="num">Evidence refs</th></tr></thead>
        <tbody>${assigned.map(([tag,withValue,,evidence])=>`<tr><td>${sourceTagLabels[tag]?`<span>${esc(sourceTagLabels[tag])}</span> `:''}<code>${esc(tag)}</code></td>
          <td class="num">${count(withValue)}</td><td class="num">${count(evidence)}</td></tr>`).join('')}</tbody>
      </table>`:`<p class="muted">${audit?.audited?'The audited records have no confirmed label values.':'Assigned label values are unavailable in the dashboard audit for this source.'}</p>`}
    ${configured.length?`<details class="source-tag-disclosure" data-profile-fields="${esc(source.id)}" ${assigned.length?'':'open'}>
      <summary>Fields in the profile contract</summary><ul class="source-contract-fields">
      ${configured.map(field=>`<li><code>${esc(field)}</code></li>`).join('')}</ul>
    </details>`:''}
  </section>`;
}

function sourceOverview(source){
  const overview=source.overview;
  return `<section class="source-overview" aria-label="Source overview">
    <h3>Source overview</h3>
    ${overview?`<p class="muted">${esc(overview.heading)}</p>
      <dl>${overview.fields.map(([label,value])=>{
        const content=value.split(/(https:\/\/[^\s<>"']+)/g).map((part,i)=>i%2
          ?`<a href="${esc(part)}" target="_blank" rel="noopener noreferrer">${esc(part)}</a>`:esc(part)).join('');
        return `<div>${label?`<dt>${esc(label)}</dt>`:''}<dd>${content}</dd></div>`;
      }).join('')}</dl>`
      :`<p class="muted">No matching entry in <code>data-source-overview.txt</code>.</p>`}
  </section>`;
}

function sourceAuditDetails(source) {
  const a=source.audit;
  if(!a)return '';
  const inventory=a.inventory;
  const byDataset=Object.entries(a.raw_cache_by_dataset);
  const ranges=Object.entries(a.date_ranges).map(([kind,[first,last,n]])=>[words(kind),`${first} to ${last} (${count(n)} rows)`]);
  const cache=byDataset.map(([key,v])=>[key,`${count(v.rows)} raw rows in ${count(v.batches)} checked files, ${v.first} to ${v.last} UTC`]);
  const issue=Object.entries(a.issues).map(([key,n])=>`${words(key)} (${count(n)})`).join(' · ');
  const review=a.sample_checks;
  const flags=review.original_checksum_mismatch||review.pointer_unresolved||review.literal_mismatch;
  const sample=review.sampled_observations?`${count(review.sampled_observations)} sampled · ${count(review.original_checksum_verified||0)} original checksums matched · ${count(review.literal_checks||0)} native text checks`:null;
  const prices=a.price_panel_sample;
  return `<div class="source-audit-detail">
    <div class="source-control-links"><button type="button" class="dependency" data-source-control="engine">Engine controls</button><button type="button" class="dependency" data-source-control="tag">Tag controls</button><button type="button" class="dependency" data-source-control="problem">Problems and repairs</button></div>
    <div class="source-audit-grid"><div><h3>Available data</h3><p>${esc(a.raw_description||'No original format description is recorded for this route.')}</p>
    ${details([['Registered datasets',a.datasets.join(', ')||'—'],['First raw publication',a.first_raw_publication],['Latest raw publication',a.latest_raw_publication],
      ['Committed rows reported in source overview',count(inventory.athena_committed_rows)],['Verified metadata rows reported in source overview',count(inventory.verified_metadata_rows)],
      ['Saved Athena grouped rows',count(inventory.athena_grouped_rows)],['Archived file inventory',count(inventory.registered_archive_objects)]])}
    ${a.shared_source_key?'<p class="muted">Several routes share this source key. Source-wide inventory counts overlap.</p>':''}
    ${cache.length?`<details class="source-tag-disclosure"><summary>Verified raw cache by dataset</summary>${details(cache)}</details>`:''}
    </div><div><h3>Processing route</h3><p>${esc(a.routing_rule||'No routing rule is recorded for this source.')}</p>
      ${details([['Daily collection',a.daily_route],['Historical collection',a.historical_route],['Ingest adapter',[a.adapter.adapter,a.adapter.adapter_version].filter(Boolean).join(' ')||'—'],
        ['Configured profile',a.configured_profile],['Observed profile versions',countedEntries(a.profiles_executed)],['Observed parsers',countedEntries(a.parsers_executed)],
        ['Source ISIC grouping',a.source_isic],['Availability clock bases',countedEntries(a.clock_bases)],['Rows with free-text pass',count(a.other_counts.free_text_pass||0)]])}
    </div></div>
    <section class="source-audit-validation"><h3>Validation and dates</h3>
      <p class="muted">${count(a.audited)} audited observations · ${count(a.point_in_time)} passed the availability cutoff</p>
      ${ranges.length?details(ranges):no('Date coverage from this run is unavailable for this route.')}
      ${sample?`<p class="muted">${esc(sample)}</p>`:''}
    ${prices?.sampled_price_rows?`<p class="muted">Price-target audit · ${count(prices.eligible_price_rows)} of ${count(prices.sampled_price_rows)} sampled bars passed listing-day qualification.</p>`:''}
      ${flags?`<p class="muted">Review ${count(review.original_checksum_mismatch||0)} checksum mismatches, ${count(review.pointer_unresolved||0)} unresolved pointers and ${count(review.literal_mismatch||0)} literal mismatches.</p>`:''}
      ${issue?`<p class="callout">${esc(issue)}</p>`:''}
    </section>
    ${nativeTagTable(a)}${sourceControls(source)}
  </div>`;
}

const catalogueCollator=new Intl.Collator('en',{numeric:true,sensitivity:'base'});
const catalogueColumns={
  source:{label:'Source',value:({source})=>source.name||source.key},
  daily:{label:'Daily collection',value:({collection})=>collectionLabel(collection[0].state)},
  historical:{label:'Historical collection',value:({collection})=>collectionLabel(collection[1].state)},
  profile:{label:'Profile',value:({source})=>source.profile||null},
  metadata:{label:'Metadata processing',value:({processing})=>processing.label},
  coverage:{label:'Coverage',value:({coverage})=>coverage},
  inventory:{label:'Collected rows',numeric:true,value:({source,partitions})=>storedRowCount(source,partitions)},
  published:{label:'Metadata rows',numeric:true,value:({processing})=>processing.verifiedRows},
  committed:{label:'Test rows',numeric:true,value:({source})=>source.committed},
  tags:{label:'Proposed metatags',value:({source})=>proposedTagLabels(source)?.join(' · ')||'Engine routing needed'}
};
let catalogueSort={key:'source',direction:'ascending'};

function compareCatalogueRows(a,b){
  const column=catalogueColumns[catalogueSort.key];
  const left=column.value(a),right=column.value(b);
  if(left==null&&right!=null)return 1;
  if(right==null&&left!=null)return -1;
  const order=left==null?0:column.numeric?left-right:catalogueCollator.compare(left,right);
  return (catalogueSort.direction==='ascending'?order:-order)
    || catalogueCollator.compare(catalogueColumns.source.value(a),catalogueColumns.source.value(b))
    || catalogueCollator.compare(a.source.id,b.source.id);
}

function catalogueHeader(){
  return Object.entries(catalogueColumns).map(([key,column])=>{
    const direction=key===catalogueSort.key?catalogueSort.direction:null;
    const indicator=direction==='ascending'?'↑':direction==='descending'?'↓':'↕';
    return `<th scope="col"${column.numeric?' class="num"':''}${direction?` aria-sort="${direction}"`:''}>
      <button type="button" class="catalogue-sort" data-catalogue-sort="${key}">${column.label}
        <span aria-hidden="true">${indicator}</span>
      </button></th>`;
  }).join('');
}

function renderSources(){
  sourceAuditCards();
  reloadProfiles();
  const modes=[collectionIndex('daily',data.daily),collectionIndex('historical',data.historical)];
  const archiveOnly=new Map(modes.flatMap(mode=>[...mode.sources]));
  const knownKeys=new Set(data.sources.map(source=>source.key));
  for(const key of Object.keys(data.datapoints?.sources||{})){
    if(!knownKeys.has(key)&&!archiveOnly.has(key))archiveOnly.set(key,{key,name:words(key)});
  }
  for(const {key} of data.sources)archiveOnly.delete(key);
  const catalogue=[...data.sources,...Array.from(archiveOnly.values(),s=>({
    id:`collection:${s.key}`,key:s.key,name:s.name,aliases:s.aliases,collectionOnly:true
  }))];
  const query=$('source-search').value.trim().toLowerCase(), stage=$('source-state').value, profile=$('source-profile').value;
  const result=catalogue.filter(s=>(!stage||s.state===stage)&&(!profile||s.profile===profile)&&(!query||[s.id,s.key,s.name,s.profile,s.blocker,words(s.blocker),s.next_action,words(s.next_action),...(s.aliases||[])].some(v=>String(v||'').toLowerCase().includes(query))))
    .map(source=>{
      const collection=modes.map(mode=>{
        const jobs=mode.sources.get(source.key)?.jobs||[];
        return {mode,jobs,state:collectionState(mode.snapshot,jobs)};
      });
      const coverage=source.collectionOnly?'Collection only':sourceLabels[source.state]||words(source.state);
      return {source,collection,coverage,processing:sourceProcessing(source),partitions:storedPartitions(source)};
    });
  result.sort(compareCatalogueRows);
  $('catalogue-total').textContent=`${count(data.sources.length)} catalogue routes`;
  $('source-summary').textContent=`${count(result.length)} matching entries`;
  const table=$('source-table');
  const archiveForm=table.querySelector('[data-archive-source]');
  const scrollLeft=table.querySelector('.table-scroll')?.scrollLeft||0;
  const sortFocus=table.contains(document.activeElement)?document.activeElement.dataset.catalogueSort:null;
  const nativeOpen=table.querySelector('[data-native-route][open]')?.dataset.nativeRoute;
  const profileOpen=table.querySelector('[data-profile-fields][open]')?.dataset.profileFields;
  const openCollections=new Set([...table.querySelectorAll('.source-collection[open]')].map(el=>el.dataset.collection));
  table.innerHTML=!result.length?no('No source matches these filters. Try a broader search.'):`<div class="table-scroll"><table><thead><tr>${catalogueHeader()}</tr></thead><tbody>${result.map(({source:s,collection,coverage,processing,partitions})=>{
    const open=sourceOpen===s.id;
    const statuses=collection.map(({mode,state})=>`<td class="source-status" data-status-mode="${mode.id}">${collectionBadge(state)}</td>`).join('');
    const sourceKey=s.collectionOnly?s.key:`${s.id} · ${s.key}`;
    const coverageTone=s.state==='held'?'waiting':s.state;
    return `<tr class="clickrow"><td><button class="expand" data-source="${esc(s.id)}" aria-expanded="${open}">${esc(s.name||s.key)} ${open?'−':'+'}</button><small class="key">${esc(sourceKey)}</small></td>${statuses}<td>${esc(s.profile||'—')}</td><td class="source-status" data-metadata-processing>${pill(processing.label,processing.tone)}</td><td>${pill(coverage,coverageTone)}</td><td class="num">${count(storedRowCount(s,partitions))}</td><td class="num">${count(processing.verifiedRows)}</td><td class="num">${count(s.committed)}</td><td>${proposedSourceTags(s)}</td></tr>
    ${open?`<tr class="row-detail"><td colspan="${Object.keys(catalogueColumns).length}">
      ${storedDatapoints(s,partitions,processing)}
      ${proposedSourceTags(s,true)}
      <div class="source-record-grid">${sourceMetadataLabels(s,processing)}${sourceOverview(s)}</div>
      <div class="source-collection-grid">${collection.map(item=>sourceCollectionDetails(item,s,openCollections)).join('')}</div>
      ${s.collectionOnly?'':sourceAuditDetails(s)+details([['Source configuration',words(s.configured_state)],['Receipts in bounded inventory',count(s.available_receipts)],['Receipts sampled',count(s.receipts_sampled)],['Frame candidates',count(s.candidates)],['Sampled records not admitted',count(s.not_admitted)],['Alternate archive routes checked',count(s.alternate_paths)],['Observed blocker',s.blocker?words(s.blocker):'—'],['Next action',s.next_action?words(s.next_action):'—'],['Verified batch IDs',s.batches.join(', ')||'—']])}
      </td></tr>`:''}`;
  }).join('')}</tbody></table></div>`;
  const scroll=table.querySelector('.table-scroll');
  const nextArchiveForm=table.querySelector('[data-archive-source]');
  if(archiveForm&&nextArchiveForm?.dataset.archiveSource===archiveForm.dataset.archiveSource&&
      nextArchiveForm.dataset.archiveRevision===archiveForm.dataset.archiveRevision)nextArchiveForm.replaceWith(archiveForm);
  if(scroll)scroll.scrollLeft=scrollLeft;
  if(sortFocus)table.querySelector(`[data-catalogue-sort="${sortFocus}"]`)?.focus({preventScroll:true});
  if(nativeOpen===sourceOpen){
    const disclosure=$('source-table').querySelector('[data-native-route]');
    if(disclosure)disclosure.open=true;
  }
  if(profileOpen===sourceOpen){
    const disclosure=table.querySelector('[data-profile-fields]');
    if(disclosure)disclosure.open=true;
  }
  refreshJobLists();
}
function renderBatches(){
  const status=$('batch-state').value;
  $('batch-table').innerHTML=batchTable(data.batches.filter(b=>!status||b.status===status||(status==='active'&&['processing','planned','pending_publish'].includes(b.status))).slice().reverse());
  const xs=data.failure_counts;
  $('failures').innerHTML=!xs.length?no('No admission failures recorded.'): `<div class="failure-list">${xs.map(([k,n])=>`<div class="failure-item"><span>${esc(words(k))}</span>${progress(n,xs[0][1],words(k),'problem')}<strong>${count(n)}</strong></div>`).join('')}</div>`;
}

const collectionStates={
  running:['Running','active'],route_drained:['Route drained','green'],windows_recorded:['Recorded windows resolved','green'],
  checkpoint:['Checkpoint saved','green'],last_run_succeeded:['Last run succeeded','green'],scheduled:['Scheduled','held'],
  cooldown:['Provider cooldown','waiting'],queued:['Queued','waiting'],held:['On hold','waiting'],
  reviewed_gaps:['Reviewed unavailable windows','waiting'],
  review:['Coverage review needed','waiting'],worker_offline:['Instance stopped','waiting'],unreported:['Status unavailable','waiting'],
  blocked:['Blocked','rose'],failed:['Failed','rose'],
  captured:['Capture saved','green'],empty_window:['Window complete · zero rows','held'],partial:['Partial capture','waiting'],
  discovery:['Discovery pages only','held'],capture_errors:['Open capture errors','rose'],
  publication_verified:['Athena route verified','green'],
  no_record:['No record','held'],awaiting_check:['Awaiting check','waiting'],
  overdue:['Check overdue','waiting'],check_failed:['Status check failed','waiting']
};
const collectionPriority=[
  'blocked','failed','capture_errors','cooldown','partial','reviewed_gaps','review','held','worker_offline',
  'queued','running','unreported','captured','empty_window','route_drained','windows_recorded','checkpoint',
  'last_run_succeeded','discovery','scheduled','publication_verified'
];
function collectionBadge(state){
  const [label,tone]=collectionStates[state]||collectionStates.unreported;
  return pill(label,tone);
}
function collectionLabel(state){return (collectionStates[state]||collectionStates.unreported)[0];}
function collectionIndex(id,snapshot){
  return {id,snapshot,sources:new Map((snapshot?.sources||[]).map(source=>[source.key,source])),
    hosts:new Map((snapshot?.instances||[]).map(host=>[host.id,host]))};
}
function collectionOverdue(snapshot,now){
  return Date.parse(now)-Date.parse(snapshot?.checked_at)>26*60*60*1000;
}
function collectionState(snapshot,jobs){
  if((snapshot?.issues?.length||0)>0&&snapshot.attempted_at!==snapshot.checked_at)return 'check_failed';
  if(!snapshot?.checked_at)return 'awaiting_check';
  if(collectionOverdue(snapshot,data.server_at))return 'overdue';
  if(!jobs.length)return 'no_record';
  const states=new Set(jobs.map(job=>job.state));
  return collectionPriority.find(state=>states.has(state))||'unreported';
}
function collectionJob(job,hosts,checkedAt){
  const liveRetry=job.retry_at&&Date.parse(job.retry_at)>Date.parse(checkedAt);
  const host=hosts.get(job.host);
  const fields=[['Instance',host?`${host.name} · ${host.id} · ${words(host.state)}`:job.host],
    ['Last update',job.observed_at&&utc(job.observed_at)],
    ['Retry after',liveRetry&&utc(job.retry_at)],['Next cursor',job.cursor==null?null:String(job.cursor)],
    ['Last window (end exclusive)',job.window?.[0]&&job.window.filter(Boolean).join(' to ')]];
  const groups=Object.entries(job.groups||{}).filter(([,values])=>Object.keys(values).length);
  for(const [label,values] of groups)fields.push([label,Object.entries(values).map(([key,value])=>`${words(key)} ${count(value)}`).join(' · ')]);
  return `<li class="source-collection-job">
    <div class="source-collection-job-heading"><strong>${esc(job.label)}</strong>${collectionBadge(job.state)}</div>
    ${details(fields.filter(([,value])=>value))}
  </li>`;
}
function sourceCollectionDetails({mode,jobs,state},source,openCollections){
  const {id,snapshot,hosts}=mode;
  const detailKey=`${id}:${source.id}`;
  const notes=[snapshot?.checked_at&&`Last checked ${utc(snapshot.checked_at)}`,
    snapshot?.publication_audit_at&&`Athena audit ${utc(snapshot.publication_audit_at)}`].filter(Boolean);
  return `<details class="source-collection" data-collection="${esc(detailKey)}" ${openCollections.has(detailKey)?'open':''}>
    <summary>${words(id)} collection ${collectionBadge(state)}</summary>
    ${notes.length?`<p class="muted">${esc(notes.join(' · '))}</p>`:''}
    ${(snapshot?.issues||[]).map(issue=>`<p class="muted">${esc(issue)}</p>`).join('')}
    ${jobs.length?`<ul class="source-collection-jobs">${jobs.map(job=>collectionJob(job,hosts,snapshot.checked_at)).join('')}</ul>`
      :`<p class="muted">No collection entries are available for this source.</p>`}
    </details>`;
}
function options(element,html,previous,fallback){
  if(element.dataset.options!==html){element.innerHTML=html;element.dataset.options=html;}
  const values=new Set(Array.from(element.options,o=>o.value));
  if(values.has(previous))element.value=previous; else if(values.has(fallback))element.value=fallback;
}
function chooseConfiguration(selectId){
  const configurations=(data.workflow_configurations||[]).filter(config=>selectId==='model-config'||!config.archived);
  const active=configurations.find(config=>config.key===selectedConfiguration)||
    configurations.find(config=>config.key===data.default_configuration)||configurations[0];
  const selector=$(selectId);
  options(selector,configurations.map(config=>`<option value="${esc(config.key)}">Configuration ${esc(config.id)} · ${esc(config.name)} · r${esc(config.revision)}${config.archived?' · Deleted':''}</option>`).join(''),active?.key,active?.key);
  selector.disabled=!active;
  if(active)selectedConfiguration=active.key;
  return active;
}

const experimentStates={...controlLabels,complete:'Complete',awaiting_evaluation:'Awaiting evaluation'};
const scopeNames={retrospective:'Retrospective',synthetic:'Synthetic inputs and targets',point_in_time:'Point-in-time holdout'};

function renderModels(){
  const config=chooseConfiguration('model-config');
  renderExperimentControls(config);
  if(!config){$('model-detail').innerHTML=no('Waiting for configurations.');return;}
  $('model-workflow-name').textContent=config.name;
  const tests=[...additionalTests(config),...config.tests];
  const names=[...new Set(tests.map(test=>test.test))].sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}));
  const selectTest=$('model-test'), selectRun=$('model-run'), ho=$('model-horizon');
  const pending=openExperiment?.configuration===config.key&&tests.find(t=>t.execution===openExperiment.execution);
  options(selectTest,names.map(name=>`<option value="${esc(name)}">Test ${esc(name)}</option>`).join(''),pending?.test||selectTest.value,names[0]);
  const runs=tests.filter(t=>t.test===selectTest.value);
  const initial=runs.find(t=>t.execution===config.execution)||runs[0];
  options(selectRun,runs.map(t=>`<option value="${esc(t.execution)}">${esc(t.execution)}</option>`).join(''),pending?.execution||selectRun.value,initial?.execution);
  if(pending)openExperiment=null;
  $('model-run-field').hidden=runs.length<2;
  selectTest.disabled=!names.length;
  const result=runs.find(t=>t.execution===selectRun.value);
  const m=result?.metrics;
  $('model-horizon-field').hidden=!m;
  if(!result){$('model-detail').innerHTML=no('This configuration has no recorded tests.');return;}
  const header=`<div class="experiment-result-head"><div><h3>Test ${esc(result.test)} · ${esc(result.title.replace(/^Test [A-Za-z0-9_-]+$/, 'Workflow execution'))}</h3>
    <p class="version">${esc(result.execution)}${result.cutoff?` · cutoff ${esc(utc(result.cutoff))}`:''}</p></div>
    ${pill(experimentStates[result.state]||words(result.state),controlColors[result.state]||'waiting')}</div>`;
  if(result.experiment){
    experimentTable($('model-detail'),header+experimentRunDetail(config,result));
    return;
  }
  delete $('model-detail').dataset.rendered;
  if(!m){
    const blocked=Object.entries(result.jobs).filter(([,job])=>job.state==='blocked'||job.state==='failed');
    const explanation=blocked.length?blocked.filter(([,job])=>!job.reason?.startsWith('Waiting for stage')).slice(0,3):[];
    $('model-detail').innerHTML=header+no(explanation.length?explanation.map(([id,job])=>`${config.workflow.stages[id].short} — ${job.reason||words(job.state)}`).join(' · '):'Evaluation metrics will appear after this test publishes its result.');
    return;
  }
  const unit=m.id==='eodhd'?'observed bars':m.scope==='synthetic'?'simulated sessions':'sessions';
  options(ho,m.horizons.map(h=>`<option value="${esc(h)}">${esc(h)} ${unit}</option>`).join(''),ho.value,m.horizons.includes(5)?'5':String(m.horizons[0]));
  const h=ho.value, base=m.methods.zero_change?.mae_by_horizon?.[h];
  const methods=Object.entries(m.methods), max=Math.max(.001,...methods.map(([,v])=>Number(v.mae_by_horizon?.[h])||0));
  const gates=methods.filter(([,v])=>Array.isArray(v.mean_gate_activation));
  const scope=scopeNames[m.scope]||words(m.scope);
  $('model-detail').innerHTML=header+`<div class="subhead">${pill(scope,m.scope==='synthetic'?'waiting':'held')}<span class="version">${esc(m.version)}</span></div><p class="muted">${count(m.train_rows)} train · ${count(m.validation_rows)} validation · ${count(m.holdout_rows)} holdout${m.holdout_listings?` across ${count(m.holdout_listings)} listings`:''}${m.holdout_start?` from ${esc(m.holdout_start)}`:''}</p>
  <div class="table-scroll"><table><thead><tr><th scope="col">Method</th><th scope="col">Error scale</th><th scope="col" class="num">MAE (pp) ↓</th><th scope="col" class="num">vs zero (pp)</th><th scope="col" class="num">Pinball ↓*</th><th scope="col" class="num">Interval coverage*</th></tr></thead><tbody>${methods.map(([k,v])=>{
    const x=v.mae_by_horizon?.[h];const delta=Number.isFinite(x)&&Number.isFinite(base)?x-base:null;
    return `<tr><td><strong>${esc(modelLabels[k]||words(k))}</strong></td><td class="score-bar">${progress(x,max,`${modelLabels[k]||k} mean absolute error`,delta<0?'good':delta>0?'problem':'neutral')}</td><td class="num">${dec(x)}</td><td class="num">${k==='zero_change'||delta===null?'—':`${delta>0?'+':''}${dec(delta)}`}</td><td class="num">${dec(v.pinball)}</td><td class="num">${pct(v.interval_coverage)}</td></tr>`;
  }).join('')}</tbody></table></div><p class="muted">* Pinball loss and interval coverage are aggregated across horizons. MAE is in percentage points.</p>`+
  (gates.length?`<div class="callout"><strong>Mean gate activations</strong>${gates.map(([k,v])=>`<div>${esc(modelLabels[k]||words(k))} · ${v.mean_gate_activation.map((z,i)=>`slot ${i+1} ${pct(z)}`).join(' · ')}</div>`).join('')}<small>These weights show model behavior, not causal influence.</small></div>`:'');
}
const jobLabels={succeeded:'Succeeded',running:'Running',blocked:'Blocked',failed:'Failed',planned:'Planned',conditional:'Conditional',unrecorded:'No job receipt'};
const jobColors={succeeded:'green',running:'active',blocked:'rose',failed:'rose',planned:'held',conditional:'held',unrecorded:'held'};

const diagramResize=new ResizeObserver(([entry])=>{
  const {width,height}=entry.contentRect;
  if(!width||!height)return;
  const size=[width,height,width,height];
  for(const area of entry.target.nextElementSibling.areas){
    area.coords=area.dataset.bounds.split(',').map((v,i)=>Math.round(Number(v)*size[i])).join(',');
  }
});

function renderDiagram(config){
  const diagram=config.diagram;
  const root=$('workflow-diagram');
  const download=$('workflow-diagram-download');
  download.hidden=!diagram;
  if(!diagram){diagramResize.disconnect();root.dataset.image='';root.innerHTML=no('A Mermaid render is pending for this revision.');return;}
  const label=`${config.name} Mermaid diagram with ${Object.keys(config.workflow.stages).length} stages and ${config.workflow.connections.length} connections`;
  if(root.dataset.image===diagram.image){$('workflow-diagram-image').alt=label;return;}
  diagramResize.disconnect();
  root.dataset.image=diagram.image;
  download.href=diagram.image;
  root.innerHTML=`<img id="workflow-diagram-image" src="${esc(diagram.image)}" alt="${esc(label)}" usemap="#workflow-node-map">
    <map id="workflow-node-map" name="workflow-node-map">${(diagram.nodes||[]).map(node=>`<area shape="rect" href="#workflow-detail" data-stage="${esc(node.id)}" data-bounds="${esc(node.bounds.join(','))}" alt="Open ${esc(config.workflow.stages[node.id].name)} controls">`).join('')}</map>
    <details class="diagram-source"><summary>Mermaid source</summary><pre>${esc(diagram.source)}</pre></details>`;
  diagramResize.observe($('workflow-diagram-image'));
}

function stageButton(workflow,id){
  const stage=workflow.stages[id];
  const job=workflow.jobs[id];
  const state=job?.state || (id==='N'||id==='O'?'conditional':workflow.archived?'unrecorded':'planned');
  const selected=id===selectedStage;
  return `<button class="workflow-job" data-stage="${esc(id)}" aria-pressed="${selected}">
    <span class="workflow-job-name">${esc(stage.short)}</span>${pill(jobLabels[state]||words(state),jobColors[state])}
  </button>`;
}

function stageLinks(workflow,edges,incoming){
  if(!edges.length)return '<span class="muted">None</span>';
  return edges.map(([from,to,label])=>{
    const id=incoming?from:to;
    return `<button class="dependency" data-stage="${esc(id)}">${esc(workflow.stages[id].short)}</button>${label?`<small>${esc(label)}</small>`:''}`;
  }).join('');
}

function renderWorkflow(){
  const config=chooseConfiguration('workflow-config');
  $('workflow-detail').hidden=!config;
  $('workflow-add').disabled=!controlHealthy;
  $('workflow-delete').disabled=!controlHealthy;
  $('workflow-restore').disabled=!controlHealthy;
  $('workflow-delete').hidden=!config;
  $('workflow-restore').hidden=!data.workflow_configurations.some(item=>item.archived);
  if(!config){
    diagramResize.disconnect();
    $('workflow-diagram').dataset.image='';
    $('workflow-diagram').innerHTML=no('Add or restore a configuration to view its workflow.');
    $('workflow-diagram-download').hidden=true;
    $('workflow-execution').textContent='';
    $('workflow-jobs').replaceChildren();
    return;
  }
  const archived=config.tests.find(t=>t.metrics && !Object.keys(t.jobs).length);
  const jobs={...config.jobs};
  for(const stage of Object.keys(config.workflow.stages)){
    const recent=latestStageJob(config,stage);
    if(recent)jobs[stage]=recent;
  }
  const workflow={...config.workflow,jobs,archived:!!archived};
  if(!Object.hasOwn(workflow.stages,selectedStage))selectedStage=workflow.groups[0].stages[0];
  renderDiagram(config);
  $('workflow-execution').textContent=config.execution?`${config.execution} · cutoff ${utc(config.cutoff)}`:
    archived?`Test ${archived.test} · archived benchmark`:'Ready for the first execution';
  $('workflow-jobs').innerHTML=workflow.groups.map(group=>`<section class="workflow-group">
    <h3>${esc(group.label)}</h3>${group.stages.map(id=>stageButton(workflow,id)).join('')}
  </section>`).join('');
  const stage=workflow.stages[selectedStage];
  const job=workflow.jobs[selectedStage];
  const state=job?.state || (selectedStage==='N'||selectedStage==='O'?'conditional':workflow.archived?'unrecorded':'planned');
  const inputs=workflow.connections.filter(edge=>edge[1]===selectedStage);
  const outputs=workflow.connections.filter(edge=>edge[0]===selectedStage);
  const metrics=Object.entries(job?.metrics||{});
  const models=config.model_plan[selectedStage]||[];
  $('workflow-detail').innerHTML=`<div class="panel-head"><div><h2>${esc(stage.name)}</h2><p class="muted">${esc(stage.job)}</p></div>${pill(jobLabels[state],jobColors[state])}</div>
    ${job?.reason?`<div class="callout">${esc(job.reason)}</div>`:''}
    ${models.length?`<p class="callout">Model plan · ${esc(models.join(' · '))}</p>`:''}
    <div class="workflow-actions"><span class="muted">Implementation · ${esc(config.adapter_bindings?.[selectedStage]||'Unassigned')}</span>
      <button type="button" class="dependency" id="workflow-edit-node" ${controlHealthy?'':'disabled'}>Edit node</button></div>
    <div class="workflow-details"><div><h3>Output</h3><p>${esc(stage.output)}</p></div><div><h3>Acceptance check</h3><p>${esc(stage.acceptance)}</p></div>
    <div><h3>Receives from</h3><div class="dependencies">${stageLinks(workflow,inputs,true)}</div></div>
    <div><h3>Sends to</h3><div class="dependencies">${stageLinks(workflow,outputs,false)}</div></div></div>
    ${metrics.length?`<div class="workflow-metrics">${details(metrics.map(([key,val])=>[words(key),typeof val==='number'?count(val):String(val)]))}</div>`:''}
    ${job?`<p class="muted">Receipt updated ${esc(utc(job.updated_at))}</p>`:''}${stageControls(config,selectedStage)}`;
  refreshJobLists();
}

function renderMetadata(){
  renderBatchPicker();
  renderBatches();
  renderMetadataBatchResults();
  renderEngines();
}

function renderView(){if(view==='overview')renderOverview();if(view==='sources')renderSources();if(view==='metadata')renderMetadata();if(view==='models')renderModels();if(view==='workflow')renderWorkflow();if(view==='runs')refreshJobLists();}
async function refresh(){
  if(requestRunning)return;
  requestRunning=true;
  try{
    const response=await fetch('/api/snapshot',{cache:'no-store',signal:AbortSignal.timeout(7000)});
    if(!response.ok)throw new Error(response.status===503?'Waiting for the controller feed.':'The private dashboard did not return a feed.');
    data=await response.json();
    const {synced_at,server_at,feed_age_seconds,...rest}=data;
    const key=JSON.stringify([rest,collectionOverdue(rest.daily,server_at),collectionOverdue(rest.historical,server_at)]);
    const stale=feed_age_seconds>30;
    $('run-id').textContent=data.run_id||'Run not available';
    paintConnection(stale?'stale':'live',`Synced ${utc(synced_at).slice(11)}`);
    notice(stale?'The controller feed is delayed. Displaying the last received snapshot.':'');
    if(lastSignature!==key){
      const firstFeed=!lastSignature;
      lastSignature=key;
      renderView();
      if(firstFeed&&view==='sources'&&sourceOpen)sourceRow(sourceOpen)?.scrollIntoView({block:'center'});
    }
  } catch(e){
    paintConnection(data?'disconnected':'waiting',data?'Showing last received data':'No feed yet');
    notice(data?'Live refresh failed. Check the SSH tunnel and controller mirror.':e.message,data?'problem':'caution');
  } finally{requestRunning=false;}
}
for(const id of ['source-search','source-state','source-profile'])$(id).addEventListener(id==='source-search'?'input':'change',()=>{sourceOpen=null;if(data)renderSources();});
$('batch-state').addEventListener('change',()=>{batchOpen=null;if(data)renderBatches();});
for(const id of ['model-test','model-run','model-horizon'])$(id).addEventListener('change',()=>{if(data)renderModels();});
for(const id of ['workflow-config','model-config'])$(id).addEventListener('change',event=>{
  selectedConfiguration=event.target.value;
  selectedStage='B';
  renderView();
});
$('source-table').addEventListener('click',event=>{
  if(!data)return;
  const batch=event.target.closest('[data-next-batch]');
  if(batch){
    const form=batch.closest('[data-archive-source]');
    form.elements.batch.stepUp();
    browseDatapoints(form);
    return;
  }
  const next=event.target.closest('[data-record-offset]');
  if(next){
    browseDatapoints(next.closest('[data-archive-source]'),Number(next.dataset.recordOffset));
    return;
  }
  const sort=event.target.closest('[data-catalogue-sort]');
  if(sort){
    const key=sort.dataset.catalogueSort;
    const direction=key===catalogueSort.key?(catalogueSort.direction==='ascending'?'descending':'ascending')
      :catalogueColumns[key].numeric?'descending':'ascending';
    catalogueSort={key,direction};
    renderSources();
    return;
  }
  const source=event.target.closest('[data-source]');
  if(!source)return;
  const id=source.dataset.source;
  sourceOpen=sourceOpen===id?null:id;
  controlSourceMode='engine';controlTag='';
  renderSources();
  $('source-table').querySelector(`[data-source="${CSS.escape(id)}"]`)?.focus();
});
$('source-table').addEventListener('change',event=>{
  const form=event.target.closest('[data-archive-source]');
  if(!form)return;
  if(event.target.name==='partition'){
    form.elements.batch.removeAttribute('max');
    form.elements.batch.value=1;
  }
  form.querySelector('[data-archive-results]').replaceChildren();
});
$('source-table').addEventListener('submit',event=>{
  const form=event.target.closest('[data-archive-source]');
  if(form){event.preventDefault();browseDatapoints(form);}
});
$('batch-table').addEventListener('click',e=>{const b=e.target.closest('[data-batch]');if(!b||!data)return;const id=b.dataset.batch;batchOpen=batchOpen===id?null:id;renderBatches();$('batch-table').querySelector(`[data-batch="${CSS.escape(id)}"]`)?.focus();});
$('workflow').addEventListener('click',event=>{
  const button=event.target.closest('[data-stage]');
  if(!button||!data?.workflow)return;
  event.preventDefault();
  selectedStage=button.dataset.stage;
  renderWorkflow();
  $('workflow-detail').scrollIntoView({block:'start'});
  $('workflow-detail').focus({preventScroll:true});
});
window.addEventListener('hashchange',updateNav);
updateNav();refresh();setInterval(refresh,4000);
