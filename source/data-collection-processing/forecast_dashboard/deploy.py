"""Install the private m7i UI and controller mirror as dedicated services."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
from metadata_profile_worker_controller import worker_connection,remote
from bridge import WORKER_DASH, PORT, FEED, put_snapshot, DEFAULT

WORKER_UNIT='optima-forecast-dashboard.service'
MIRROR_UNIT='optima-forecast-dashboard-mirror.service'
SYSTEM_DIR='/etc/systemd/system'
worker_unit=f'''[Unit]
Description=Optima private forecast dashboard on m7i

[Service]
Type=simple
User=ec2-user
WorkingDirectory={WORKER_DASH}
ExecStart=/usr/bin/python3 {WORKER_DASH}/server.py --feed {FEED} --port {PORT}
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes
UMask=0077

[Install]
WantedBy=multi-user.target
'''
mirror_unit=f'''[Unit]
Description=Optima forecast read-only status mirror and private m7i dashboard tunnel
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=ec2-user
WorkingDirectory={ROOT}
ExecStart=/usr/bin/python3 {HERE}/bridge.py
Restart=always
RestartSec=10
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=multi-user.target
'''


def upload(s,path,data):
    stage=path+'.part'
    remote(s,['tee',stage],input=data,stdout=subprocess.DEVNULL,check=True,timeout=15)
    remote(s,['chmod','0600',stage],check=True,timeout=12)
    remote(s,['mv','--',stage,path],check=True,timeout=12)


def disable_previous_user_unit(s,uid,unit):
    env=['env',f'XDG_RUNTIME_DIR=/run/user/{uid}',f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus']
    file='/home/ec2-user/.config/systemd/user/'+unit
    have=remote(s,['test','-f',file],check=False,timeout=7)
    if have.returncode==0:
        cmd=remote(s,env+['systemctl','--user','disable','--now',unit],check=False,timeout=15)
        # A nonexistent user bus also means the older listener cannot be running.
        if cmd.returncode:
            remote(s,['test','!','-S',f'/run/user/{uid}/bus'],check=True,timeout=6)
            link='/home/ec2-user/.config/systemd/user/default.target.wants/'+unit
            remote(s,['rm','-f','--',link],check=True,timeout=8)


def main():
    assets_only='--assets-only' in sys.argv[1:]
    with worker_connection() as s:
        remote(s,['sudo','-n','true'],check=True,timeout=10)
        uid=remote(s,['id','-u'],capture_output=True,text=True,check=True,timeout=8).stdout.strip()
        if not uid.isdecimal():raise SystemExit('Unexpected worker identity')
        remote(s,['install','-d','-m','700',WORKER_DASH],check=True,timeout=12)
        for name in ('server.py','index.html','dashboard.css','dashboard.js'):
            upload(s,WORKER_DASH+'/'+name,(HERE/name).read_bytes())
        if assets_only:
            remote(s,['sudo','-n','systemctl','restart',WORKER_UNIT],check=True,timeout=20)
            return
        transfer=WORKER_DASH+'/'+WORKER_UNIT
        upload(s,transfer,worker_unit.encode())
        put_snapshot(s,DEFAULT)
        disable_previous_user_unit(s,uid,WORKER_UNIT)
        remote(s,['sudo','-n','install','-o','root','-g','root','-m','0644','--',transfer,SYSTEM_DIR+'/'+WORKER_UNIT],check=True,timeout=12)
        for args in [('daemon-reload',),('enable',WORKER_UNIT),('restart',WORKER_UNIT),('is-active',WORKER_UNIT)]:
            remote(s,['sudo','-n','systemctl',*args],check=True,timeout=20)
    uid=os.getuid(); prev=Path.home()/'.config/systemd/user'/MIRROR_UNIT
    if prev.is_file():
        env={**os.environ,'XDG_RUNTIME_DIR':f'/run/user/{uid}','DBUS_SESSION_BUS_ADDRESS':f'unix:path=/run/user/{uid}/bus'}
        subprocess.run(['systemctl','--user','disable','--now',MIRROR_UNIT],env=env,check=True)
    with NamedTemporaryFile(prefix='optima-dashboard-systemd-',mode='w') as draft:
        draft.write(mirror_unit);draft.flush()
        subprocess.run(['sudo','-n','install','-o','root','-g','root','-m','0644','--',draft.name,SYSTEM_DIR+'/'+MIRROR_UNIT],check=True)
    for args in [('daemon-reload',),('enable',MIRROR_UNIT),('restart',MIRROR_UNIT),('is-active',MIRROR_UNIT)]:
        subprocess.run(['sudo','-n','systemctl',*args],check=True)

if __name__=='__main__':main()
