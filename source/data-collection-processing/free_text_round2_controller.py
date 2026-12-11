"""Transport code and reports. The m7i runs the round-two benchmark and SQL."""
from pathlib import Path
import subprocess,sys,time
import boto3
from free_text_entity_controller import worker_connection,remote,ENV,ROOT,digest,GL,REGISTRY_SECRET

NAME='non-news-free-text-r2-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME
PREV='/home/ec2-user/semiotic-run/non-news-free-text-entities-2026-12-10'
SRC=ROOT/'free_text_entity_round2.py'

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
    OUT.mkdir(parents=True,exist_ok=True)
    phase=sys.argv[1];outputs={'prepare':['manifest.json','passage-panel.json','timestamps.csv'],
        'freeze':['freeze.json'],'infer':['inference.json'],
        'score':['README.md','metrics.json','span-audit.csv','uuid-audit.csv','mention-output.csv','timestamps.csv']}[phase]
    runtime=':/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp'
    env=[z if not z.startswith('PYTHONPATH=') else z+':'+GL+'/packages'+runtime+':'+PREV+'/registry-packages' for z in ENV]
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST],check=True);upload(s,SRC)
        if phase=='freeze':upload(s,OUT/'reviewed-spans.json')
        kw={}
        if phase=='score':
            # The restricted SQL credential exists only in the controller and worker processes.
            kw['input']=boto3.client('secretsmanager',region_name='us-east-1').get_secret_value(SecretId=REGISTRY_SECRET)['SecretString'].encode()
        remote(s,[*env,DEST+'/'+SRC.name,phase,DEST],check=True,**kw)
        for n in outputs:download(s,n)
if __name__=='__main__':main()
