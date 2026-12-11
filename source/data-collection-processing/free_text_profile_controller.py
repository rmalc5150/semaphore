"""Move artefacts for the final source-profile holdout. No extraction on the controller."""
import sys,subprocess
from free_text_round2_controller import worker_connection,remote,ENV,ROOT,digest,GL,PREV
NAME='non-news-free-text-profile-verify-2026-12-10'
DEST='/home/ec2-user/semiotic-run/'+NAME
OUT=ROOT/'sandbox/semiotic'/NAME
def main():
    phase=sys.argv[1];names={'prepare':['panel.json','panel-manifest.json'],'freeze':['freeze.json'],
                            'run':['metrics.json','profile-audit.csv']}[phase]
    OUT.mkdir(parents=True,exist_ok=True)
    runtime=':/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp'
    env=[z if not z.startswith('PYTHONPATH=') else z+':'+GL+'/packages'+runtime+':'+PREV+'/registry-packages' for z in ENV]
    to_upload=[ROOT/'free_text_profile_verify.py',ROOT/'free_text_profile_patterns.py']
    if phase=='freeze':to_upload.append(OUT/'reviewed-spans.json')
    with worker_connection() as s:
        remote(s,['install','-d','-m','700',DEST],check=True)
        for p in to_upload:
            dest=DEST+'/'+p.name
            with p.open('rb') as f:remote(s,['tee',dest+'.part'],stdin=f,stdout=subprocess.DEVNULL,check=True)
            remote(s,['mv','--',dest+'.part',dest],check=True)
        remote(s,[*env,DEST+'/free_text_profile_verify.py',phase,DEST],check=True)
        for n in names:
            rp=DEST+'/'+n;h=remote(s,['sha256sum',rp],text=True,capture_output=True,check=True).stdout.split()[0]
            p=OUT/(n+'.part')
            with p.open('wb') as f:remote(s,['cat',rp],stdout=f,check=True)
            if digest(p)!=h:raise ValueError('invalid transfer checksum')
            p.replace(OUT/n)
if __name__=='__main__':main()
