"""Mirror limited telemetry and provide a private controller-to-worker SSH hop."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
from metadata_profile_worker_controller import worker_connection, remote, BOARD, CONTROLLER_ID
from telemetry import snapshot

PORT=8796
WORKER_DASH='/home/ec2-user/semiotic-run/dashboard'
FEED=WORKER_DASH+'/controller-feed.json'
DEFAULT=ROOT/'sandbox/semiotic/forecast-30000-2026-12-11'


def forward(ssh):
    subprocess.run([*ssh[:-1],'-o','ExitOnForwardFailure=yes','-O','forward','-L',
                    f'127.0.0.1:{PORT}:127.0.0.1:{PORT}',ssh[-1]],check=True,timeout=12)


def put_snapshot(ssh,run):
    payload=json.dumps(snapshot(run),ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
    if len(payload)>4*1024*1024:raise ValueError('controller snapshot too large')
    remote(ssh,['tee',FEED+'.part'],input=payload,stdout=subprocess.DEVNULL,check=True,timeout=12)
    remote(ssh,['mv','--',FEED+'.part',FEED],check=True,timeout=12)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run',type=Path,default=DEFAULT)
    ap.add_argument('--once',action='store_true',help='Seed the dashboard without opening the persistent controller tunnel')
    a=ap.parse_args()
    if Path(BOARD).read_text().strip()!=CONTROLLER_ID:raise SystemExit('Run the dashboard mirror on the controller.')
    if not a.run.is_dir():raise SystemExit('Run directory not found.')
    with worker_connection() as s:
        if not a.once:forward(s)
        put_snapshot(s,a.run)
        print('Dashboard feed synchronized'+('' if a.once else ' and private controller tunnel established.'),flush=True)
        while not a.once:
            time.sleep(8)
            put_snapshot(s,a.run)

if __name__=='__main__':main()
