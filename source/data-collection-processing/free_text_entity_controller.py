"""Move code and benchmark artefacts. All corpus preparation and scoring run on m7i."""
from pathlib import Path
import subprocess,sys
import boto3
from entity_depth_controller import worker_connection,remote,ENV,ROOT,digest
NAME='non-news-free-text-entities-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME
GL='/home/ec2-user/semiotic-run/isic-news-benchmark/independent-field-tests-dec08/gliner'
REGISTRY_SECRET='metadata-engine/semiotic-registry-reader'
def upload(s,p):
    with p.open('rb') as f:
        remote(s,['tee',DEST+'/'+p.name+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
    remote(s,['mv','--',DEST+'/'+p.name+'.part',DEST+'/'+p.name],check=True)
def download(s,n):
    rp=DEST+'/'+n
    h=remote(s,['sha256sum',rp],text=True,capture_output=True,check=True).stdout.split()[0]
    p=OUT/(n+'.part')
    with p.open('wb') as f:remote(s,['cat',rp],stdout=f,check=True)
    if digest(p)!=h:raise ValueError('checksum mismatch')
    p.replace(OUT/n)
def main():
    phase=sys.argv[1]
    outputs={'prepare':['passage-manifest.json','passage-panel.json','registry-probe.json'],
        'registry-probe':['registry-probe.json'],
        'freeze':['freeze.json'],'infer':['inference-summary.json'],
        'score':['README.md','metrics.json','span-audit.csv','uuid-audit.csv','mention-output.csv','passage-coverage.csv',
                 'registry-requests.json','registry-probe.json']}[phase]
    OUT.mkdir(parents=True,exist_ok=True)
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST],check=True)
        upload(s,ROOT/'free_text_entity_worker.py')
        if phase=='freeze':
            upload(s,OUT/'reviewed-spans.json')
        env=[z if not z.startswith('PYTHONPATH=') else z+':'+GL+'/packages:/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp:'+DEST+'/registry-packages' for z in ENV]
        if phase in {'registry-probe','score'}:
            upload(s,ROOT/'semiotic_registry_worker_session.py')
            value=boto3.client('secretsmanager',region_name='us-east-1').get_secret_value(SecretId=REGISTRY_SECRET)['SecretString']
            remote(s,[*env,DEST+'/semiotic_registry_worker_session.py',phase,DEST],
                   input=value.encode('utf-8'),check=True)
        else:
            remote(s,[*env,DEST+'/free_text_entity_worker.py',phase,DEST],check=True)
        for n in outputs:download(s,n)
if __name__=='__main__':main()
