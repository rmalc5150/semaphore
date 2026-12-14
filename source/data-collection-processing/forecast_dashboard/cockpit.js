'use strict';
let controlState={token:null,jobs:[]};
let controlHealthy=false;
let controlSourceMode='engine';
let controlTag='';

const controlLabels={queued:'Queued',running:'Running',cancelling:'Stopping',cancelled:'Cancelled',blocked:'Blocked',failed:'Failed',
  complete:'Completed',recorded:'Recorded',interrupted:'Interrupted'};
const controlColors={complete:'green',recorded:'green',running:'active',queued:'waiting',cancelling:'waiting',blocked:'rose',failed:'rose',interrupted:'rose'};

function controlForm(action, fields, label, scope){
  return `<form class="control-form" data-cockpit-action="${esc(action)}" ${scope}>
    <div class="control-fields">${fields}</div><button type="submit" class="control-primary">${esc(label)}</button>
    <p class="control-message" role="status"></p></form>`;
}

function stageControls(config,stage){
  const executable=(config.runnable||[]).includes(stage);
  const fields=`data-config="${esc(config.key)}" data-node="${esc(stage)}"`;
  const test=`<label>Test ID<input name="test" required value="B" maxlength="40" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]*"></label>`;
  const cutoff=(config.cutoff||new Date().toISOString()).slice(0,19);
  const stageFields=config.runtime==='1@1'?`${test}<label>Cutoff (UTC)<input name="cutoff" type="datetime-local" step="1" required value="${esc(cutoff)}"></label>
    ${stage==='K'?'<label>Day-ahead price series<select name="hub"><option value="TH_NP15_GEN-APND">CAISO NP15</option><option value="TH_SP15_GEN-APND">CAISO SP15</option></select></label><label>Gaussian HMM regimes<input name="states" type="number" min="2" max="3" value="2" required></label><label>Fit iterations<input name="iterations" type="number" min="5" max="40" value="20" required></label>':''}
    ${stage==='N'?'<label class="control-wide">Observed or hypothetical input (JSON)<textarea name="input" required placeholder="Enter the kind, input_id and payload"></textarea></label>':''}`:
    `${test}<label>Epochs<input name="epochs" type="number" min="1" max="20" value="6" required></label>
    <label>Learning rate<input name="learning_rate" type="number" min="0.0001" max="0.03" step="0.0001" value="0.003" required></label>
    <label>Ridge penalty<input name="ridge_alpha" type="number" min="0.01" max="100" step="0.01" value="3" required></label>`;
  const label=config.runtime==='1@1'?'Run stage':'Run holdout calibration';
  const coverage=data.source_audit?.summary?.tag_rows;
  const readiness=config.key==='1@1'&&coverage ? {
    C:`${count(coverage.free_text_mentions)} audited observations carry free-text mentions.`,
    D:`${count(coverage.isic_verified)} reviewed classifications and ${count(coverage.isic_actor_object_candidate)} actor or activity candidates.`,
    E:`${count(coverage.entity_mention)} observations carry mentions and ${count(coverage.registry_uuid)} carry a resolved registry identity.`,
    F:`${count(coverage.relationship_assertions)} audited observations carry documented relationships.`,
    H:`${count(coverage.relationship_assertions)} audited observations carry documented relationships.`,
    K:`${count(coverage.dated_numeric_measurements)} audited observations carry a dated numeric measurement.`
  }[stage] : null;
  return `<div class="control-panel" id="stage-controls"><h3>Controls and calibration</h3>
    ${readiness?`<p class="muted">${esc(readiness)}</p>`:''}
    ${!controlHealthy?no('Connecting to the worker controls.'):executable?
      controlForm('workflow',stageFields,label,fields):
      `<p class="muted">Choose an implementation that supports the model plan, or record the calibration requirements.</p>
       ${controlForm('stage_plan','<label class="control-wide">Calibration plan<textarea name="note" required maxlength="1200"></textarea></label>','Save calibration plan',fields)}`}
    <div data-cockpit-jobs="stage" data-config="${esc(config.key)}" data-node="${esc(stage)}"></div></div>`;
}

function sourceControls(source){
  if(!source.audit)return '';
  const audit=source.audit;
  const options=[...new Set([audit.configured_profile,...audit.secondary_profiles,...Object.keys(audit.profiles_executed)])].filter(Boolean);
  const scope=`data-route="${esc(source.id)}"`;
  const label=controlSourceMode==='problem'?'Repair notes':controlSourceMode==='tag'?'Recheck metadata tag':'Replay parser';
  const replay=options.length?controlForm('source_replay',`<label>Parser profile<select name="profile">${options.map(p=>`<option>${esc(p)}</option>`).join('')}</select></label>
        <label>Archived originals to replay<input name="limit" type="number" min="1" max="10" value="3" required></label>
        ${controlSourceMode==='tag'?`<label>Tag or field path<input name="field" value="${esc(controlTag)}" maxlength="110" required></label>`:''}`,
        controlSourceMode==='problem'?'Run repair replay':label,scope):no('This route needs a registered parser profile.');
  return `<div id="source-controls" class="control-panel" tabindex="-1"><h3>${label}</h3>
    ${!controlHealthy?no('Connecting to the worker controls.'):controlSourceMode==='problem'?
      controlForm('source_review',`<label class="control-wide">Repair note<textarea name="note" maxlength="1200" required>${esc(source.blocker?words(source.blocker)+'. ':'')}</textarea></label>`,'Record source repair',scope)+replay:replay}
    <div data-cockpit-jobs="source" data-route="${esc(source.id)}"></div></div>`;
}

function jobSummary(job){
  const latest=job.progress?.message;
  const result=job.result;
  const request=job.request;
  if(request.note)return request.note;
  const regime=result?.jobs?.K?.metrics;
  if(regime?.model==='gaussian-hmm@1'){
    return `${regime.hub} · ${count(regime.holdout_rows)} later observations · HMM mean log density ${dec(regime.hmm_mean_holdout_log_density)} · Gaussian baseline ${dec(regime.gaussian_mean_holdout_log_density)}`;
  }
  if(result?.checked!=null){
    const detail=result.tag?` · ${count(result.rows_with_tag)} with ${result.tag}`:'';
    const failures=Object.entries(result.failures||{}).map(([why,n])=>`${words(why)} (${count(n)})`).join(' · ');
    const parsers=Object.keys(result.parsers||{}).join(', ');
    return `${count(result.admitted)} of ${count(result.checked)} admitted${detail}${parsers?` · ${parsers}`:''}${failures?` · ${failures}`:''}`;
  }
  return result?.message||job.message||latest||'';
}

function refreshJobLists(){
  for(const panel of document.querySelectorAll('[data-cockpit-jobs]')){
    const matching=controlState.jobs.filter(j=>{
      if(panel.dataset.cockpitJobs==='stage')return j.request.stage===panel.dataset.node&&j.request.configuration===panel.dataset.config;
      if(panel.dataset.cockpitJobs==='source')return j.request.source===panel.dataset.route;
      return true;
    });
    const limit=panel.dataset.cockpitJobs==='all'?80:5;
    panel.innerHTML=matching.length?`<ul class="control-jobs">${matching.slice(0,limit).map(job=>{
      const color=controlColors[job.state]||'held';
      const action=job.request.test?`Test ${job.request.test} · `:'';
      return `<li><div><strong>${esc(action+job.request.label)}</strong> ${pill(controlLabels[job.state]||words(job.state),color)}
        <small>${esc(jobSummary(job))}</small><small>${esc(utc(job.updated_at))}</small></div>
        ${['queued','running'].includes(job.state)?`<button type="button" class="dependency" data-job-cancel="${esc(job.id)}">Cancel</button>`:''}</li>`;
    }).join('')}</ul>`:no('No recorded jobs here yet.');
  }
}

function additionalTests(config){
  return controlState.jobs.filter(j=>['workflow','experiment_run'].includes(j.request.action)&&j.request.configuration===config.key&&j.request.fingerprint===config.fingerprint)
    .map(j=>({test:j.request.test,title:j.request.label,execution:`cockpit-${j.id.slice(0,12)}`,cutoff:j.request.cutoff,
      state:j.state==='complete'&&j.request.action==='workflow'&&!j.result?.metrics?'awaiting_evaluation':j.state,
      jobs:j.result?.jobs||j.stages||{},metrics:j.result?.metrics||null,experiment:j.request.action==='experiment_run'?j:null}));
}

function latestStageJob(config,stage){
  return controlState.jobs.find(j=>j.request.action==='workflow'&&j.request.configuration===config.key&&
    j.request.fingerprint===config.fingerprint&&j.request.stage===stage)?.result?.jobs?.[stage];
}

async function refreshCockpit(){
  try{
    const reply=await fetch('/api/cockpit',{cache:'no-store',signal:AbortSignal.timeout(5000)});
    if(!reply.ok)return;
    const next=await reply.json();
    const initial=!controlHealthy;
    const changed=JSON.stringify(next.jobs)!==JSON.stringify(controlState.jobs);
    controlState=next;
    controlHealthy=true;
    if(data&&(initial||changed)&&view==='models')renderModels();
    if(data&&initial&&['workflow','sources'].includes(view))renderView();
    if(data&&initial&&view==='metadata')renderBatchSelection();
    if(data&&(initial||changed)&&view==='metadata')renderMetadataBatchResults();
    if(initial||changed)refreshJobLists();
  }catch(e){ /* The next poll will retry the private connection. */ }
}

async function postControl(path, body){
  const reply=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Optima-Cockpit':controlState.token},body:JSON.stringify(body)});
  const result=await reply.json();
  if(!reply.ok)throw new Error(result.error||'The worker rejected this request.');
  return result;
}

function openWorkflowEditor(action){
  if(!data?.workflow_configurations?.length)return;
  const form=$('workflow-editor-form');
  const config=data.workflow_configurations.find(item=>item.key===selectedConfiguration);
  form.dataset.workflowAction=action;
  form.dataset.config=config?.key||'';
  form.dataset.stage=selectedStage;
  $('workflow-editor-status').textContent='';
  if(action==='edit_node'){
    if(!config)return;
    const code=config.adapter_options[selectedStage];
    const chosen=config.adapter_bindings[selectedStage];
    $('workflow-editor-title').textContent=`Edit ${config.workflow.stages[selectedStage].name}`;
    $('workflow-editor-fields').innerHTML=`
      <label>Implementation<select name="adapter"><option value="">Unassigned</option>
      ${code?`<option value="${esc(code)}" ${code===chosen?'selected':''}>${esc(code)}</option>`:''}</select></label>
      <label class="control-wide">Models, one per line<textarea name="model" maxlength="700">${esc((config.model_plan[selectedStage]||[]).join('\n'))}</textarea></label>`;
    $('workflow-editor-save').textContent='Save new revision';
  }else{
    const available=action==='restore'?data.workflow_configurations.filter(item=>item.archived):data.workflow_configurations;
    $('workflow-editor-title').textContent=action==='restore'?'Restore configuration':'Add configuration';
    $('workflow-editor-fields').innerHTML=`
      ${action==='create'?'<label>Configuration name<input name="name" maxlength="100" required></label>':''}
      <label>${action==='create'?'Start from':'Configuration'}<select name="configuration">
        ${available.map(item=>`<option value="${esc(item.key)}" ${item.key===config?.key?'selected':''}>${esc(item.name)} · ${esc(item.key)}</option>`).join('')}
      </select></label>`;
    $('workflow-editor-save').textContent=action==='restore'?'Restore':'Add configuration';
  }
  $('workflow-editor').showModal();
}

async function updateWorkflowConfig(request){
  if(!controlHealthy)throw new Error('The worker controls are connecting. Try again shortly.');
  const result=await postControl('/api/cockpit/configurations',request);
  selectedConfiguration=result.action==='archive'?null:result.configuration;
  const status=$('workflow-management-status');
  status.textContent={archive:'Configuration deleted. Its revisions and experiments remain available.',
    create:'Configuration added.',edit_node:'Saved as a new revision.',restore:'Configuration restored.'}[result.action];
  status.hidden=false;
  await refresh();
}

function controlRequest(form){
  const fields=Object.fromEntries(new FormData(form));
  const payload={action:form.dataset.cockpitAction,configuration:form.dataset.config,stage:form.dataset.node,source:form.dataset.route,...fields};
  for(const field of ['epochs','learning_rate','ridge_alpha','limit','states','iterations'])if(field in payload)payload[field]=Number(payload[field]);
  if(payload.cutoff)payload.cutoff=payload.cutoff+'Z';
  if(payload.input)payload.input=JSON.parse(payload.input);
  return payload;
}

window.addEventListener('DOMContentLoaded',()=>{
  document.body.addEventListener('submit',async event=>{
    const form=event.target.closest('form[data-cockpit-action]');
    if(!form)return;
    event.preventDefault();
    const message=form.querySelector('.control-message');
    const button=form.querySelector('button[type="submit"]');
    message.textContent='';
    delete message.dataset.tone;
    button.disabled=true;
    try{
      const job=await postControl('/api/cockpit/jobs',controlRequest(form));
      message.textContent=job.state==='recorded'?'Saved.':'Queued on m7i.';
      message.dataset.tone=job.state==='recorded'?'good':'caution';
      await refreshCockpit();
    }catch(error){message.textContent=error.message;message.dataset.tone='problem';}
    finally{button.disabled=false;}
  });
  document.body.addEventListener('click',async event=>{
    if(event.target.closest('#workflow-edit-node'))openWorkflowEditor('edit_node');
    const stop=event.target.closest('[data-job-cancel]');
    if(stop){
      try{await postControl('/api/cockpit/cancel',{id:stop.dataset.jobCancel});await refreshCockpit();}
      catch(error){stop.textContent=error.message;}
    }
    const source=event.target.closest('[data-source-control]');
    if(!source||!data)return;
    controlSourceMode=source.dataset.sourceControl;
    controlTag=source.dataset.tag||'';
    renderSources();
    $('source-controls')?.scrollIntoView({block:'start'});
    $('source-controls')?.focus({preventScroll:true});
  });
  $('workflow-add').addEventListener('click',()=>openWorkflowEditor('create'));
  $('workflow-restore').addEventListener('click',()=>openWorkflowEditor('restore'));
  $('workflow-editor-cancel').addEventListener('click',()=>$('workflow-editor').close());
  $('workflow-delete').addEventListener('click',async ()=>{
    const configuration=selectedConfiguration;
    if(!configuration||!confirm('Delete this configuration from the workflow list? Its experiment results will remain available.'))return;
    try{await updateWorkflowConfig({action:'archive',configuration});}
    catch(error){const status=$('workflow-management-status');status.textContent=error.message;status.hidden=false;}
  });
  async function saveEditor(){
    const form=$('workflow-editor-form');
    const button=$('workflow-editor-save');
    if(button.disabled||!form.reportValidity())return;
    button.disabled=true;
    try{
      await updateWorkflowConfig({action:form.dataset.workflowAction,configuration:form.dataset.config,
        stage:form.dataset.stage,...Object.fromEntries(new FormData(form))});
      $('workflow-editor').close();
    }catch(error){$('workflow-editor-status').textContent=error.message;}
    finally{button.disabled=false;}
  }
  $('workflow-editor-save').addEventListener('click',saveEditor);
  $('workflow-editor-form').addEventListener('submit',event=>{event.preventDefault();saveEditor();});
  refreshCockpit();
  setInterval(refreshCockpit,3000);
});
