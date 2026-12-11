"""Provision one TLS-only, table-scoped reader for the dedicated semiotic EC2 worker."""
from pathlib import Path
import json,secrets
import pymysql
from botocore.exceptions import ClientError
from rds_management_access import settings,ca_bundle

INSTANCE='i-0bc32e0dd5683f801'
WORKER_GROUP='sg-0dbf5b0490f7700f7'
DB_GROUP='sg-013f45bb2bb9ee86e'
USERNAME='semiotic_registry_reader'
SECRET='metadata-engine/semiotic-registry-reader'
DB='metadata_engine'
TABLES=('entities','entity_names','entity_identifiers')

def ec2_private_worker(ec):
    matches=[i for r in ec.describe_instances(InstanceIds=[INSTANCE])['Reservations'] for i in r['Instances']]
    if len(matches)!=1 or matches[0]['State']['Name']!='running':
        raise ValueError('expected one running semiotic worker')
    i=matches[0]
    if {g['GroupId'] for g in i['SecurityGroups']}!={WORKER_GROUP}:raise ValueError('unexpected worker security groups')
    enis=ec.describe_network_interfaces(Filters=[{'Name':'group-id','Values':[WORKER_GROUP]}])['NetworkInterfaces']
    if len(enis)!=1 or enis[0].get('Attachment',{}).get('InstanceId')!=INSTANCE:
        raise ValueError('worker security group is not exclusive')
    return i['PrivateIpAddress'],i['VpcId']

def ingress(es,group):
    return any(r['IpProtocol']=='tcp' and r.get('FromPort')==3306 and r.get('ToPort')==3306 and
               any(p['GroupId']==group for p in r.get('UserIdGroupPairs',[])) for r in es['IpPermissions'])

def admin_db(instance,s):
    return pymysql.connect(host=instance['Endpoint']['Address'],port=int(instance['Endpoint']['Port']),
        user=s['username'],password=s['password'],ssl_ca=str(ca_bundle()),ssl_verify_cert=True,ssl_verify_identity=True,
        connect_timeout=8,read_timeout=15,write_timeout=15,autocommit=True,charset='utf8mb4')

def provision():
    session,rds,admin,_=settings()
    if rds['DBInstanceIdentifier']!='semaphore' or rds['Endpoint']['Port']!=3306 or DB_GROUP not in {
        g['VpcSecurityGroupId'] for g in rds['VpcSecurityGroups']}:
        raise ValueError('unexpected RDS identity')
    ec=session.client('ec2');sm=session.client('secretsmanager')
    ip,vpc=ec2_private_worker(ec)
    if rds['DBSubnetGroup']['VpcId']!=vpc:raise ValueError('RDS and worker are not in the same VPC')
    sg=ec.describe_security_groups(GroupIds=[DB_GROUP])['SecurityGroups'][0]
    has_rule=ingress(sg,WORKER_GROUP)
    try:
        sm.describe_secret(SecretId=SECRET)
        raise ValueError('dedicated credential already exists; do not rotate implicitly')
    except ClientError as e:
        if e.response['Error']['Code']!='ResourceNotFoundException':raise
    perm={'IpProtocol':'tcp','FromPort':3306,'ToPort':3306,
          'UserIdGroupPairs':[{'GroupId':WORKER_GROUP,'Description':'Semiotic worker private MySQL registry reader'}]}
    password=secrets.token_urlsafe(42)
    user_args=(USERNAME,ip)
    new_secret=None;new_user=False;new_rule=None
    with admin_db(rds,admin) as conn,conn.cursor() as c:
        try:
            c.execute('SELECT host FROM mysql.user WHERE user=%s', (USERNAME,))
            if c.fetchone():raise ValueError('dedicated SQL user already exists; do not replace implicitly')
            c.execute('CREATE USER %s@%s IDENTIFIED BY %s REQUIRE SSL',(*user_args,password))
            new_user=True
            for t in TABLES:
                c.execute(f'GRANT SELECT ON `{DB}`.`{t}` TO %s@%s',user_args)
            c.execute('SHOW GRANTS FOR %s@%s',user_args)
            rows=[r[0] for r in c.fetchall()]
            if (len(rows)!=len(TABLES)+1 or not all(any(v.startswith(f'GRANT SELECT ON `{DB}`.`{t}` TO ') for v in rows)
                for t in TABLES) or sum(v.startswith('GRANT USAGE ON *.* TO ') for v in rows)!=1):
                raise ValueError('new RDS user is not restricted to the registry tables')
            new_secret=sm.create_secret(Name=SECRET,
                 Description='TLS-only private semiotic worker reader for the metadata entity registry',
                 SecretString=json.dumps({'username':USERNAME,'password':password,'host':rds['Endpoint']['Address'],
                                          'port':rds['Endpoint']['Port'],'database':DB}))['ARN']
            if not has_rule:
                response=ec.authorize_security_group_ingress(GroupId=DB_GROUP,IpPermissions=[perm])
                new_rule=response['SecurityGroupRules'][0]['SecurityGroupRuleId']
        except Exception as e:
            failed=[]
            for label,fn in [
                ('worker_network_rule',lambda:ec.revoke_security_group_ingress(GroupId=DB_GROUP,SecurityGroupRuleIds=[new_rule]) if new_rule else None),
                ('reader_secret',lambda:sm.delete_secret(SecretId=new_secret,ForceDeleteWithoutRecovery=True) if new_secret else None),
                ('reader_user',lambda:c.execute('DROP USER %s@%s',user_args) if new_user else None),
            ]:
                try:fn()
                except Exception:failed.append(label)
            code=(e.response['Error']['Code'] if isinstance(e,ClientError) else e.args[0] if e.args and isinstance(e.args[0],int) else None)
            raise SystemExit(json.dumps({'status':'failed','phase_error_type':type(e).__name__,'error_code':code,'rollback_failed':failed})) from None
    print(json.dumps({'status':'created','worker':INSTANCE,'username':USERNAME,'secret_name':SECRET,
                      'permitted_tables':list(TABLES),'tls_required':True,'worker_ip_restricted':True,
                      'private_network_rule':new_rule or 'already_existed'}))
if __name__=='__main__':provision()
