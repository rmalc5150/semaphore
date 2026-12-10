import boto3,json
ec=boto3.client('ec2',region_name='us-east-1')
ssm=boto3.client('ssm',region_name='us-east-1')
i=['i-08311762628a9830f','i-070bab0b09f794629','i-06241bd1c4e91c2fc']
for x in i:
 try:
  a=ec.describe_instances(InstanceIds=[x])['Reservations'][0]['Instances'][0]
  print({k:a.get(k) for k in ('InstanceId','State','InstanceType','Architecture')},a.get('IamInstanceProfile'),flush=True)
 except Exception as e: print(str(e),flush=True)
