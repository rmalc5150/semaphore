"""Fit a Gaussian HMM to one archived CAISO price series without mixing market runs."""
from collections import defaultdict
import json
from math import isfinite

from forecast_workflow import Blocked, clock, read, sha256, write


def observations(ctx, hub):
    from forecast30_worker import depth
    from pyarrow import parquet as pq

    evidence = pq.read_table(ctx.artifact('B','evidence'), columns=['source_key','observation_id','batch_id','original_sha256'])
    eligible = {r['observation_id']:r for r in evidence.to_pylist() if r['source_key']=='caiso_prices'}
    by_time = defaultdict(list)
    matched = set()
    for batch in sorted({r['batch_id'] for r in eligible.values()}):
        frame = ctx.run/'batch-frames'/f'{batch}.frame'
        if not frame.is_file():
            continue
        publication = ctx.run/'publication'/f'{batch}.parquet'
        receipt = read(publication.with_name(f'{batch}-committed.json'))
        if receipt['status']!='committed' or sha256(publication)!=receipt['parquet_sha256']:
            raise ValueError(f'Invalid committed input receipt for {batch}')
        active = {}
        for records in pq.ParquetFile(publication).iter_batches(batch_size=256, columns=['observation_id','original_sha256','output_json']):
            for row in records.to_pylist():
                obs = eligible.get(row['observation_id'])
                if not obs or row['original_sha256']!=obs['original_sha256']:
                    continue
                tags = next((v for k,v in json.loads(row['output_json']) if k=='native_profile_fields'),[])
                info = {f['field_path']:f['value'] for f in tags if f['status']=='source_reported'}
                if info.get('market.symbol_as_reported')==hub and info.get('market.observation_kind')=='LMP_PRC' and info.get('market.price_basis')=='LMP':
                    active[row['observation_id']] = info.get('measurements') or []
        for row in depth.read_rows(frame):
            obs = row['observation']
            identifier = obs['observation_id']
            if identifier in matched or identifier not in active:
                continue
            native = obs.get('payload',{}).get('data') or {}
            if (native.get('NODE')!=hub or native.get('MARKET_RUN_ID')!='DAM' or native.get('XML_DATA_ITEM')!='LMP_PRC'
                    or native.get('LMP_TYPE')!='LMP'):
                continue
            if not any(str(a.get('sha256')).removeprefix('sha256:')==eligible[identifier]['original_sha256'] for a in row['candidate_refs']):
                continue
            for measurement in active[identifier]:
                if measurement['metric_key']!='LMP_PRC' or not measurement.get('evidence_ids'):
                    continue
                try:
                    start, end = clock(measurement.get('period_start')),clock(measurement.get('period_end'))
                    raw = float(native['MW'])
                    if (isfinite(raw) and raw==measurement.get('numeric_value') and end<=ctx.cutoff
                            and start==clock(native['INTERVALSTARTTIME_GMT']) and end==clock(native['INTERVALENDTIME_GMT'])):
                        by_time[start].append((raw,identifier))
                        matched.add(identifier)
                except (KeyError,TypeError,ValueError):
                    continue
    rows = [(t, values[0][0], values[0][1]) for t,values in sorted(by_time.items()) if len({v[0] for v in values})==1]
    if len(rows)<30:
        raise Blocked(f'{hub} has {len(rows)} qualified day-ahead samples at this cutoff. The diagnostic requires thirty samples.')
    return rows


def fit_model(values, states, iterations):
    import numpy as np

    def lse(a, axis=None):
        peak=np.max(a,axis=axis,keepdims=True)
        result=peak+np.log(np.sum(np.exp(a-peak),axis=axis,keepdims=True))
        return float(result.item()) if axis is None else np.squeeze(result,axis=axis)

    split=int(.7*len(values))
    center,scale=float(np.mean(values[:split])),float(np.std(values[:split]))
    if scale<=1e-8:
        raise Blocked('The training series has no variation')
    all_x=(np.asarray(values)-center)/scale
    x=all_x[:split]
    means=np.quantile(x,np.linspace(.15,.85,states))
    variance=np.ones(states)
    transition=.15/states+.85*np.eye(states)
    initial=np.full(states,1/states)

    def likelihood(seq):
        return -.5*(np.log(2*np.pi*variance)+(seq[:,None]-means)**2/variance)

    def forward(emission, step):
        log_alpha=np.empty_like(emission)
        log_alpha[0]=np.log(initial)+emission[0]
        for n in range(1,len(emission)):
            log_alpha[n]=emission[n]+lse(log_alpha[n-1,:,None]+step,axis=0)
        return log_alpha

    for _ in range(iterations):
        emission=likelihood(x)
        step=np.log(transition)
        alpha=forward(emission,step)
        beta=np.zeros_like(alpha)
        for n in range(len(x)-2,-1,-1):
            beta[n]=lse(step+emission[n+1]+beta[n+1],axis=1)
        overall=lse(alpha[-1])
        responsibility=np.exp(alpha+beta-overall)
        weights=responsibility.sum(axis=0)+1e-9
        expected=np.zeros_like(transition)
        for n in range(len(x)-1):
            expected+=np.exp(alpha[n,:,None]+step+emission[n+1]+beta[n+1]-overall)
        transition=expected+1e-3
        transition/=transition.sum(axis=1,keepdims=True)
        initial=(responsibility[0]+1e-3)/(responsibility[0].sum()+states*1e-3)
        means=(responsibility*x[:,None]).sum(axis=0)/weights
        variance=np.maximum((responsibility*(x[:,None]-means)**2).sum(axis=0)/weights, 1e-3)
    alpha=forward(likelihood(all_x),np.log(transition))
    log_likelihoods=lse(alpha,axis=1)
    test_scores=np.diff(log_likelihoods[split-1:])-np.log(scale)
    gaussian=-.5*(np.log(2*np.pi)+all_x[split:]**2)-np.log(scale)
    order=np.argsort(means)
    last=np.exp(alpha[-1]-log_likelihoods[-1])[order]
    return {'observations':len(values),'training_rows':split,'holdout_rows':len(values)-split,
            'hmm_mean_holdout_log_density':float(np.mean(test_scores)), 'gaussian_mean_holdout_log_density':float(np.mean(gaussian)),
            'state_means':(center+scale*means[order]).tolist(),'state_stddev':(scale*np.sqrt(variance[order])).tolist(),
            'transition':transition[np.ix_(order,order)].tolist(),'latest_filtered_state':last.tolist()}


def regime_stage(ctx, hub, states, iterations):
    rows=observations(ctx,hub)
    result=fit_model([value for _,value,_ in rows],states,iterations)
    result.update(model='gaussian-hmm@1',scope='Retrospective CAISO day-ahead price diagnostic by observed interval',
                  hub=hub, market_run='DAM', states=states, iterations=iterations, cutoff=ctx.cutoff.isoformat(),
                  first_interval=rows[0][0].isoformat(),last_interval=rows[-1][0].isoformat(),
                  observation_ids=[identifier for _,_,identifier in rows])
    report=ctx.output/'regime-diagnostic.json'
    write(report,result)
    metrics={k:v for k,v in result.items() if k not in {'observation_ids','transition','state_means','state_stddev','latest_filtered_state'}}
    metrics['latest_filtered_state']=result['latest_filtered_state']
    return {'regime_diagnostic':report},metrics
