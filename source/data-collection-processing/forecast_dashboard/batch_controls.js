'use strict';
const metadataSelection=new Map();
const metadataBatchLimit=24;
let metadataSubmitting=false;
let openMetadataBatch=null;

function batchProfiles(source){
  const audit=source.audit||{};
  return [...new Set([source.profile,audit.configured_profile,...(audit.secondary_profiles||[]),
    ...Object.keys(audit.profiles_executed||{})].map(value=>/^ME-(0[1-9]|1[0-9]|2[0-7])(?:@[0-9.]+)?$/.exec(value)?.[1])
    .filter(Boolean).map(number=>`ME-${number}@1.1.0`))];
}

function batchDatasets(source){
  const all=data.datapoints?.sources?.[source.key]||[];
  return data.sources.filter(route=>route.key===source.key).length>1?
    all.filter(dataset=>source.audit?.datasets?.includes(dataset.dataset)):all;
}

function renderBatchPicker(){
  const form=$('metadata-batch-picker');
  const source=form.elements.source, dataset=form.elements.partition;
  const routes=data.sources.filter(route=>batchDatasets(route).length&&batchProfiles(route).length)
    .sort((a,b)=>a.name.localeCompare(b.name));
  options(source,routes.map(route=>`<option value="${esc(route.id)}">${esc(route.name)}</option>`).join(''),source.value,routes[0]?.id);
  const route=routes.find(item=>item.id===source.value);
  const partitions=route?batchDatasets(route):[];
  options(dataset,partitions.map(part=>`<option value="${esc(part.dataset)}">${esc(part.dataset)} · ${count(part.rows)} rows</option>`).join(''),
    dataset.value,partitions[0]?.dataset);
  const revision=JSON.stringify([route?.id,partitions.find(part=>part.dataset===dataset.value)?.sha256]);
  if(form.dataset.revision!==revision){
    form.dataset.revision=revision;
    form.elements.batch.value=1;
    form.elements.batch.removeAttribute('max');
    form.querySelector('[data-archive-results]').replaceChildren();
  }
  form.dataset.archiveSource=route?.key||'';
  form.dataset.catalogueId=route?.id||'';
  form.querySelector('button[type="submit"]').disabled=!route;
  renderBatchSelection();
}

function batchRecordKey(record){
  return [record.digest,record.batch,record.offset].join('/');
}

function batchRecordControl(form,record,query){
  if(!record.row_sha256)return '';
  const item={catalogue_id:form.dataset.catalogueId,dataset:query.get('dataset'),digest:query.get('digest'),
    batch:Number(query.get('batch')),offset:record.offset,row_sha256:record.row_sha256,record_id:record.id};
  return `<label class="metadata-pick"><input type="checkbox" data-batch-record="${esc(JSON.stringify(item))}"
      ${metadataSelection.has(batchRecordKey(item))?'checked':''}
      aria-label="Select ${esc(record.id||'this datapoint')}"> Select for batch</label>`;
}

function renderBatchSelection(){
  const root=$('metadata-batch-selection');
  const focus=root.contains(document.activeElement)?document.activeElement.dataset:{};
  const selected=[...metadataSelection.entries()];
  const runs=selected.reduce((total,[,item])=>total+item.profiles.length,0);
  const html=selected.length?`<div class="table-scroll"><table aria-label="Selected datapoints and engines">
    <thead><tr><th scope="col">Datapoint</th><th scope="col">Engine profiles</th><th scope="col">Selection</th></tr></thead><tbody>
    ${selected.map(([key,item])=>`<tr><td>${esc(item.record_id||item.row_sha256.slice(0,12))}
      <small class="key">${esc(data.sources.find(source=>source.id===item.catalogue_id)?.name||item.catalogue_id)} · ${esc(item.dataset)}</small></td>
      <td><div class="metadata-engine-options">${item.available.map(profile=>`<label><input type="checkbox" data-profile-for="${esc(key)}"
        value="${esc(profile)}" ${item.profiles.includes(profile)?'checked':''} aria-label="${esc(profile)} for ${esc(item.record_id||'selected datapoint')}"> ${esc(profile)}</label>`).join('')}</div></td>
      <td><button type="button" class="dependency" data-remove-record="${esc(key)}">Remove</button></td></tr>`).join('')}
    </tbody></table></div><p class="muted">${count(selected.length)} datapoints · ${count(runs)} engine runs · up to ${metadataBatchLimit} per batch</p>`:
    no('Select datapoints from the browser above.');
  if(root.dataset.rendered!==html){
    if(focus.profileFor){
      const profile=document.activeElement.value;
      const key=focus.profileFor;
      root.innerHTML=html;
      root.querySelector(`[data-profile-for="${CSS.escape(key)}"][value="${CSS.escape(profile)}"]`)?.focus({preventScroll:true});
    }else root.innerHTML=html;
    root.dataset.rendered=html;
  }
  $('metadata-batch-submit').disabled=metadataSubmitting||!controlHealthy||!runs||runs>metadataBatchLimit||
    selected.some(([,item])=>!item.profiles.length);
}

function renderMetadataBatchResults(){
  const root=$('metadata-batch-results');
  const selected=new Set([...root.querySelectorAll('details[open]')].map(detail=>detail.dataset.metadataResult));
  if(openMetadataBatch)selected.add(openMetadataBatch);
  const jobs=controlState.jobs.filter(job=>job.request.action==='metadata_batch');
  const html=jobs.length?jobs.map(job=>{
    const active=['queued','running','cancelling'].includes(job.state);
    const result=job.result, p=job.progress;
    return `<details class="metadata-batch-result" data-metadata-result="${esc(job.id)}" ${selected.has(job.id)?'open':''}>
      <summary><strong>${esc(job.request.label)}</strong> ${pill(controlLabels[job.state]||words(job.state),controlColors[job.state]||'held')}
        <small class="key">${esc(utc(job.created_at))} · ${count(job.request.items.length)} datapoints</small></summary>
      <p class="muted">${esc(jobSummary(job))}</p>
      ${active&&p?.total?progress(p.current,p.total,'Metadata engine runs finished'):''}
      ${['queued','running'].includes(job.state)?`<button type="button" class="dependency" data-job-cancel="${esc(job.id)}">Cancel</button>`:''}
      ${result?.rows?`<div class="subhead">${Object.entries(result.outcomes).map(([status,n])=>pill(`${count(n)} ${words(status).toLowerCase()}`,status==='processed'?'green':status==='failed'?'rose':'waiting')).join('')}
        <a class="link" href="/api/cockpit/metadata-batch/${esc(job.id)}" download>Download full metadata (JSONL)</a></div>
        <div class="table-scroll"><table aria-label="Metadata batch results"><thead><tr><th scope="col">Datapoint</th><th scope="col">Engine</th>
          <th scope="col">Outcome</th><th scope="col">Tags and notes</th></tr></thead><tbody>${result.rows.map(row=>`<tr>
          <td>${esc(row.record)}<small class="key">${esc(row.source)}</small></td>
          <td>${esc(row.executed_profile||row.profile)}${row.executed_profile&&row.executed_profile!==row.profile?`<small class="key">Requested ${esc(row.profile)}</small>`:''}
            ${row.parser?`<small class="key">${esc(row.parser)}</small>`:''}</td>
          <td>${pill(words(row.state),row.state==='processed'?'green':row.state==='failed'?'rose':'waiting')}</td>
          <td>${row.fields?`<span>${count(row.fields)} tags with values</span><small class="key">${row.tags.map(esc).join(' · ')}</small>`:''}
            ${row.preview?.length?`<details class="metadata-tag-preview"><summary>Inspect tag values</summary>${details(row.preview)}</details>`:''}
            ${row.reason?`<small class="key">${esc(row.reason)}</small>`:''}</td></tr>`).join('')}</tbody></table></div>`:''}
    </details>`;
  }).join(''):no('No metadata batches have been run from this screen.');
  // Ignore disclosure state when comparing receipts so a poll preserves the reader's open rows.
  const signature=JSON.stringify(jobs);
  if(root.dataset.rendered!==signature||openMetadataBatch){
    root.innerHTML=html;
    root.dataset.rendered=signature;
    openMetadataBatch=null;
  }
}

window.addEventListener('DOMContentLoaded',()=>{
  const picker=$('metadata-batch-picker');
  const selection=$('metadata-batch-selection');
  const message=$('metadata-batch-message');
  picker.addEventListener('submit',event=>{event.preventDefault();browseDatapoints(picker);});
  picker.addEventListener('click',event=>{
    if(event.target.closest('[data-next-batch]')){
      picker.elements.batch.stepUp();
      browseDatapoints(picker);
    }
    const next=event.target.closest('[data-record-offset]');
    if(next)browseDatapoints(picker,Number(next.dataset.recordOffset));
  });
  picker.addEventListener('change',event=>{
    const input=event.target;
    if(input.hasAttribute('data-batch-record')){
      const item=JSON.parse(input.dataset.batchRecord);
      const key=batchRecordKey(item);
      if(input.checked){
        if(metadataSelection.size>=metadataBatchLimit){
          input.checked=false;
          message.textContent=`Select up to ${metadataBatchLimit} datapoints per batch.`;
          return;
        }
        const route=data.sources.find(source=>source.id===item.catalogue_id);
        const available=batchProfiles(route);
        metadataSelection.set(key,{...item,available,profiles:available.slice(0,1)});
      }else metadataSelection.delete(key);
      message.textContent='';
      renderBatchSelection();
    }else if(input.name==='source'||input.name==='partition')renderBatchPicker();
    else if(input.name==='batch')picker.querySelector('[data-archive-results]').replaceChildren();
  });
  selection.addEventListener('change',event=>{
    if(!event.target.dataset.profileFor)return;
    const item=metadataSelection.get(event.target.dataset.profileFor);
    const profile=event.target.value;
    item.profiles=event.target.checked?[...item.profiles,profile]:item.profiles.filter(value=>value!==profile);
    renderBatchSelection();
  });
  selection.addEventListener('click',event=>{
    const remove=event.target.closest('[data-remove-record]');
    if(!remove)return;
    const key=remove.dataset.removeRecord;
    metadataSelection.delete(key);
    for(const input of picker.querySelectorAll('[data-batch-record]')){
      if(batchRecordKey(JSON.parse(input.dataset.batchRecord))===key)input.checked=false;
    }
    renderBatchSelection();
  });
  $('metadata-batch-run').addEventListener('submit',async event=>{
    event.preventDefault();
    if($('metadata-batch-submit').disabled)return;
    const form=event.currentTarget;
    const items=[...metadataSelection.values()].map(({available,...item})=>item);
    metadataSubmitting=true;
    message.textContent='';
    delete message.dataset.tone;
    renderBatchSelection();
    try{
      const job=await postControl('/api/cockpit/jobs',{action:'metadata_batch',name:form.elements.name.value,items});
      openMetadataBatch=job.id;
      message.textContent='Batch queued. Follow it under Batch results.';
      await refreshCockpit();
    }catch(error){
      message.textContent=error.message;
      message.dataset.tone='problem';
    }finally{
      metadataSubmitting=false;
      renderBatchSelection();
    }
  });
});
