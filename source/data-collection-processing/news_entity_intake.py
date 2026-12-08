"""Persist source-grounded entity hypotheses in the sandbox entity intake store."""
import gzip
import json
from pathlib import Path
import re
import sqlite3
from unicodedata import normalize
from uuid import UUID

SCHEMA = """
CREATE TABLE IF NOT EXISTS entity_mention_intake (
 mention_id TEXT PRIMARY KEY, observation_id TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
 artifact_uri TEXT, evidence_id TEXT NOT NULL, locator_json TEXT NOT NULL, passage_id TEXT NOT NULL,
 name_original TEXT NOT NULL, name_normalized TEXT NOT NULL, entity_type TEXT NOT NULL,
 entity_subtype TEXT, model_method TEXT NOT NULL, resolution_state TEXT NOT NULL,
 resolved_entity_uuid TEXT, available_at TEXT,
 CHECK ((resolution_state='needs_resolution' AND resolved_entity_uuid IS NULL)
     OR (resolution_state='linked_to_verified_entity' AND resolved_entity_uuid IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS entity_mention_intake_by_observation ON entity_mention_intake(observation_id);
"""
COLUMNS=('mention_id','observation_id','artifact_sha256','artifact_uri','evidence_id','locator_json','passage_id',
         'name_original','name_normalized','entity_type','entity_subtype','model_method','resolution_state',
         'resolved_entity_uuid','available_at')
TYPE_NAMES={'person','organization','product','place','facility','project','study','financial_listing'}


def normal_name(value):
    return ' '.join(normalize('NFKC',value).casefold().split())


def location_key(evidence):
    pos=evidence.get('locator') or {}
    return evidence.get('artifact_id'),pos.get('path'),pos.get('extracted_char_start'),pos.get('extracted_char_end')


def resolution_for_occurrence(out, evidence_by_id):
    known={}
    mentions={m['mention_id']:m for m in out.get('entity_mentions',[])}
    for link in out.get('entity_links',[]):
        if link.get('registry_status')!='verified' or (mention:=mentions.get(link.get('mention_id'))) is None:
            continue
        evidence=evidence_by_id.get(mention.get('evidence_id'))
        if not evidence or not mention.get('surface_text'):
            continue
        site=location_key(evidence)
        if not all(v is not None for v in site):
            continue
        try:
            uid=str(UUID(link['entity_id'].removeprefix('ent_').removeprefix('per_')))
        except (ValueError,TypeError,KeyError,AttributeError):
            continue
        key=(*site,mention['entity_type'],normal_name(mention['surface_text']))
        known.setdefault(key,set()).add(uid)
    return known


def candidate_rows(result):
    if result.get('status')!='processed_partial':
        return
    out=result.get('record_output') or {}
    if out.get('publication',{}).get('status')!='not_published':
        raise ValueError('entity_intake_requires_sandbox_output')
    mentions=out.get('entity_model_mentions') or []
    if not mentions:
        return
    method=next(f for f in out['field_records'] if f['field_path']=='entity_model_mentions')
    if method['status']!='model_candidate':
        raise ValueError('invalid_entity_field_status')
    admitted_evidence=set(method['evidence_ids'])
    evidence={e['evidence_id']:e for e in out['evidence']}
    artifacts={a['artifact_id']:a for a in out['artifacts']}
    known=resolution_for_occurrence(out,evidence)
    for m in mentions:
        eid=m['evidence_id']
        if eid not in admitted_evidence:
            raise ValueError('entity_mention_outside_field_evidence')
        proof=evidence[eid]
        art=artifacts[proof['artifact_id']]
        digest=art['sha256']
        path=proof['locator']
        source_name=m['surface_text']
        start,end=path['extracted_char_start'],path['extracted_char_end']
        if (art.get('completeness_status')!='original_attested' or not re.fullmatch('[0-9a-f]{64}',digest)
                or not path.get('path') or start<0 or end-start!=len(source_name)
                or m['entity_type'] not in TYPE_NAMES or not re.fullmatch(r'P[1-9]\d*-S[1-9]\d*',m['passage_id'])):
            raise ValueError('invalid_entity_intake_evidence')
        key=(*location_key(proof),m['entity_type'],normal_name(source_name))
        matches=known.get(key,set())
        uid=next(iter(matches)) if len(matches)==1 else None
        provenance=method['method']
        if m.get('mention_source') in {'semiotic_inventory','isic_focal_gap'}:
            provenance+='/'+m['mention_source']
        yield (m['mention_id'],out['observation_id'],digest,art.get('uri'),eid,
               json.dumps(path,sort_keys=True,ensure_ascii=False),m['passage_id'],source_name,
               key[-1],m['entity_type'],m.get('entity_subtype'),provenance,
               'linked_to_verified_entity' if uid else 'needs_resolution',uid,out.get('available_at'))


def save_candidates(database, results):
    p=Path(database)
    p.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(p,timeout=20) as db:
        db.executescript(SCHEMA)
        db.execute('BEGIN IMMEDIATE')
        for result in results:
            for row in candidate_rows(result):
                old=db.execute('SELECT '+','.join(COLUMNS)+' FROM entity_mention_intake WHERE mention_id=?',(row[0],)).fetchone()
                if old is None:
                    db.execute('INSERT INTO entity_mention_intake ('+','.join(COLUMNS)+') VALUES ('
                               +','.join('?' for _ in COLUMNS)+')',row)
                elif (old[:11]!=row[:11] or (old[13] and row[13] and old[13]!=row[13])):
                    raise ValueError('entity_intake_identity_collision')
                elif row[13] and not old[13]:
                    db.execute('UPDATE entity_mention_intake SET resolution_state=?,resolved_entity_uuid=? WHERE mention_id=?',
                               (row[12],row[13],row[0]))
        return dict(db.execute('SELECT resolution_state,count(*) FROM entity_mention_intake GROUP BY resolution_state'))


def candidates_from_files(paths):
    for path in paths:
        with gzip.open(path,'rt',encoding='utf-8') as stream:
            for line in stream:
                yield json.loads(line)
