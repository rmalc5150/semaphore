"""Audit a strict paragraph activity gate against frozen reviewed originals."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from news_agent_paragraph import grouped_paragraphs
from news_isic_benchmark import read
from score_news_calibration import spreadsheet_value


def indexed(rows, key):
    data = {}
    for row in rows:
        k = key(row)
        if k in data:
            raise ValueError(f'duplicate_review_key:{k}')
        data[k] = row
    return data


def audit(corpus, feature_rows, sample, references):
    by_short = lambda row: row['observation_id'][4:12]
    originals = indexed(corpus, by_short)
    features = indexed(feature_rows, by_short)
    review_key = lambda row: (row['id'], int(row['paragraph']))
    labels = indexed(references, review_key)
    witnesses = indexed(sample, review_key)
    if labels.keys() != witnesses.keys() or originals.keys() != features.keys():
        raise ValueError('review_or_feature_coverage_mismatch')

    parsed = {}
    counts, windows, decisions = Counter(), Counter(), Counter()
    for oid, article in originals.items():
        f = features[oid]
        if f['artifact_sha256'] != article['artifact_sha256'] or f['observation_id'] != article['observation_id']:
            raise ValueError('review_artifact_mismatch')
        window_counts = Counter(w['status'] for w in f['window_audit'])
        windows.update(window_counts)
        passages, groups = grouped_paragraphs(article)
        by_paragraph = indexed(f['paragraphs'], lambda row: row['paragraph'])
        if by_paragraph.keys() != groups.keys():
            raise ValueError('paragraph_coverage_mismatch')
        for n, row in by_paragraph.items():
            acts = row['activity_gate']
            if not acts or acts != f['gates'][str(n)]:
                raise ValueError('missing_paragraph_gate_audit')
            accepted = set()
            for a in acts:
                p = a['passage_id']
                if p and passages[p]['paragraph'] != n:
                    raise ValueError('activity_evidence_outside_paragraph')
                if a['status'] == 'substantive_action':
                    accepted.add(p)
            if row['activity_admitted'] != bool(accepted):
                raise ValueError('admission_not_supported_by_activity_gate')
            if accepted and (None in accepted or not {x['passage_id'] for x in row['all_scores']} <= accepted):
                raise ValueError('nonactivity_evidence_in_isic_scores')
            counts['paragraphs'] += 1
            counts['admitted'] += bool(accepted)
            has_errors = any(a['status'] in ('gate_unavailable','gate_output_not_valid') for a in acts)
            counts['paragraphs_with_gate_errors'] += has_errors
            counts['paragraphs_with_all_gate_decisions_missing'] += all(
                a['status'] in ('gate_unavailable','gate_output_not_valid') for a in acts)
            decisions.update(set(a['status'] for a in acts))
            if (oid, n) not in labels:
                continue
            sample_row = witnesses[oid,n]
            raw = next(p for p in article['paragraphs'] if p['id'] == n)
            if sample_row['text'] != raw['text'] or sample_row['title'] != article['title']:
                raise ValueError('annotation_not_on_frozen_paragraph')
            annotation = labels[oid,n]
            expected = {'0':False,'1':True}[annotation['eligible']]
            parsed[oid,n] = {**sample_row,'eligible_by_review':expected,'admitted':bool(accepted),
                'match':expected == bool(accepted),'review_notes':annotation['note'],
                'activity_decisions':json.dumps(acts,ensure_ascii=False),
                'model_witness':'\n'.join(passages[k]['text'] for k in sorted(accepted))}
    if parsed.keys() != labels.keys():
        raise ValueError('unscored_review_paragraph')
    rows = [parsed[key] for key in labels]
    summary = Counter()
    matrix = {(True,True):'tp',(True,False):'fn',(False,True):'fp',(False,False):'tn'}
    for row in rows:
        summary[matrix[row['eligible_by_review'],row['admitted']]] += 1
    return rows, {'articles':len(originals),'full_scope':dict(counts),'statuses_by_paragraph':dict(decisions),
                  'windows':dict(windows),'review_sample':{'paragraphs':len(rows),
                      **{x:summary[x] for x in ('tp','fn','fp','tn')}}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('corpus','features','sample','references','destination'):
        p.add_argument(name,type=Path)
    a = p.parse_args()
    with a.references.open(encoding='utf-8',newline='') as f:
        rows, metrics = audit(read(a.corpus),read(a.features),read(a.sample),
                              csv.DictReader(f,delimiter='\t'))
    with a.destination.open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({k:spreadsheet_value(v) for k,v in row.items()} for row in rows)
    a.destination.with_suffix('.metrics.json').write_text(json.dumps(metrics,indent=2)+'\n')
    print(json.dumps(metrics,indent=2))


if __name__ == '__main__':
    main()
