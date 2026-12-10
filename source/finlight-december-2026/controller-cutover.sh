set -euo pipefail
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-070bab0b09f794629
repo=/home/ec2-user/data-collection-processing
backup=/var/lib/optima-finlight-controller/2026-12-02
install -d -m 0750 "$backup"
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1
cd "$repo"
systemctl is-active --quiet optima-news-collection.timer
systemctl stop optima-news-collection.timer
trap 'systemctl start optima-news-collection.timer' EXIT
for attempt in $(seq 1 30); do
  if [ "$(systemctl show optima-news-collection.service -p ActiveState --value)" != activating ]; then break; fi
  sleep 2
done
case "$(systemctl show optima-news-collection.service -p ActiveState --value)" in inactive|failed) ;; *) echo 'Waiting for old live writer to finish'; exit 1;; esac
"$repo/.venv-athena/bin/python" -B - "$repo" "$backup" <<'PY'
import datetime, json, os, pathlib, shutil, sys
from constellation.control import Control
from source_pauses import is_paused
root,backup=map(pathlib.Path,sys.argv[1:])
assert is_paused('marketaux'), 'Do not retire the mixed historical route while Marketaux is active'
keys=('legacy:optima-news-collection-historical.service','legacy:optima-finlight-content-backfill.service')
ownerfile=root/'config/finlight-owner.json'
assert not ownerfile.exists()
control=Control()
with control.db() as c:
    c.execute("SELECT job_id,source_key,status,lease_until,worker_id,attempts,result_json FROM backfill_jobs "
              "WHERE source_key IN (%s,%s) AND status IN ('pending','running','retryable_failed') FOR UPDATE",keys)
    rows=c.fetchall()
    assert not any(r['status']=='running' and r['lease_until']>datetime.datetime.now().timestamp() for r in rows), 'Old historical lease is active'
    (backup/'historical-leases.json').write_text(json.dumps(rows,default=str,indent=2)+'\n')
    files={
      'news_operations.py':(
        '        runner = NewsOperations(store, settings, config)',
        """        runner = NewsOperations(store, settings, config)
        from constellation.finlight_owner import transferred
        if transferred():
            runner.selected_providers = tuple(p for p in sorted(runner.daily['providers']) if p != 'finlight')"""),
      'constellation/legacy_dispatch.py':(
        'def dispatch(control, row):',
        """def dispatch(control, row):
    from constellation.finlight_owner import transferred
    if transferred() and row['unit'] in ('optima-news-collection-historical.service','optima-finlight-content-backfill.service'):
        return {'unit':row['unit'],'status':'delegated_to_trial','instance_id':'i-08311762628a9830f'}"""),
      'constellation/m7_lifecycle.py':(
        " allowed={'optima-m7-aux-'+n+'.service'",
        """ if unit=='optima-m7-aux-news-publication.service':
  from constellation.finlight_owner import transferred
  from source_pauses import is_paused
  if transferred() and is_paused('marketaux'):
   from constellation.m7_batch import acknowledged
   acknowledged(unit)
   print(json.dumps({'status':'delegated_to_trial','unit':unit,'instance_id':'i-08311762628a9830f'}),flush=True)
   return
 allowed={'optima-m7-aux-'+n+'.service'"""),
    }
    additional="""\"\"\"Controller marker for the dedicated Finlight host.\"\"\"
import json
from pathlib import Path
def transferred():
    marker=Path(__file__).resolve().parents[1]/'config/finlight-owner.json'
    if not marker.is_file():
        return False
    return json.loads(marker.read_text()).get('instance_id')=='i-08311762628a9830f'
"""
    writes={}
    for rel,(old,new) in files.items():
        p=root/rel
        s=p.read_text()
        assert s.count(old)==1,(rel,old)
        s=s.replace(old,new)
        if rel=='news_operations.py':
            old_loop="for provider in sorted(self.daily['providers']):"
            assert s.count(old_loop)==1
            s=s.replace(old_loop,"for provider in getattr(self,'selected_providers',sorted(self.daily['providers'])):")
            old_cond="if args.lane == 'daily' else collect_archive"
            assert s.count(old_cond)==1
            s=s.replace(old_cond,"if args.lane == 'daily' or transferred() else collect_archive")
        compile(s,rel,'exec')
        writes[p]=s
    extra=root/'constellation/finlight_owner.py'
    assert not extra.exists()
    compile(additional,str(extra),'exec')
    for p,s in writes.items():
        rel=p.relative_to(root)
        b=backup/rel
        b.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(p,b)
        tmp=p.with_name(p.name+'.finlight-cutover')
        tmp.write_text(s)
        prev=p.stat()
        os.chown(tmp,prev.st_uid,prev.st_gid)
        os.chmod(tmp,prev.st_mode & 0o777)
        os.replace(tmp,p)
    extra.write_text(additional)
    receipt={'reason':'delegated_to_always_on_finlight','instance_id':'i-08311762628a9830f',
              'coverage_changed':False}
    for r in rows:
        c.execute("UPDATE backfill_jobs SET status='blocked',result_json=%s,lease_until=0,lease_token=NULL,"
                  "updated_at=UNIX_TIMESTAMP() WHERE job_id=%s",
                  (json.dumps(receipt),r['job_id']))
tmp=ownerfile.with_suffix('.new')
tmp.write_text(json.dumps({'instance_id':'i-08311762628a9830f','scopes':['daily','historical','content','publication'],
                           'activated_at':datetime.datetime.now(datetime.timezone.utc).isoformat()})+'\n')
os.replace(tmp,ownerfile)
print(json.dumps({'status':'old_finlight_writers_detached','timers_not_deleted':True,
                  'parked_old_queue_invocations':len(rows),'backup':str(backup)}))
PY
systemctl start optima-news-collection.timer
trap - EXIT
systemctl show optima-news-collection.timer -p ActiveState
