"""Check an independent mDeBERTa reranker using the same reviewed packets and E5 options."""
import argparse
import json
from pathlib import Path
from time import monotonic

from news_agent_paragraph import grouped_paragraphs
from news_independent_fields import ref
from news_isic_benchmark import NOTES,read

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('corpus',type=Path);p.add_argument('old',type=Path);p.add_argument('notes',type=Path)
    p.add_argument('weights',type=Path)
    a=p.parse_args()
    import torch
    from transformers import AutoModelForSequenceClassification,AutoTokenizer
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    tokenizer=AutoTokenizer.from_pretrained(a.weights,local_files_only=True)
    model=AutoModelForSequenceClassification.from_pretrained(a.weights,local_files_only=True).eval()
    entail=next(i for i,name in model.config.id2label.items() if name.casefold()=='entailment')
    notes=json.loads(a.notes.read_text())
    old={x['id']:x for x in read(a.old)}
    for d in read(a.corpus):
        start=monotonic()
        k=ref(d); x=old[k]
        if x['artifact_sha256']!=d['artifact_sha256']:raise ValueError('article_changed')
        pp,_=grouped_paragraphs(d)
        oracle=x['oracle']
        options=oracle['hybrid_top5']
        evidence=' '.join(pp[i]['text'] for i in oracle['packet'])
        premise=d['title']+'\n'+evidence
        hyp=[f"The economic activity central to this report is {notes[g]['title']}. {NOTES.get(g,'')}" for g in options]
        inputs=tokenizer([premise]*len(hyp),hyp,padding=True,truncation='only_first',max_length=384,return_tensors='pt')
        with torch.inference_mode():
            scores=model(**inputs).logits.softmax(dim=1)[:,entail].tolist()
        chosen=sorted(zip(options,scores,strict=True),key=lambda v:(-v[1],v[0]))
        print(json.dumps({'id':k,'artifact_sha256':d['artifact_sha256'],'options':options,
              'ranked':[(c,round(s,6)) for c,s in chosen],
              'model':'mDeBERTa-v3-base-mnli-xnli','seconds':round(monotonic()-start,3)}),flush=True)
if __name__=='__main__':main()
