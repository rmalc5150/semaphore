from pathlib import Path
import boto3,hashlib
root=Path(__file__).parent
package=root/'release.tar.gz'
data=package.read_bytes()
sha=hashlib.sha256(data).hexdigest()
s=boto3.client('s3',region_name='us-east-1')
s.put_object(Bucket='data-collection-059416028963-us-east-1-an',
 Key='research-data/constellation-backfill/deployments/finlight/'+sha+'.tar.gz',
 Body=data,ContentType='application/gzip',ServerSideEncryption='AES256')
(root/'install.sh').write_text((root/'install.template.sh').read_text().replace('RELEASE_SHA',sha))
(root/'release.sha').write_text(sha+'\n')
print(sha,len(data))
