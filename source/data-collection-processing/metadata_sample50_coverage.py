"""Find explicit geographic and sample scope in existing evidence-linked sandbox passages."""
import argparse
import gzip
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from metadata_profile_runner import stable
from semiotic_specialists import Geography

VERSION='sample50-explicit-scope@1.0.0'
SAMPLE_PREFIX=re.compile(r'\b(?:study|trial|survey|cohort|registry|we)\s+(?:included|enrolled|recruited|surveyed)\s+(?:a total of\s+)?$',re.I)
PUBLISHERS={
    'usgs_earthquakes':('U.S. Geological Survey','US','usgs.gov','https://www.usgs.gov/'),
    'usgs_minerals':('U.S. Geological Survey','US','usgs.gov','https://www.usgs.gov/'),
    'eia_battery_generators':('U.S. Energy Information Administration','US','eia.gov','https://www.eia.gov/'),
    'fred_alfred_series_and_vintages':('Federal Reserve Bank of St. Louis','US','stlouisfed.org','https://fred.stlouisfed.org/'),
    'nist_robotics_documents':('National Institute of Standards and Technology','US','nist.gov','https://www.nist.gov/'),
    'nist_robotics_methods':('National Institute of Standards and Technology','US','nist.gov','https://www.nist.gov/'),
    'japan_pmda':('Pharmaceuticals and Medical Devices Agency','JP','pmda.go.jp','https://www.pmda.go.jp/english/'),
}


def coverage(obs, geo):
    record=obs.get('record_output') or {}
    wanted=[k for k in ('geographic_coverage','population_coverage') if not record.get(k)]
    if obs['status']!='processed_partial':
        return None
    evidence={e['evidence_id']:e for e in record.get('evidence',[])}
    values={k:[] for k in wanted}
    anchors={}
    source=obs.get('source_key')
    extra={}
    if publisher:=PUBLISHERS.get(source):
        name,country,allowed,reference=publisher
        host=urlsplit(record.get('source_url') or '').hostname or ''
        if host==allowed or host.endswith('.'+allowed):
            artifact=record['artifacts'][0]['artifact_id']
            native={'basis':'curated_sandbox_publisher_identity','reference':reference,'host':host}
            eid=stable('evidence',artifact,'verified_source_profile',native)
            anchors[eid]=dict(artifact_id=artifact,evidence_id=eid,locator_type='verified_source_profile',locator=native)
            if not record.get('publisher_name'):
                extra['publisher_name']=(name,[eid])
            if not record.get('publisher_geography'):
                extra['publisher_geography']=(dict(country_code=country,region_code=None,
                    basis='curated_sandbox_publisher_identity',evidence_id=eid),[eid])
    if source=='usgs_earthquakes' and 'geographic_coverage' in wanted:
        native=next((x for x in record.get('field_records',[]) if x['field_path']=='geospatial.geometry_ref'
                     and x.get('value') and x.get('evidence_ids')),None)
        if native and native['evidence_ids'][0] in evidence:
            values['geographic_coverage'].append(dict(role='event_location',name=None,
                country_code=None,region_code=None,resolver_id=None,geometry_ref=native['value'],
                evidence_id=native['evidence_ids'][0]))
    for segment in record.get('english_segments',[]):
        if segment.get('method')!='original_english' or segment.get('source_language')!='en':
            continue
        text=segment['text']
        ev=evidence.get(segment['evidence_id'])
        if not ev:
            continue
        orig=ev['locator']
        offset=orig.get('extracted_char_start')
        end=orig.get('extracted_char_end')
        if not isinstance(offset,int) or not isinstance(end,int) or end-offset!=len(text):
            continue
        for c in geo.extract([{'page':1,'text':text}]):
            field=c['field']
            if field not in values:
                continue
            loc=c['locator']
            start,end=loc['start'],loc['end']
            if field=='population_coverage':
                prefix=SAMPLE_PREFIX.search(text[max(0,start-75):start])
                if not prefix:
                    continue
                value={'role':'study_participants','label':loc['quote'],'inclusion_criteria':None,'exclusion_criteria':None,
                       'sample_size':None,'denominator':None}
                start-=len(prefix[0])
            else:
                value={'role':'study_area','name':c['value']['name'],'country_code':c['value']['country'],
                       'region_code':None,'resolver_id':c['value']['geonames_id'],'geometry_ref':None}
            native={**orig,'extracted_char_start':offset+start,'extracted_char_end':offset+end}
            eid=stable('evidence',ev['artifact_id'],ev['locator_type'],native)
            anchors[eid]={**ev,'evidence_id':eid,'locator':native}
            value['evidence_id']=eid
            if value not in values[field]:
                values[field].append(value)
    values={k:v for k,v in values.items() if v}
    if values or extra:
        records=[dict(observation_id=obs['observation_id'],field_path=k,value=v,status='deterministically_derived',
                      method=VERSION,method_version=VERSION,reason_code=None,
                      evidence_ids=[x['evidence_id'] for x in v]) for k,v in values.items()]
        records.extend(dict(observation_id=obs['observation_id'],field_path=k,value=v[0],status='deterministically_derived',
                            method='sample50-publisher-allowlist',method_version=VERSION,reason_code=None,
                            evidence_ids=v[1]) for k,v in extra.items())
        return dict(catalog_id=obs['catalog_id'],observation_id=obs['observation_id'],
                    observation_version_id=record['observation_version_id'],field_records=records,
                    evidence=list(anchors.values()))
    return None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--assets',required=True,type=Path)
    p.add_argument('runs',nargs='+',type=Path)
    a=p.parse_args()
    geo=Geography(a.assets)
    for run in a.runs:
        for path in sorted(run.glob('*/rows.jsonl.gz')):
            with gzip.open(path,'rt',encoding='utf-8') as stream:
                for row in map(json.loads,stream):
                    if result:=coverage(row,geo):
                        print(json.dumps(result,ensure_ascii=False,allow_nan=False))


if __name__=='__main__':
    main()
