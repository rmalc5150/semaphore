set -u
systemctl list-timers --all --no-pager | grep -Ei 'news|finlight|catalog|athena|constellation' || true
systemctl list-units --all --no-pager | grep -Ei 'news|finlight|catalog|athena|constellation|legacy' || true
systemctl list-unit-files --no-pager | grep -Ei 'news|finlight|catalog|athena|constellation|legacy' || true
ls -la /opt/constellation /home/ec2-user /var/lib/constellation 2>/dev/null || true
find /opt/constellation -type l -ls | head -30
find /opt /home/ec2-user -type f \( -name news_operations.py -o -name finlight_content_backfill.py -o -name committed-athena-index.sqlite3 \) -print 2>/dev/null | head -40
for u in optima-constellation-legacy-routes.service optima-news-collection-historical.service optima-legacy-routes.service optima-trial-specialist-backfill.service; do
  systemctl show "$u" -p FragmentPath -p ExecStart -p WorkingDirectory -p User -p LoadState
done
systemctl list-units --all --no-pager | grep 'optima-' | cut -c1-195 | head -25
ls -ld /opt/constellation/history-focus/* /opt/constellation/trial-specialists/* /opt/constellation/legacy-venv/bin/python* 2>/dev/null | head -40
sudo -u ec2-user env AWS_DEFAULT_REGION=us-east-1 /opt/constellation/legacy-venv/bin/python -B -c 'import importlib.util; print({m:bool(importlib.util.find_spec(m)) for m in ["boto3","jsonschema","pyarrow","trafilatura","lxml","pymysql"]})'
