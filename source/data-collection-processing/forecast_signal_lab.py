"""m7i neural signal fusion scaffold. Synthetic architecture smoke, not a price backtest."""
from datetime import datetime
from pathlib import Path
import json,random,sys
from math import sin
import numpy as np
import torch
from torch import nn
RUN='forecast-30000-2026-12-11'
WORKER='i-0bc32e0dd5683f801'
H=(1,5,20)
Q=(.1,.5,.9)
VERSION='factor-fusion-tft-style-smoke@1.0.0'

class FactorGate(nn.Module):
    def __init__(self,widths,d):
        super().__init__()
        self.widths=widths
        self.encoders=nn.ModuleList(nn.Sequential(nn.Linear(w,d),nn.LayerNorm(d),nn.ELU()) for w in widths)
        self.gates=nn.Sequential(nn.Linear(sum(widths),d),nn.ELU(),nn.Linear(d,len(widths)))
        self.residual=nn.Linear(sum(widths),d)
        self.interaction_gate=nn.Sequential(nn.Linear(sum(widths),d),nn.Sigmoid())
    def forward(self,x):
        factors=torch.stack([mod(y) for mod,y in zip(self.encoders,torch.split(x,self.widths,dim=-1))],dim=-2)
        gates=torch.softmax(self.gates(x),dim=-1)
        fused=(factors*gates.unsqueeze(-1)).sum(dim=-2)
        return fused+self.residual(x)*self.interaction_gate(x),gates

class TemporalPrototype(nn.Module):
    def __init__(self,widths,d=20):
        super().__init__()
        self.factor=FactorGate(widths,d)
        self.memory=nn.LSTM(d,d,batch_first=True)
        self.temporal=nn.MultiheadAttention(d,2,batch_first=True)
        self.mix=nn.Sequential(nn.Linear(2*d,d),nn.Sigmoid())
        self.emb=nn.Embedding(len(H),d)
        self.range=nn.Sequential(nn.Linear(2*d,d),nn.ELU(),nn.Linear(d,3))
    def forward(self,x):
        z,w=self.factor(x)
        z,_=self.memory(z)
        last=z[:,-1:]
        context,_=self.temporal(last,z,z,need_weights=False)
        last=last[:,0];ctx=context[:,0]
        g=self.mix(torch.cat((last,ctx),-1))
        h=g*ctx+(1-g)*last
        pred=self.range(torch.cat((h[:,None,:].expand(-1,len(H),-1),self.emb.weight[None,:,:].expand(len(h),-1,-1)),-1))
        q=torch.stack((pred[:,:,0]-nn.functional.softplus(pred[:,:,1]),pred[:,:,0],
                       pred[:,:,0]+nn.functional.softplus(pred[:,:,2])),-1)
        return q,w[:,-1]

def seed(n=492):
    np.random.seed(n);torch.manual_seed(n);random.seed(n)
def make_panel():
    # Synchronous fake factors only. Actual model input must be sourced by
    # listing ID, observation cutoff, evidence clock, and assertion vintage.
    rng=np.random.default_rng(5)
    samples=[]
    for j in range(16):
        n=390
        X=rng.normal(size=(n,8)).astype('float32')
        X[:,4]=(X[:,4]>.65).astype('float32')
        X[:,7]=np.arange(n)%5/5
        d=.18*X[:,0]+1.4*X[:,4]*np.tanh(X[:,5])+.4*X[:,4]*X[:,6]+rng.normal(0,.5,n)
        closes=100*np.exp(np.cumsum(np.roll(d,1))/100)
        for i in range(19,n-max(H)):
            x=X[i-19:i+1]
            y=np.array([100*(closes[i+h]/closes[i]-1) for h in H],dtype='float32')
            samples.append((i,x,y))
    days=np.array([r[0] for r in samples])
    data=np.stack([r[1] for r in samples])
    y=np.stack([r[2] for r in samples])
    tr=days+max(H)<238;va=(days>=238)&(days+max(H)<310);te=days>=310
    assert days[tr].max()+max(H)<days[va].min() and days[va].max()+max(H)<days[te].min()
    assert not (tr&va).any() and not (tr&te).any() and not (va&te).any()
    flat=data[tr].reshape(-1,data.shape[-1])
    return days,(data-flat.mean(0))/np.maximum(flat.std(0),1e-5),y,(tr,va,te)

def pin(x,y):
    d=y.unsqueeze(-1)-x
    q=torch.tensor(Q,dtype=x.dtype,device=x.device)
    return torch.maximum(q*d,(q-1)*d).mean()

def measure(q,y):
    base=q[:,:,1]
    return {'mae_by_horizon':dict(zip(map(str,H),map(float,np.mean(np.abs(base-y),axis=0)))),
            'pinball':float(pin(torch.from_numpy(q),torch.from_numpy(y))),
            'interval_coverage':float(np.mean((q[:,:,0]<=y)&(y<=q[:,:,2])))}

def ridge(x,y,tr,te,alpha=3):
    a=np.concatenate((x[:,-1],x.mean(axis=1),np.ones((len(x),1))),axis=1)
    w=np.linalg.solve(a[tr].T@a[tr]+np.eye(a.shape[1])*alpha,a[tr].T@y[tr])
    pred=a[te]@w
    err=y[tr]-a[tr]@w
    return np.stack([pred+np.quantile(err,k,axis=0) for k in Q],axis=-1)

def neural(x,y,tr,va,te,widths,epochs=6,learning_rate=.003):
    seed(198)
    x=torch.tensor(x);y=torch.tensor(y)
    m=TemporalPrototype(widths)
    opts=torch.optim.AdamW(m.parameters(),lr=learning_rate)
    inds=np.flatnonzero(tr);best=float('inf');stage=None
    for e in range(epochs):
        m.train()
        for b in np.array_split(np.random.permutation(inds),max(1,len(inds)//64)):
            opts.zero_grad()
            z,_=m(x[b]); loss=pin(z,y[b])
            loss.backward();torch.nn.utils.clip_grad_norm_(m.parameters(),2.0);opts.step()
        m.eval()
        with torch.no_grad():
            z,_=m(x[va]);v=float(pin(z,y[va]))
            if v<best:best=v;stage={k:w.detach().clone() for k,w in m.state_dict().items()}
    m.load_state_dict(stage);m.eval()
    with torch.no_grad():q,w=m(x[te])
    q=q.numpy()
    assert np.all(np.diff(q,axis=-1)>=0)
    return q,list(map(float,w.mean(0)))

def benchmark(output,epochs=6,learning_rate=.003,ridge_alpha=3):
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()!=WORKER:raise SystemExit('wrong worker')
    torch.set_num_threads(2);seed(219)
    days,x,y,(tr,va,te)=make_panel()
    n0=np.zeros_like(y[te])
    zero=np.stack([n0+np.quantile(y[tr],min(v,.9),axis=0) if v!=.5 else n0 for v in Q],axis=-1)
    methods={'zero_change':measure(zero,y[te]),'ridge_market':measure(ridge(x[:,:,:4],y,tr,te,alpha=ridge_alpha),y[te]),
             'ridge_all_signals':measure(ridge(x,y,tr,te,alpha=ridge_alpha),y[te])}
    for label,ws,s in [('tft_style_market',(2,2),4),('tft_style_all_signals',(2,2,2,2),8)]:
        q,g=neural(x[:,:,:s],y,tr,va,te,ws,epochs,learning_rate);methods[label]={**measure(q,y[te]),'mean_gate_activation':g}
    summary={'worker':WORKER,'version':VERSION,'training_data':'synthetic only','price_forecast_performance_claim':False,
             'horizons_trading_sessions':H,'quantiles':Q,'test_rows':int(te.sum()),'train_rows':int(tr.sum()),
             'validation_rows':int(va.sum()),'same_holdout':True,'purged_horizons':True,'methods':methods}
    output.write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps({'synthetic_methods_completed':list(methods),'same_holdout_test_rows':int(te.sum()),'worker':WORKER}),flush=True)
    return summary

def main():
    benchmark(Path(sys.argv[1]))
if __name__=='__main__':main()
