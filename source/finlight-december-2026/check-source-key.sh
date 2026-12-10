set -eu
uname -m
command -v aws || true
find /opt/constellation -type d \( -name jsonschema -o -name trafilatura -o -name courlan \) -print | head -20
if test -x /opt/constellation/legacy-venv/bin/pip; then /opt/constellation/legacy-venv/bin/pip list --format=freeze | grep -Ei 'trafilatura|jsonschema|dateparser|htmldate|courlan|tld|regex|yaml|charset|lxml|pyarrow|boto3' || true; fi
sudo -u ec2-user env AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 /opt/constellation/legacy-venv/bin/python -B - <<'PY'
import boto3,json
def attempt(name,f):
 try: print(name,f())
 except Exception as e: print(name,type(e).__name__,getattr(e,'response',{}).get('Error',{}).get('Code',''))
r=boto3.client('secretsmanager',region_name='us-east-1')
attempt('finlight_key_present',lambda:bool(json.loads(r.get_secret_value(SecretId='dataSourceAPIkeys')['SecretString']).get('finlight-api-key')))
s=boto3.client('s3',region_name='us-east-1')
attempt('checkpoint_read',lambda:s.head_object(Bucket='data-collection-059416028963-us-east-1-an',Key='research-data/operations/news/finlight-backfill/daf629e2316dc9fbbb9f772a3621cf812871defb422d98de8fdebd3f6a307b34/collection.json')['ContentLength'])
g=boto3.client('glue',region_name='us-east-1')
attempt('news_catalog_read',lambda:g.get_database(Name='optima_news_research')['Database']['Name'])
a=boto3.client('athena',region_name='us-east-1')
attempt('news_workgroup_read',lambda:a.get_work_group(WorkGroup='optima-news-research')['WorkGroup']['State'])
PY
