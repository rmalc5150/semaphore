set -u
printf 'host '; cat /sys/devices/virtual/dmi/id/board_asset_tag
date -u
uptime
free -m
df -hT / /opt /dev/shm
systemctl list-timers --all --no-pager | rg -i 'news|finlight|catalog|athena|constellation' || true
systemctl list-units --all --no-pager | rg -i 'news|finlight|catalog|athena' || true
find /opt/constellation /home/ec2-user -maxdepth 5 \( -name news_operations.py -o -name finlight_content_backfill.py -o -name committed-athena-index.sqlite3 -o -name committed-athena-latest.json \) -print 2>/dev/null | head -55
for u in optima-news-collection-historical.service optima-news-collection-historical.timer optima-news-publication.service optima-finlight-content-backfill.service; do systemctl cat "$u" 2>/dev/null | sed -E '/^[[:space:]]*Environment=/d'; done
