"""Verify and compare the quote-vs-passage ISIC replay on the same reviewed articles."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from news_isic_benchmark import EXPECTED_WEIGHT_SHA, QUOTE_VERSION, VERSION, numbered_passages, read
from report_metadata_sample50 import csv_cell


def indexed(rows):
    result = {row['observation_id']: row for row in rows}
    if len(result) != len(rows):
        raise ValueError('duplicate_observation_id')
    return result


def is_match(run, review, *, scope=False):
    if not review['review_section']:
        return run['model_status'] == 'abstained'
    return (run['model_status'] == 'anchored_candidate'
            and run.get('candidate_section') == review['review_section']
            and (not scope or run.get('candidate_scope') == review['review_scope']))


def stats(items):
    result = {'reviewed_cases': len(items)}
    for key, index in [('quote',0), ('numbered',1)]:
        states = Counter(case[index]['model_status'] for case in items)
        result[key] = {
            'anchored_candidates': states['anchored_candidate'], 'abstentions': states['abstained'],
            'rejected_or_not_run':len(items)-states['anchored_candidate']-states['abstained'],
            'section_or_abstention_matches':sum(is_match(case[index],case[2]) for case in items),
            'section_and_scope_or_abstention_matches':sum(is_match(case[index],case[2],scope=True) for case in items),
            'matches_among_anchored_candidates':sum(case[index]['model_status']=='anchored_candidate' and
                                                    is_match(case[index],case[2]) for case in items),
            'candidates_on_expected_abstentions':sum(case[2]['review_scope']=='abstain' and
                                                     case[index]['model_status']=='anchored_candidate' for case in items),
            'median_seconds':round(median(case[index]['seconds'] for case in items),3),
        }
    result['paired_improved'] = sum(not is_match(q,r) and is_match(p,r) for q,p,r in items)
    result['paired_worsened'] = sum(is_match(q,r) and not is_match(p,r) for q,p,r in items)
    result['previous_rejections_with_numbered_candidates'] = sum(
        q['model_status']=='rejected_or_failed' and p['model_status']=='anchored_candidate' for q,p,_ in items)
    result['previous_rejections_with_numbered_matches'] = sum(
        q['model_status']=='rejected_or_failed' and is_match(p,r) for q,p,r in items)
    return result


def report(folder):
    manifest = json.loads((folder/'frozen-inputs.json').read_text())
    corpus_file, review_file = (folder/name for name in ('verified-article-review.jsonl','reviewed-reference.csv'))
    for path, key in ((corpus_file,'paired_corpus_sha256'), (review_file,'paired_review_sha256')):
        if sha256(path.read_bytes()).hexdigest() != manifest[key]:
            raise ValueError('paired_input_checksum_mismatch')
    corpus = indexed(read(corpus_file))
    old = indexed(read(folder/'quote-candidates.jsonl'))
    new = indexed(read(folder/'worker-candidates.jsonl'))
    with review_file.open(encoding='utf-8',newline='') as f:
        review = indexed(list(csv.DictReader(f)))
    if not set(corpus)==set(old)==set(new)==set(review):
        raise ValueError('paired_set_mismatch')
    items = []
    table = []
    for oid, ref in review.items():
        q, p, original = old[oid], new[oid], corpus[oid]
        if (q['method']!=QUOTE_VERSION or p['method']!=VERSION or
                q['model']!=p['model'] or q['taxonomy_sha256']!=p['taxonomy_sha256'] or
                q['artifact_sha256']!=p['artifact_sha256'] or p['artifact_sha256']!=original['artifact_sha256'] or
                q['model_weights_sha256']!=EXPECTED_WEIGHT_SHA or p['model_weights_sha256']!=EXPECTED_WEIGHT_SHA or
                q['paragraphs_submitted']!=len(original['paragraphs']) or
                p['paragraphs_submitted']!=len(original['paragraphs'])):
            raise ValueError(f'replay_not_comparable:{oid}')
        evidence = p.get('evidence') or {}
        candidates = numbered_passages(original)
        if p.get('passages_submitted') != len(candidates):
            raise ValueError(f'incomplete_numbered_passages:{oid}')
        if p['model_status']=='anchored_candidate':
            source = candidates[evidence['passage_id']]
            if (source['text']!=evidence['quote_original'] or source['locator']!=evidence['locator']
                    or source['paragraph']!=evidence['paragraph']
                    or evidence['artifact_sha256']!=original['artifact_sha256']):
                raise ValueError(f'non_reproducible_evidence:{oid}')
        ref_text = original['paragraphs'][int(ref['review_paragraph'])-1]['text']
        if ref_text.count(ref['review_quote']) != 1:
            raise ValueError(f'review_span_no_longer_reproducible:{oid}')
        items.append((q,p,ref))
        table.append({
            'cohort':ref['cohort'], 'observation_id':oid, 'headline':original['title'], 'publisher_url':original['url'],
            'review_section':ref['review_section'], 'review_scope':ref['review_scope'], 'review_difficulty':ref['difficulty'],
            'review_note':ref['review_note'], 'review_quote':ref['review_quote'],
            'old_status':q['model_status'], 'old_section':q.get('candidate_section'),
            'old_scope':q.get('candidate_scope'), 'old_activity':q.get('candidate_activity'),
            'old_reason':q.get('model_reason'), 'old_quote':(q.get('evidence') or {}).get('quote_original'),
            'old_match':is_match(q,ref), 'numbered_status':p['model_status'],
            'numbered_section':p.get('candidate_section'), 'numbered_scope':p.get('candidate_scope'),
            'numbered_activity':p.get('candidate_activity'), 'numbered_reason':p.get('model_reason'),
            'numbered_match':is_match(p,ref), 'numbered_match_including_scope':is_match(p,ref,scope=True),
            'passage_id':evidence.get('passage_id'), 'original_text_from_passage':evidence.get('quote_original'),
            'original_html_path':(evidence.get('locator') or {}).get('path'),
            'artifact_sha256':p['artifact_sha256'], 'numbered_seconds':p['seconds'],
        })
    with (folder/'paired-comparison.csv').open('w',encoding='utf-8',newline='') as f:
        writer = csv.DictWriter(f,fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows({k:csv_cell(v) for k,v in row.items()} for row in table)
    summary = {'all_reviewed':stats(items)}
    for split in ('original','unseen'):
        summary[split] = stats([item for item in items if item[2]['cohort']==split])
    summary['clear_only'] = stats([item for item in items if item[2]['difficulty']=='clear'])
    (folder/'paired-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder',type=Path)
    report(p.parse_args().folder)
