#!/bin/sh
set -eu
cd "$(dirname "$0")"
{
  printf 'apiVersion: monitoring.coreos.com/v1\nkind: PrometheusRule\nmetadata:\n  name: rpc-xray\n  labels:\n    app.kubernetes.io/name: rpc-xray\nspec:\n'
  sed '/./s/^/  /' rpc-xray.rules.yml
} > rpc-xray.prometheusrule.yaml

{
  printf 'route:\n  routes:\n    - matchers:\n        - rpc_xray=~"incident|monitoring|offer"\n'
  sed -n '2,/^receivers:/ { /^receivers:/!s/^  /      /p; }' alertmanager.yml
  printf '\n'
  sed -n '/^receivers:/,$p' alertmanager.yml
} > ../monitoring/alertmanager.yml
