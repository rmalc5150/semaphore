set -euo pipefail
systemctl start --no-block optima-finlight-worker-publication.service optima-finlight-worker-content.service
systemctl show optima-finlight-worker-publication.service optima-finlight-worker-content.service -p ActiveState -p Result -p ExecMainPID
