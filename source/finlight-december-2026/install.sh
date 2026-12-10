set -euo pipefail
umask 027
test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = i-08311762628a9830f
base=/opt/constellation/finlight
rel=$base/releases/82f9f82c3e8c8f43731b8eddf32189ccf8ce87a9926f70304d8aeac9ebdad1ec
test ! -e "$rel"
install -d -m 0755 "$base/releases" "$rel"
install -d -o ec2-user -g ec2-user -m 0750 /var/lib/optima-finlight
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1
bundle="$(mktemp /tmp/finlight-202612.XXXXXXXX.tar.gz)"
trap 'rm -f "$bundle"' EXIT
aws s3 cp s3://data-collection-059416028963-us-east-1-an/research-data/constellation-backfill/deployments/finlight/82f9f82c3e8c8f43731b8eddf32189ccf8ce87a9926f70304d8aeac9ebdad1ec.tar.gz "$bundle" --only-show-errors
printf '%s  %s\n' 82f9f82c3e8c8f43731b8eddf32189ccf8ce87a9926f70304d8aeac9ebdad1ec "$bundle" | sha256sum -c
tar --no-same-owner -xzf "$bundle" -C "$rel"
s3=s3://data-collection-059416028963-us-east-1-an/research-data/manifests/configurations
aws s3 cp "$s3/universe/f95bb0a1440ecd3d802bc4f8e08a7fb7b0463aecadb1df12fd353ae9900b2d04.json" "$rel/config/company-universe.v0.3.json" --only-show-errors
chmod a+r "$rel/config/company-universe.v0.3.json"
find "$rel" -type d -exec chmod a+rx {} +
find "$rel" -type f -exec chmod a+r {} +
py=/opt/constellation/legacy-venv/bin/python
export PYTHONPATH="$base/deps:/opt/constellation/trial-specialists/deps"
if ! "$py" -c 'import trafilatura' 2>/dev/null; then
  mkdir -p "$base/deps"
  timeout 90 "$py" -m pip --disable-pip-version-check install --quiet --retries 1 --timeout 12 --only-binary=:all: --target "$base/deps" 'trafilatura==2.3.1' || echo 'BODY_EXTRACTION_DEPENDENCY_NOT_INSTALLED'
fi
sudo -u ec2-user env PYTHONPATH="$PYTHONPATH" AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null AWS_DEFAULT_REGION=us-east-1 CONSTELLATION_VERIFY_MISSING_S3_KEYS=1 "$py" -B "$rel/finlight_december.py" status 
ln -sfn "$rel" "$base/staged"
next="$base/current.next"
ln -sfn "$rel" "$next"
mv -Tf "$next" "$base/current"
readlink -f "$base/current"
