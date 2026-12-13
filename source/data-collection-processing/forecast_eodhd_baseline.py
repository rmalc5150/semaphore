"""Real retrospective EODHD price-only calibration. Preserve the raw market catalog flags."""
import csv,datetime as dt,json,sys
from pathlib import Path
from collections import Counter,defaultdict
import numpy as np
import torch
from forecast_signal_lab import H,Q,ridge,neural,measure,seed

WORKER='i-0bc32e0dd5683f801'
VERSION='eodhd-observed-close-baseline@1.0.1'
def day(s):return dt.date.fromisoformat(s[:10])
def neighbor(a,b):
    return (b-a).days==1 or (a.weekday()==4 and b.weekday()==0 and (b-a).days==3)
def benchmark(root,output,epochs=6,learning_rate=.003,ridge_alpha=3):
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()!=WORKER:raise SystemExit('not m7i')
    torch.set_num_threads(2);seed()
    def table(fn):
        with (root/fn).open(encoding='utf-8-sig') as f:return list(csv.DictReader(f))
    raw=table('market-prices-bounded-research.csv')
    action=table('eodhd-sampled-corporate-actions.csv')
    custody=json.loads((root/'eodhd-model-input-provenance.json').read_text())
    windows={a[1]:(a[0],day(a[2]),day(a[3])) for a in custody['price_windows'] if set(a[4].split(','))=={'prices','splits','dividends'}}
    crosses=defaultdict(set)
    for r in action:
        if r['kind'].lower() not in {'dividends','dividend'}:
            # Censor splits, security changes, and unknown actions here rather
            # than using a retroactively dividend-adjusted price.
            crosses[r['symbol']].add(day(r['event_date']))
    by=defaultdict(list); exclusions=Counter()
    for r in raw:
        if r['source']!='eodhd_market' or r['symbol'] not in windows or not r.get('candidate_listing_id') or not r.get('observation_id'):
            exclusions['unbound_provider_bar']+=1;continue
        uid,low,high=windows[r['symbol']]
        try:c=float(r['close']);t=day(r['event_date'])
        except (TypeError,ValueError):exclusions['invalid_raw_close']+=1;continue
        if not np.isfinite(c) or c<=0 or not low<=t<high or t.weekday()>=5:
            exclusions['bad_session_or_quote']+=1;continue
        by[r['symbol']].append((t,c,r['candidate_listing_id'],r['observation_id']))
    rows=[]
    for sym,records in by.items():
        records=sorted(records)
        if len({r[2] for r in records})!=1 or len(records)!=len({r[0] for r in records}):
            exclusions['ambiguous_provider_series']+=len(records);continue
        vals=np.array([r[1] for r in records])
        times=[r[0] for r in records]
        r=np.r_[0,100*(vals[1:]/vals[:-1]-1)]
        X=np.array([[r[j],(np.sum(r[max(0,j-4):j+1])),np.std(r[max(0,j-4):j+1]),times[j].weekday()/4]
                    for j in range(len(r))],dtype='float32')
        for j in range(24,len(vals)-max(H)):
            first=j-24;last=j+max(H)
            window=times[first:last+1]
            if any(not neighbor(a,b) for a,b in zip(window,window[1:])):
                exclusions['unconfirmed_calendar_gap']+=1;continue
            if any(window[0]<e<=window[-1] for e in crosses[sym]):
                exclusions['crosses_split_or_unsupported_action']+=1;continue
            desired=np.array([100*(vals[j+h]/vals[j]-1) for h in H],dtype='float32')
            rows.append((times[j].toordinal(),times[last].toordinal(),sym,X[j-19:j+1],desired))
    if not rows:raise ValueError('no EODHD rows passed scope')
    rows.sort(key=lambda z:(z[0],z[2]))
    asofs=np.array([a[0] for a in rows]);ends=np.array([a[1] for a in rows])
    d=sorted(set(asofs))
    v,t=d[int(.56*len(d))],d[int(.77*len(d))]
    tr=ends<v;va=(asofs>=v)&(ends<t);te=asofs>=t
    assert tr.sum()>30 and va.sum()>20 and te.sum()>20
    x=np.stack([a[3] for a in rows]);y=np.stack([a[4] for a in rows])
    stat=x[tr].reshape(-1,x.shape[-1])
    x=(x-stat.mean(0))/np.maximum(stat.std(0),.001)
    baseline=np.repeat(np.quantile(y[tr],Q,axis=0).T[None,:,:],len(y[te]),axis=0);baseline[:,:,1]=0
    baseline[:,:,0]=np.minimum(0,baseline[:,:,0]);baseline[:,:,2]=np.maximum(0,baseline[:,:,2])
    results={'zero_change':measure(baseline,y[te]),'ridge_market_only':measure(ridge(x,y,tr,te,alpha=ridge_alpha),y[te])}
    pred,gates=neural(x,y,tr,va,te,(2,2),epochs,learning_rate)
    results['tft_style_market_only']={**measure(pred,y[te]),'mean_gate_activation':gates}
    ts=[dt.date.fromordinal(int(j)).isoformat() for j in (v,t)]
    train_symbols={r[2] for i,r in enumerate(rows) if tr[i]};test_symbols={r[2] for i,r in enumerate(rows) if te[i]}
    rep={'worker':WORKER,'version':VERSION,'price_authority':'EODHD raw close','rows_archived':len(raw),
         'training_scope':'retrospective price-only diagnostic; observed bars with no unconfirmed gaps; no historical availability certification',
         'signal_confluence_tested':False,'horizons_observed_bars':H,'calendar_gap_policy':'only adjacent weekdays or Friday to Monday; exclude longer gaps and unsupported actions',
         'currency':'same provider listing retained; no cross-listing price or FX pooling',
         'train_rows':int(tr.sum()),'validation_rows':int(va.sum()),'holdout_rows':int(te.sum()),
         'train_cutoffs_unique_listing_symbols':sorted(train_symbols),'holdout_listing_symbols':sorted(test_symbols),
         'holdout_listings_seen_in_training':sorted(train_symbols&test_symbols),
         'purged_rows':len(rows)-int(tr.sum()+va.sum()+te.sum()),
         'validation_starts':ts[0],'holdout_starts':ts[1],'exclusions':dict(exclusions),'scores':results}
    output.write_text(json.dumps(rep,indent=2)+'\n')
    print(json.dumps(rep),flush=True)
    return rep

def main():
    root=Path(sys.argv[1]);benchmark(root,root/'eodhd-real-market-baseline.json')
if __name__=='__main__':main()
