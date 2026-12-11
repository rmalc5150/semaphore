"""Transport evidence and scoped SQL credentials. Worker owns processing."""
import subprocess,sys
import boto3
from registry_mapping_review_controller import worker_connection,remote,ENV,ROOT,digest,PREV,REGISTRY_SECRET
NAME='non-news-typed-identity-test-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME
def main():
    phase=sys.argv[1];OUT.mkdir(parents=True,exist_ok=True)
    files={'collect':['lookup-summary.json'],'freeze':['freeze.json'],
           'run':['README.md','test-summary.json','case-results.csv','typed-evidence-graph.json','sandbox-bindings.json']}[phase]
    env=[z if not z.startswith('PYTHONPATH=') else z+':'+PREV+'/registry-packages' for z in ENV]
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST],check=True)
        todo=[ROOT/'identity_resolution_test_worker.py',OUT/'market-identity-proofs.json']
        if phase in {'freeze','run'}:todo.extend((ROOT/'semiotic_typed_identity.py',OUT/'test-cases.json'))
        for p in todo:
            dest=DEST+'/'+p.name
            with p.open('rb') as f:remote(s,['tee',dest+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
            remote(s,['mv','--',dest+'.part',dest],check=True)
        opts={}
        if phase=='collect':opts['input']=boto3.client('secretsmanager',region_name='us-east-1').get_secret_value(SecretId=REGISTRY_SECRET)['SecretString'].encode()
        remote(s,[*env,DEST+'/identity_resolution_test_worker.py',phase,DEST],check=True,**opts)
        for n in files:
            f=DEST+'/'+n;h=remote(s,['sha256sum',f],text=True,capture_output=True,check=True).stdout.split()[0]
            p=OUT/(n+'.part')
            with p.open('wb') as out:remote(s,['cat',f],stdout=out,check=True)
            if digest(p)!=h:raise ValueError('transfer checksum mismatch')
            p.replace(OUT/n)
if __name__=='__main__':main()
