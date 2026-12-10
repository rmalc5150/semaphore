"""Analyze language, tone-label imbalance, and model coverage for a frozen split."""
import argparse
from collections import Counter
import json
from pathlib import Path

from news_isic_benchmark import read
from report_news_agent_study import lookup,subject_grade


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    p.add_argument('split',choices=['development','holdout'])
    a=p.parse_args()
    root=a.folder; cohort=a.split
    ref=lookup(root/'agent-reference.tsv')
    results={}
    for f in sorted(root.glob(cohort+'-agent-[123]-*.jsonl')):
        rows=read(f)
        counters=Counter()
        labels=Counter()
        for r in rows:
            key=r['observation_id'][4:12]; d=r['result']
            out=subject_grade(d,ref[key])
            counters['reviewed_target_count']+=out['target_present']
            label=set(ref[key]['tone'].split('|'))
            if out['target_present'] and 'neutral' not in label and 'uncertain' not in label:
                counters['nonneutral_reference_count']+=1
                counters['nonneutral_reference_agreement']+=out['tone_match']
            if out['target_grounded']:
                counters['always_neutral_with_same_subject_coverage']+= 'neutral' in label
            lang=d['language']
            counters[f'{lang}_reviewed_subjects']+=out['target_present']
            counters[f'{lang}_grounded_subjects']+=out['target_grounded']
            counters[f'{lang}_reviewed_central_thesis_candidates']+=out['target_thesis_candidate']
            for x in d['agents']:
                labels[x['tone']['label']]+=1
        results[rows[0]['variant']]={**counters,'all_subject_tone_labels':dict(labels)}
    out=root/(cohort+'-agent-diagnostics.json')
    out.write_text(json.dumps(results,indent=2)+'\n')
    print(json.dumps(results,indent=2))


if __name__=='__main__':
    main()
