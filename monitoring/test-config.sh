#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sh dashboards/provision.sh metrics-prod "$tmp"
python3 - "$tmp" <<'PY'
import json
import sys
from pathlib import Path

for source in Path("dashboards").glob("rpc-xray*.json"):
    dashboard = json.loads(source.read_text())
    dashboard.pop("__inputs")
    expected = json.loads(json.dumps(dashboard).replace("${DS_PROMETHEUS}", "metrics-prod"))
    assert json.loads((Path(sys.argv[1]) / source.name).read_text()) == expected
PY

docker run --rm --network=none --entrypoint promtool \
  -v "$PWD/monitoring:/config:ro" \
  -v "$PWD/alerts/rpc-xray.rules.yml:/etc/prometheus/rpc-xray.rules.yml:ro" \
  prom/prometheus:v3.16.0 check config /config/prometheus.yml

sed -e '/^route:$/a\
  receiver: existing
' -e '/^receivers:$/a\
  - name: existing
' monitoring/alertmanager.yml > "$tmp/merged.yml"
docker run --rm --network=none --user=0:0 --entrypoint /bin/sh \
  -v "$tmp:/config:ro" prom/alertmanager:v0.28.1 -ec '
    amtool check-config /config/merged.yml
    check() {
      amtool config routes test --config.file=/config/merged.yml --verify.receivers="$1" "$2"
    }
    check existing alertname=Unrelated
    check rpc-xray-slack rpc_xray=incident
    check rpc-xray-monitoring rpc_xray=monitoring
    check rpc-xray-offer rpc_xray=offer
  '
