"""Isolated target-conditioned NLI tone comparator on original-language text."""
import argparse
import json
from pathlib import Path
from time import monotonic

LABELS=('neutral','positive','negative','mixed')
def hypotheses(target):
    return [
        f"The wording about {target} is matter-of-fact, with no praise and no criticism.",
        f"The speaker approves of, praises, or expresses confidence in {target}.",
        f"The speaker criticizes or expresses disapproval of {target}.",
        f"The speaker both praises and criticizes {target}, explicitly expressing both attitudes.",
    ]
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('oracle','controls','model'):p.add_argument(k,type=Path)
    a=p.parse_args()
    import torch
    from transformers import AutoModelForSequenceClassification,AutoTokenizer
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    model=AutoModelForSequenceClassification.from_pretrained(a.model,local_files_only=True).eval()
    tokenizer=AutoTokenizer.from_pretrained(a.model,local_files_only=True)
    en=next(i for i,n in model.config.id2label.items() if n.casefold()=='entailment')
    packet=json.loads(a.oracle.read_text())
    cases=[{'id':f'{key}:T{i+1}','panel':'publisher',**r} for key,entry in packet.items()
           for i,r in enumerate(entry.get('tone',[]))]
    cases.extend({'id':f'control:T{i+1}','panel':'synthetic',**x}
                 for i,x in enumerate(json.loads(a.controls.read_text())))
    for r in cases:
        start=monotonic()
        body=r['claim']
        hypotheses_=hypotheses(r['target'])
        text=tokenizer([body]*4,hypotheses_,max_length=300,padding=True,truncation='only_first',return_tensors='pt')
        with torch.inference_mode():vals=model(**text).logits.softmax(-1)[:,en].tolist()
        options=sorted(zip(LABELS,vals,strict=True),key=lambda x:-x[1])
        picked,p=options[0]
        decision=picked if p>=.40 and p-options[1][1]>=.05 else 'uncertain'
        print(json.dumps({'id':r['id'],'panel':r['panel'],'label':picked,'selective':decision,
                          'scores':dict(options),'seconds':round(monotonic()-start,3)}),flush=True)
if __name__=='__main__':main()
