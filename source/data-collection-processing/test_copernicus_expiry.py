import json,unittest
from unittest.mock import Mock,patch
from copernicus_capture import fetch,call
from regulatory_collection import SourceIssue
from specialist_inputs import item
class Expiry(unittest.TestCase):
 def setup(self):
  client=Mock();client.store.get.return_value=Mock(body=b'{"job_id":"abc-123"}',token='old-etag')
  job={'adapter':'additional_copernicus','start':'2026-10-01','end':'2026-10-02','parameters':{'dataset':'reanalysis-era5-single-levels','location':'Berlin','area':[53,13,52,14]}}
  return client,job
 def test_successful_job_with_expired_asset_is_requeued_without_data(self):
  client,job=self.setup();response=Mock(status_code=404);response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
  with patch('copernicus_capture.call',side_effect=[{'status':'successful'},{'asset':{'value':{'href':'https://download.ecmwf.int/gone.nc','file:size':100}}}]),patch('copernicus_capture.requests.get',return_value=response),patch('collection_storage.write_json')as write:
   rows,cursor=fetch(client,job,None,item)
  self.assertFalse(rows);self.assertEqual(json.loads(cursor)['expired_job_id'],'abc-123');self.assertEqual(write.call_args.args[-1],'old-etag');self.assertEqual(write.call_args.args[2]['reason'],'copernicus_successful_job_asset_expired');self.assertEqual(len(write.call_args_list),2)
 def test_403_does_not_clear_saved_job(self):
  client,job=self.setup();response=Mock(status_code=403);response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
  with patch('copernicus_capture.call',side_effect=[{'status':'successful'},{'asset':{'value':{'href':'https://download.ecmwf.int/no.nc','file:size':100}}}]),patch('copernicus_capture.requests.get',return_value=response),patch('collection_storage.write_json')as write:
   with self.assertRaisesRegex(SourceIssue,'403'):fetch(client,job,None,item)
  write.assert_not_called()
 def test_provider_job_404_preserves_receipt_before_retry(self):
  client,job=self.setup()
  with patch('copernicus_capture.call',side_effect=SourceIssue('copernicus_expired_job',True)),patch('collection_storage.write_json')as write:
   rows,cursor=fetch(client,job,json.dumps({'job_id':'abc-123','poll':5}),item)
  self.assertEqual(json.loads(cursor)['poll'],6);self.assertFalse(rows);self.assertIn('/expired/',write.call_args_list[0].args[1])
 def test_renewal_replaces_only_expired_submission_revision(self):
  client,job=self.setup();client.store.get.return_value=Mock(body=b'{"expired_job_id":"old"}',token='expired-etag')
  from unittest.mock import MagicMock
  control=MagicMock();control.db.return_value.__enter__.return_value.fetchone.return_value={'acquired':1}
  with patch('constellation.control.Control',return_value=control),patch('copernicus_capture.call',side_effect=[{'jobs':[]},{'jobID':'fresh-123'},{'status':'running'}]),patch('collection_storage.write_json')as write:
   rows,state=fetch(client,job,None,item)
  self.assertFalse(rows);self.assertEqual(write.call_args.args[-1],'expired-etag');self.assertEqual(json.loads(state)['job_id'],'fresh-123')
 def test_scope_registered_before_lock_is_retrieved_without_new_post(self):
  from unittest.mock import MagicMock
  client,job=self.setup();client.store.get.side_effect=[None,Mock(body=b'{"job_id":"won-the-lock"}',token='etag')]
  control=MagicMock();control.db.return_value.__enter__.return_value.fetchone.return_value={'acquired':1}
  with patch('constellation.control.Control',return_value=control),patch('copernicus_capture.call',return_value={'status':'running'}) as remote:
   rows,cursor=fetch(client,job,None,item)
  self.assertFalse(rows);self.assertEqual(json.loads(cursor)['job_id'],'won-the-lock')
  self.assertEqual(remote.call_count,1);self.assertTrue(remote.call_args.args[2].endswith('/jobs/won-the-lock'))
 def test_validated_asset_is_reused_without_network_after_capture_interruption(self):
  import hashlib
  from pathlib import Path
  from tempfile import TemporaryDirectory
  from collection_storage import LocalStore,write_json,write_checked
  from copernicus_capture import request_spec
  from research_contract import digest
  client,job=self.setup();job['mode']='historical';p,start,end,request=request_spec(job)
  data=b'CDF-test';ref={'key':'source_documents/example','sha256':hashlib.sha256(data).hexdigest()}
  payload={'request_id':'saved','dataset':p['dataset'],'reference_location':p['location'],'request':request,
           'data_start':start,'data_end_exclusive':end,'artifact_sha256':ref['sha256'],
           'artifact_bytes':len(data),'verified_netcdf_scope':{'variables':request['variable']}}
  key='constellation-backfill/copernicus/submissions/'+digest({'dataset':p['dataset'],'request':request})+'.json'
  with TemporaryDirectory() as temp:
   client.store=LocalStore(Path(temp));client.evidence=[]
   write_checked(client.store,ref['key'],data)
   write_json(client.store,key,{'job_id':'saved','verified_result':{'payload':payload,'artifact':ref,'source_evidence':[ref]}})
   with patch('copernicus_capture.call') as remote:
    rows,cursor=fetch(client,job,None,item)
   remote.assert_not_called();self.assertIsNone(cursor);self.assertEqual(rows[0]['data'],payload)
   self.assertEqual(client.evidence,[ref])
if __name__=='__main__':unittest.main()
