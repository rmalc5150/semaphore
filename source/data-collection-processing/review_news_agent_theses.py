"""Build a deduplicated review packet for the main agent's candidate thesis."""
import argparse,csv
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from news_agent_paragraph import artifact_key
from news_isic_benchmark import read
from report_news_agent_study import lookup
from score_news_calibration import spreadsheet_value


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('reference',type=Path)
    p.add_argument('destination',type=Path)
    p.add_argument('runs',type=Path,nargs='+')
    p.add_argument('--audit',type=Path)
    a=p.parse_args()
    refs=lookup(a.reference)
    packet={}
    totals=defaultdict(set)
    expected=defaultdict(set)
    for run in a.runs:
        for row in read(run):
            variant=row['variant'];oid=row['observation_id'][4:12]; ref=refs[oid]
            if ref['names']=='-': continue
            expected[variant].add(oid)
            names=set(map(artifact_key,ref['names'].split('|')))
            allowed=set(ref['subject_passages'].split(';'))
            for record in row['result']['agents']:
                t=record['thesis']; proof=t.get('evidence',{})
                if (not t.get('text') or artifact_key(record['surface_text']) not in names or
                        proof.get('passage_id') not in allowed):
                    continue
                key=sha256(json.dumps([oid,proof['passage_id'],t['text']],ensure_ascii=False).encode()).hexdigest()[:12]
                if key not in packet:
                    packet[key]={'id':key,'article_id':oid,'variants':set(),'agent':record['surface_text'],
                        'thesis':t['text'],'reference_thesis':ref['agent_thesis'],
                        'passage':proof['passage_id'],'evidence_original':proof['quote_original']}
                packet[key]['variants'].add(variant)
                totals[variant].add(key)
    rows=sorted(packet.values(),key=lambda x:(x['article_id'],x['id']))
    if not rows:raise ValueError('no_theses_to_review')
    with a.destination.open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({k:';'.join(sorted(v)) if isinstance(v,set) else spreadsheet_value(v)
                          for k,v in r.items()} for r in rows)
    if a.audit:
        refs=lookup(a.audit)
        if not refs.keys()<=packet.keys():
            raise ValueError('reviewed_unknown_candidate')
        report={}
        for variant in sorted(totals):
            tested=totals[variant]&refs.keys()
            matches={packet[k]['article_id'] for k in tested
                     if refs[k]['faithful']=='1' and refs[k]['witness_supports_material_claim']=='1'}
            report[variant]={'reviewed_thesis_candidates':len(tested),
                             'correct_supported_agent_theses':len(matches),
                             'reviewed_agent_targets':len(expected[variant]),
                             'pending_candidates':len(totals[variant]-tested)}
        a.destination.with_suffix('.metrics.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))


if __name__=='__main__':
    main()
