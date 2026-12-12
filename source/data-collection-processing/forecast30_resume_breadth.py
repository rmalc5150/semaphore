"""One-shot handover from the previous scheduler to the source-floor scheduler."""
import fcntl, re, subprocess, sys
from forecast30_controller import OUT,ROOT
from forecast30_continue import status

def main():
    hold=OUT/'breadth-hold'
    if not hold.is_file():raise ValueError('the previous worker must be requested to drain first')
    with (OUT/'controller.lock').open('a') as f:fcntl.flock(f,fcntl.LOCK_EX)
    status('alternate_archive_admission')
    child=subprocess.run([sys.executable,'forecast_bridge_launch.py','--admit'],cwd=ROOT)
    if child.returncode:print(f'Alternate reader did not finish (exit {child.returncode}); restarting direct intake.',flush=True)
    last=max((int(x[1]) for p in (OUT/'source-batches').glob('*.json') if
              (x:=re.fullmatch(r'fresh-(\d+)',p.stem)) and (OUT/(p.stem+'-admission.json')).is_file()),default=0)
    hold.unlink()
    subprocess.run([sys.executable,'forecast30_continue.py',str(last+1)],cwd=ROOT,check=True)
if __name__=='__main__':main()
