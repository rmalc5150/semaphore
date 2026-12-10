"""Verify that accepted anchors reconstruct from the frozen original extraction."""
import argparse
from pathlib import Path

from news_isic_benchmark import numbered_passages,read


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('corpus',type=Path)
    p.add_argument('runs',type=Path,nargs='+')
    a=p.parse_args()
    originals={r['observation_id']:r for r in read(a.corpus)}
    count=0
    for file in a.runs:
        for r in read(file):
            article=originals[r['observation_id']]
            if article['artifact_sha256']!=r['artifact_sha256']:
                raise ValueError('article_hash_mismatch')
            passages=numbered_passages(article)
            res=r['result']
            if r['track']=='agent':
                proof=[e['evidence'] for e in res['entity_candidates']]
                for x in res['agents']:
                    proof.extend(x.get(k) for k in ('evidence','subject_span') if x.get(k))
                    proof.extend(x[k]['evidence'] for k in ('tone','thesis') if x[k].get('evidence'))
                for v in proof:
                    src=passages[v['passage_id']]
                    loc=v['locator']; raw=src['locator']
                    s=loc['extracted_char_start']-raw['extracted_char_start']
                    e=loc['extracted_char_end']-raw['extracted_char_start']
                    if (raw.get('path')!=loc.get('path') or not 0<=s<e<=len(src['text']) or
                            src['text'][s:e]!=v['quote_original'] or v['artifact_sha256']!=article['artifact_sha256']):
                        raise ValueError('actor_evidence_does_not_reconstruct')
                    count+=1
            elif r['track']=='isic':
                seen=set()
                for x in res['paragraph_votes']:
                    paragraph=x['paragraph']
                    if paragraph in seen:raise ValueError('more_than_one_vote_per_paragraph')
                    seen.add(paragraph)
                    for k in x['shortlist']:
                        if passages[k['passage_id']]['paragraph']!=paragraph:
                            raise ValueError('evidence_points_to_a_different_paragraph')
                        count+=1
    print('Checked',count,'evidence pointers without a mismatch')


if __name__=='__main__':
    main()
