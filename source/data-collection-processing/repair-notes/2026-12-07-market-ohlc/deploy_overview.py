"""Apply only the market-quality categorization to the existing watchdog zip."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

import boto3

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--apply', action='store_true')
apply = p.parse_args().apply
folder = Path(__file__).parent
name, module = 'optima-collection-watchdog', 'monitoring_overview.py'
lam = boto3.client('lambda', region_name='us-east-1')
previous = lam.get_function(FunctionName=name)
with urlopen(previous['Code']['Location'], timeout=30) as response:
    raw = response.read()
checksum = lambda data: base64.b64encode(hashlib.sha256(data).digest()).decode()
assert checksum(raw) == previous['Configuration']['CodeSha256']
dest = io.BytesIO()
with ZipFile(io.BytesIO(raw)) as old, ZipFile(dest, 'w', ZIP_DEFLATED) as new:
    original = old.read(module).decode()
    old_coverage = "COVERAGE = {'historical_designation_date_unavailable', 'market_empty_price_window_unverified',\n"
    coverage = old_coverage.rstrip('\n') + " 'market_ohlc_inconsistent',\n"
    anchor = "    'unresolved_market_coverage': 'Correct ticker and listing mappings, and replay the affected EODHD windows.',\n"
    addition = "    'market_ohlc_inconsistent': 'Request corrected raw bars from EODHD, then replay the listed symbol windows.',\n"
    if coverage in original and addition in original:
        updated = original
    else:
        assert original.count(old_coverage) == original.count(anchor) == 1 and addition not in original
        updated = original.replace(old_coverage, coverage).replace(anchor, anchor + addition)
    compile(updated, module, 'exec')
    for info in old.infolist():
        new.writestr(info, updated.encode() if info.filename == module else old.read(info.filename))
result = {'mode': 'apply' if apply else 'check', 'prior_sha256': checksum(raw), 'code_changed': updated != original}
if apply and updated != original:
    # Preserve the exact known-good code locally before any cloud update.
    (folder / 'watchdog-before.zip').write_bytes(raw)
    lam.update_function_code(FunctionName=name, ZipFile=dest.getvalue(), RevisionId=previous['Configuration']['RevisionId'])
    lam.get_waiter('function_updated_v2').wait(FunctionName=name, WaiterConfig={'Delay': 2, 'MaxAttempts': 20})
    current = lam.get_function_configuration(FunctionName=name)
    assert current['CodeSha256'] == checksum(dest.getvalue()) and current['LastUpdateStatus'] == 'Successful'
    result['deployed_sha256'] = current['CodeSha256']
(folder / ('watchdog-deployment.json' if apply else 'watchdog-preflight.json')).write_text(json.dumps(result, indent=2)+'\n')
print(json.dumps(result))
