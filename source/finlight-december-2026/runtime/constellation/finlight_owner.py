"""Controller marker for the dedicated Finlight host."""
import json
from pathlib import Path
def transferred():
    marker=Path(__file__).resolve().parents[1]/'config/finlight-owner.json'
    if not marker.is_file():
        return False
    return json.loads(marker.read_text()).get('instance_id')=='i-08311762628a9830f'
