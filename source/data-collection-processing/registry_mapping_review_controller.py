"""Transfer the UUID audit files and read-only credential over the private worker link."""
import subprocess,sys
import boto3
from free_text_round2_controller import worker_connection,remote,ENV,ROOT,digest,PREV,REGISTRY_SECRET
NAME='non-news-uuid-mapping-review-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME
def main():
    phase=sys.argv[1];OUT.mkdir(parents=True,exist_ok=True)
    files={'collect':['initial-review.json','candidate-audit.json','native-proof.json'],
           'decide':['README.md','mapping-decisions.csv','verified-mapping-overlay.json','verification-summary.json','control-readback.csv']}[phase]
    env=[z if not z.startswith('PYTHONPATH=') else z+':'+PREV+'/registry-packages' for z in ENV]
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST],check=True)
        todo=[ROOT/'registry_mapping_review_worker.py']
        if phase=='decide':todo.append(OUT/'external-proofs.json')
        for p in todo:
            dest=DEST+'/'+p.name
            with p.open('rb') as f:remote(s,['tee',dest+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
            remote(s,['mv','--',dest+'.part',dest],check=True)
        opts={}
        if phase=='collect':opts['input']=boto3.client('secretsmanager',region_name='us-east-1').get_secret_value(SecretId=REGISTRY_SECRET)['SecretString'].encode()
        remote(s,[*env,DEST+'/registry_mapping_review_worker.py',phase,DEST],check=True,**opts)
        for n in files:
            f=DEST+'/'+n;h=remote(s,['sha256sum',f],text=True,capture_output=True,check=True).stdout.split()[0]
            p=OUT/(n+'.part')
            with p.open('wb') as out:remote(s,['cat',f],stdout=out,check=True)
            if digest(p)!=h:raise ValueError('SHA differs after transfer')
            p.replace(OUT/n)
if __name__=='__main__':main()
