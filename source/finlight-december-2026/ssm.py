import argparse,json,pathlib,time,boto3
p=argparse.ArgumentParser()
p.add_argument("label")
p.add_argument("script",type=pathlib.Path)
p.add_argument("--timeout",type=int,default=120)
p.add_argument("--instance",default="i-08311762628a9830f")
a=p.parse_args()
if a.instance not in ("i-08311762628a9830f","i-070bab0b09f794629"): raise ValueError("unexpected host")
folder=pathlib.Path(__file__).parent
ssm=boto3.client('ssm',region_name='us-east-1')
r=ssm.send_command(InstanceIds=[a.instance],DocumentName='AWS-RunShellScript',Parameters={'commands':[a.script.read_text()],'executionTimeout':[str(a.timeout)]},Comment=a.label,TimeoutSeconds=max(a.timeout,60))
cid=r['Command']['CommandId']
(folder/(a.label+'.id')).write_text(cid+'\n')
print(cid,flush=True)
deadline=time.monotonic()+a.timeout+40
while time.monotonic()<deadline:
 try:r=ssm.get_command_invocation(InstanceId=a.instance,CommandId=cid)
 except ssm.exceptions.InvocationDoesNotExist:
  time.sleep(2)
  continue
 st=r['Status']
 if st not in ('Pending','InProgress','Delayed'):
  d={k:r.get(k) for k in ('Status','ResponseCode','StandardOutputContent','StandardErrorContent','ExecutionStartDateTime','ExecutionEndDateTime')}
  (folder/(a.label+'.json')).write_text(json.dumps(d,indent=2)+'\n')
  print(d['StandardOutputContent'],end='');print(d['StandardErrorContent'],end='');print(st)
  raise SystemExit(st!='Success')
 time.sleep(2)
raise SystemExit(f"Command still pending: {cid}")
