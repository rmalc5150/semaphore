'use strict';
let openExperiment=null;
let experimentBusy=false;
const experimentSamples=new Map();

function experimentSources(){
  return new Map(data.sources.filter(s=>s.key&&s.committed>0).map(s=>[s.key,s.name]));
}

function experimentTable(body,html){
  if(body.dataset.rendered!==html){body.innerHTML=html;body.dataset.rendered=html;}
}

function experimentJobStatus(job,showState=true){
  const cancellable=['queued','running'].includes(job.state);
  return `<div class="experiment-status">
    ${showState?pill(controlLabels[job.state]||words(job.state),controlColors[job.state]||'held'):''}
    <span>${esc(jobSummary(job))}</span>
    ${cancellable?`<button type="button" class="dependency" data-job-cancel="${esc(job.id)}">Cancel</button>`:''}
    ${job.progress?.total>0?progress(job.progress.current,job.progress.total,'Verified releases scanned'):''}
    ${job.progress?.total>0?`<p class="muted">${count(job.progress.current)} of ${count(job.progress.total)} releases scanned</p>`:''}
  </div>`;
}

function experimentAllocation(sample){
  if(!sample)return '';
  const names=experimentSources();
  return `<p class="muted">${count(sample.selected)} of ${count(sample.requested)} requested · ${count(sample.selected_sources)} sources · ${count(sample.eligible)} eligible after exclusions · seed ${esc(sample.seed)} · ${esc(utc(sample.cutoff))}</p>
    <details class="experiment-allocation"><summary>Sample by source</summary>
    <div class="table-scroll"><table><thead><tr><th scope="col">Source</th><th scope="col" class="num">Eligible</th><th scope="col" class="num">Selected</th><th scope="col" class="num">Weight</th></tr></thead><tbody>
    ${Object.entries(sample.allocation).sort(([a],[b])=>(names.get(a)||a).localeCompare(names.get(b)||b)).map(([key,row])=>`<tr>
      <td>${esc(names.get(key)||key)}</td><td class="num">${count(row.available)}</td><td class="num">${count(row.selected)}</td><td class="num">${esc(sample.weights[key]??1)}</td></tr>`).join('')}
    </tbody></table></div>${sample.excluded.length?`<p class="muted">Excluded · ${sample.excluded.map(key=>esc(names.get(key)||key)).join(', ')}</p>`:''}</details>`;
}

function renderExperimentControls(config){
  const assignment=$('experiment-assignment'), launch=$('experiment-launch');
  const supported=!!config&&!config.archived&&config.runtime==='1@1'&&['A','B'].every(stage=>config.runnable.includes(stage));
  assignment.hidden=launch.hidden=!supported;
  $('experiment-scope').textContent=supported?
    'Draw from the committed experiment corpus on m7i. The evidence check runs the sample through admission and point-in-time validation. A full workflow reports progress through its available stages.':
    config?.archived?'This configuration is deleted. Recorded experiments remain available.':
    'Source-weighted sampling requires the point-in-time evidence configuration. Price-only and synthetic configurations use their fixed holdouts.';
  if(!supported){
    experimentTable($('experiment-sample-progress'),'');
    $('experiment-message').textContent='';
    return;
  }
  if(!assignment.elements.cutoff.value)assignment.elements.cutoff.value=(data.source_audit?.cutoff||config.cutoff||new Date().toISOString()).slice(0,19);
  launch.elements.stage.options[1].hidden=!config.workflow.stages.R;
  if(!config.workflow.stages.R)launch.elements.stage.value='B';
  const sources=[...experimentSources()].sort(([,a],[,b])=>a.localeCompare(b));
  experimentTable($('experiment-source-policy'),sources.map(([key,name])=>`<tr data-source-key="${esc(key)}">
    <td>${esc(name)}<div class="version">${esc(key)}</div></td>
    <td><input type="checkbox" data-exclude aria-label="Exclude ${esc(name)}"></td>
    <td><input type="number" data-weight min="0.1" max="100" step="0.1" value="1" required aria-label="Weight for ${esc(name)}"></td>
  </tr>`).join(''));
  $('experiment-policy-count').textContent=`· ${count(sources.length)} sources with committed rows`;
  filterExperimentSources();
  const jobs=controlState.jobs.filter(j=>j.request.action==='experiment_sample'&&j.request.configuration===config.key&&j.request.fingerprint===config.fingerprint);
  const completed=jobs.filter(j=>j.state==='complete'&&j.result?.sample);
  const choice=$('experiment-sample-choice');
  const preferred=experimentSamples.get(config.key)||completed[0]?.id;
  options(choice,completed.map(j=>`<option value="${esc(j.id)}">${count(j.result.sample.selected)} rows · seed ${esc(j.result.sample.seed)} · ${esc(utc(j.created_at))}</option>`).join(''),
    preferred,completed[0]?.id);
  choice.disabled=!completed.length;
  const saved=completed.find(j=>j.id===choice.value);
  const latest=jobs[0];
  const progressJob=latest&&latest.state!=='complete'?latest:saved;
  experimentTable($('experiment-sample-progress'),(progressJob?experimentJobStatus(progressJob):'')+
    (saved?experimentAllocation(saved.result.sample):''));
  const assigning=['queued','running','cancelling'].includes(latest?.state);
  $('experiment-assign').disabled=!controlHealthy||experimentBusy||assigning;
  $('experiment-run').disabled=!controlHealthy||experimentBusy||!saved||(assigning&&preferred===latest.id);
}

function filterExperimentSources(){
  const query=$('experiment-source-filter').value.trim().toLowerCase();
  for(const row of $('experiment-source-policy').rows)row.hidden=!row.cells[0].textContent.toLowerCase().includes(query);
}

function experimentRunDetail(config,result){
  const job=result.experiment;
  const order=job.progress?.stages||Object.keys(result.jobs);
  const stageRows=order.map(stage=>{
    const entry=result.jobs[stage];
    const state=entry?.state||'planned';
    const metrics=Object.entries(entry?.metrics||{}).map(([key,value])=>`${count(value)} ${words(key).toLowerCase()}`).join(' · ');
    return `<tr><td>${esc(config.workflow.stages[stage]?.name||stage)}</td>
      <td>${pill(jobLabels[state]||words(state),jobColors[state]||'held')}</td>
      <td>${esc(entry?.reason||metrics||'—')}</td></tr>`;
  }).join('');
  const saved=controlState.jobs.find(j=>j.id===job.request.sample_job);
  return experimentJobStatus(job,false)+(stageRows?`<div class="table-scroll experiment-stages"><table>
    <thead><tr><th scope="col">Stage</th><th scope="col">Status</th><th scope="col">Result</th></tr></thead><tbody>${stageRows}</tbody>
    </table></div>`:'')+experimentAllocation(job.result?.sample||saved?.result?.sample);
}

async function submitExperiment(action,fields){
  if(experimentBusy||!controlHealthy)return;
  const configuration=$('model-config').value;
  const message=$('experiment-message');
  message.textContent='';
  delete message.dataset.tone;
  experimentBusy=true;
  $('experiment-assign').disabled=$('experiment-run').disabled=true;
  try{
    const job=await postControl('/api/cockpit/jobs',{action,configuration,...fields});
    if(action==='experiment_sample')experimentSamples.set(configuration,job.id);
    if(action==='experiment_run'&&$('model-config').value===configuration){
      openExperiment={configuration,test:job.request.test,execution:`cockpit-${job.id.slice(0,12)}`};
      $('model-detail').closest('.panel').scrollIntoView({block:'start'});
    }
    await refreshCockpit();
  }catch(error){
    message.dataset.tone='problem';
    message.textContent=error.message;
  }finally{
    experimentBusy=false;
    if(data&&view==='models')renderModels();
  }
}

window.addEventListener('DOMContentLoaded',()=>{
  $('experiment-source-filter').addEventListener('input',filterExperimentSources);
  $('experiment-source-policy').addEventListener('change',event=>{
    if(event.target.hasAttribute('data-exclude'))event.target.closest('tr').querySelector('[data-weight]').disabled=event.target.checked;
  });
  $('experiment-sample-choice').addEventListener('change',event=>{
    experimentSamples.set($('model-config').value,event.target.value);
    renderModels();
  });
  $('experiment-assignment').addEventListener('submit',event=>{
    event.preventDefault();
    const fields=event.currentTarget.elements;
    const exclude=[], weights={};
    for(const row of $('experiment-source-policy').rows){
      const key=row.dataset.sourceKey;
      const weight=row.querySelector('[data-weight]').valueAsNumber;
      if(row.querySelector('[data-exclude]').checked)exclude.push(key);
      else if(weight!==1)weights[key]=weight;
    }
    const seed=fields.seed.value===''?crypto.getRandomValues(new Uint32Array(1))[0]:fields.seed.valueAsNumber;
    submitExperiment('experiment_sample',{size:fields.size.valueAsNumber,seed,cutoff:fields.cutoff.value+'Z',exclude,weights});
  });
  $('experiment-launch').addEventListener('submit',event=>{
    event.preventDefault();
    submitExperiment('experiment_run',Object.fromEntries(new FormData(event.currentTarget)));
  });
});
