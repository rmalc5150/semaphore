import ast
import base64
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

import boto3

out = Path(__file__).parent
name = 'optima-collection-watchdog'
module = 'collection_alerts.py'
lam = boto3.client('lambda', region_name='us-east-1')
previous = lam.get_function(FunctionName=name)
with urlopen(previous['Code']['Location'], timeout=30) as response:
    raw = response.read()
(out / 'watchdog-before.zip').write_bytes(raw)
dest = io.BytesIO()
with ZipFile(io.BytesIO(raw)) as old, ZipFile(dest, 'w', ZIP_DEFLATED) as new:
    code = old.read(module).decode()
    anchor = "    'daily_query_budget_reached', 'daily_bytes_budget_reached',\n"
    addition = "    'sam_daily_request_budget', 'sam_hourly_request_budget',\n"
    assert code.count(anchor) == 1
    if addition not in code:
        code = code.replace(anchor, anchor + addition)
    compile(code, module, 'exec')
    scope = ast.parse(code)
    proof = next(ast.literal_eval(n.value) for n in scope.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == 'EXPECTED' for t in n.targets))
    assert {'sam_daily_request_budget', 'sam_hourly_request_budget'} <= proof
    for info in old.infolist():
        new.writestr(info, code.encode() if info.filename == module else old.read(info.filename))
digest = base64.b64encode(hashlib.sha256(dest.getvalue()).digest()).decode()
lam.update_function_code(FunctionName=name, ZipFile=dest.getvalue(),
                         RevisionId=previous['Configuration']['RevisionId'])
lam.get_waiter('function_updated_v2').wait(FunctionName=name)
current = lam.get_function_configuration(FunctionName=name)
assert current['CodeSha256'] == digest
result = {'last_update': current['LastUpdateStatus'], 'sha256': digest,
          'change': 'Recognize the two local SAM admission caps as expected waits.'}
(out / 'watchdog-deployment.json').write_text(json.dumps(result, indent=2))
print(result)
