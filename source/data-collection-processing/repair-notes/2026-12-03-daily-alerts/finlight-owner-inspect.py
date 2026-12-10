import boto3,json,time
from pathlib import Path
i='i-08311762628a9830f';p=Path(__file__).parent
s=boto3.client('ssm',region_name='us-east-1')
shell="""date -u
systemctl list-timers '*finlight*' '*news*' --all --no-pager
systemctl list-unit-files '*finlight*' '*news*' --no-pager
systemctl list-units '*finlight*' '*news*' --no-pager
ls -d /opt/*/*finlight* /opt/*finlight* 2>/dev/null || true
"""
q=s.send_command(InstanceIds=[i],DocumentName='AWS-RunShellScript',Parameters={'commands':[shell]},TimeoutSeconds=120)['Command']['CommandId']
for _ in range(35):
 try:a=s.get_command_invocation(CommandId=q,InstanceId=i)
 except s.exceptions.InvocationDoesNotExist:
  time.sleep(1);continue
 if a['Status'] not in ('Pending','InProgress','Delayed'):break
 time.sleep(1)
(p/'finlight-owner-inspection.json').write_text(json.dumps(a,indent=2))
print(a['Status'],a['StandardOutputContent'],a['StandardErrorContent'])
assert a['Status']=='Success'
