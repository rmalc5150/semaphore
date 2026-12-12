"""Transport same-window EODHD provenance and start the real-market diagnostic on m7i."""
import json,re,subprocess,sys,time
from urllib.parse import urlsplit
from forecast30_controller import OUT,ROOT,DEST,ENV,client,WORKGROUP,BUCKET,PREFIX,worker_connection,remote,put,get
def main():
    if '--staged' in sys.argv:
        with worker_connection() as s:run(s)
        return
    m=json.loads((OUT/'price-window-qualification-audit.json').read_text())
    ids=[r[0] for r in m['rows']]
    assert len(ids)==12 and all(re.fullmatch('[0-9a-f]{64}',x) for x in ids)
    a=client('athena')
    stmt="SELECT source,symbol,event_date,kind,observation_id,split_numerator,split_denominator FROM optima_market_research.corporate_actions_windows WHERE source='eodhd_market' AND window_id IN ("+','.join("'"+i+"'" for i in ids)+')'
    q=a.start_query_execution(QueryString=stmt,WorkGroup=WORKGROUP,ResultConfiguration={'OutputLocation':f's3://{BUCKET}/{PREFIX}/athena-results/'})['QueryExecutionId']
    for _ in range(80):
        value=a.get_query_execution(QueryExecutionId=q)['QueryExecution'];state=value['Status']['State']
        if state=='SUCCEEDED':break
        if state in {'FAILED','CANCELLED'}:raise ValueError(value['Status'].get('StateChangeReason'))
        time.sleep(1)
    else:raise TimeoutError(q)
    u=urlsplit(value['ResultConfiguration']['OutputLocation'])
    if u.scheme!='s3' or u.netloc!=BUCKET:raise ValueError('unexpected Athena output')
    part=client('s3').get_object(Bucket=BUCKET,Key=u.path.lstrip('/'));b=part['Body']
    try:
        if part['ContentLength']>1024*1024:raise ValueError('unexpected market result size')
        body=b.read()
    finally:b.close()
    p=OUT/'eodhd-model-input-provenance.json'
    p.write_text(json.dumps({'price_windows':m['rows'],'selected_market_price_query':json.loads((OUT/'market-panel-admission.json').read_text())['query_id'],
                             'coverage_query':m['athena_query_id'],'same_window_actions_query':q},indent=2)+'\n')
    with worker_connection() as s:
        put(s,p)
        remote(s,['tee',DEST+'/eodhd-sampled-corporate-actions.csv'],input=body,stdout=subprocess.DEVNULL,check=True)
        run(s)
def run(s):
    put(s,ROOT/'forecast_eodhd_baseline.py')
    env=[v+':/home/ec2-user/semiotic-run/hybrid/packages:/home/ec2-user/semiotic-run/hybrid/nlp' if v.startswith('PYTHONPATH=') else v for v in ENV]
    remote(s,[*env,DEST+'/forecast_eodhd_baseline.py',DEST],check=True)
    get(s,'eodhd-real-market-baseline.json',OUT/'eodhd-real-market-baseline.json')
if __name__=='__main__':main()
