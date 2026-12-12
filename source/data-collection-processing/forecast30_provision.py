"""Provision the additive test-only assertion ledger; no canonical grants."""
import json,secrets
from botocore.exceptions import ClientError
from semiotic_registry_access import settings,admin_db,ec2_private_worker,ingress,DB_GROUP,WORKER_GROUP
SECRET='metadata-engine/semiotic-forecast-test-writer'
USERNAME='semiotic_forecast_test'
DDL={
 'forecast_test_assertions':'''CREATE TABLE IF NOT EXISTS metadata_engine.forecast_test_assertions(
 assertion_id char(64) NOT NULL PRIMARY KEY, run_id varchar(80) NOT NULL, batch_id varchar(80) NOT NULL,
 observation_id varchar(80) NOT NULL, assertion_kind varchar(48) NOT NULL, producer_version varchar(160) NOT NULL,
 record_sha256 char(64) NOT NULL, payload_json JSON NOT NULL, INDEX by_batch(run_id,batch_id)
 ) ENGINE=InnoDB''',
 'forecast_test_batch_releases':'''CREATE TABLE IF NOT EXISTS metadata_engine.forecast_test_batch_releases(
 run_id varchar(80) NOT NULL, batch_id varchar(80) NOT NULL, parquet_sha256 char(64) NOT NULL,
 athena_query_id varchar(64) NOT NULL, assertion_count int unsigned NOT NULL, release_receipt JSON NOT NULL,
 recorded_at timestamp(6) DEFAULT CURRENT_TIMESTAMP(6), PRIMARY KEY(run_id,batch_id)
 ) ENGINE=InnoDB'''}
def main():
    session,rds,admin,_=settings();ec=session.client('ec2');s=session.client('secretsmanager')
    ip,vpc=ec2_private_worker(ec)
    assert rds['DBInstanceIdentifier']=='semaphore' and rds['DBSubnetGroup']['VpcId']==vpc
    assert ingress(ec.describe_security_groups(GroupIds=[DB_GROUP])['SecurityGroups'][0],WORKER_GROUP)
    try:s.describe_secret(SecretId=SECRET);exists=True
    except ClientError as e:
        if e.response['Error']['Code']!='ResourceNotFoundException':raise
        exists=False
    password=secrets.token_urlsafe(40)
    with admin_db(rds,admin) as c,c.cursor() as q:
        for sql in DDL.values():q.execute(sql)
        if not exists:
            q.execute('CREATE USER %s@%s IDENTIFIED BY %s REQUIRE SSL',(USERNAME,ip,password))
            try:
                for tab in DDL:q.execute(f'GRANT SELECT, INSERT ON metadata_engine.`{tab}` TO %s@%s',(USERNAME,ip))
                s.create_secret(Name=SECRET,Description='Append-only isolated semiotic forecast test writer',
                    SecretString=json.dumps({'username':USERNAME,'password':password,'host':rds['Endpoint']['Address'],
                                              'port':rds['Endpoint']['Port'],'database':'metadata_engine'}))
            except BaseException:
                q.execute('DROP USER %s@%s',(USERNAME,ip));raise
        q.execute('SHOW GRANTS FOR %s@%s',(USERNAME,ip))
        grants=[x[0] for x in q.fetchall()]
        if len(grants)!=3 or not all(any(g.startswith('GRANT SELECT, INSERT ON `metadata_engine`.`'+tab+'`') for g in grants) for tab in DDL):
            raise ValueError('unexpected grants for test writer')
    print(json.dumps({'isolated_test_tables':list(DDL),'scoped_writer':USERNAME,'no_canonical_access':True}))
if __name__=='__main__':main()
