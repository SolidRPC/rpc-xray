# Add rpc-xray to an existing monitoring stack

Keep your Prometheus, Grafana and Alertmanager. Start with one app and one environment. You need permission to deploy the app, configure scraping, load rules and import two dashboards. Slack is optional. Paths below are relative to the repository root.

## 1. Check Prometheus

Run this in the Prometheus expression browser. A numeric result, including zero, means the engine accepted both features. An empty result can mean there is no `up` series yet. A parse error means the engine needs attention.

```promql
sum(first_over_time(up[5m])) + (sum(increase(rpc_xray_requests_total[5m] anchored)) or vector(0))
```

| Prometheus | Server startup setting |
|---|---|
| [3.16 or later](https://prometheus.io/docs/prometheus/3.16/feature_flags/) | Both features are on by default. |
| [3.14](https://prometheus.io/docs/prometheus/3.14/feature_flags/) or [3.15](https://prometheus.io/docs/prometheus/3.15/feature_flags/) | `--enable-feature=promql-extended-range-selectors` |
| [3.13](https://prometheus.io/docs/prometheus/3.13/feature_flags/) | `--enable-feature=promql-experimental-functions,promql-extended-range-selectors` |

Keep any flags you already use. Changing server flags requires a restart. In 3.13.0 the server accepted the queries with these flags, but `promtool test rules` still rejected `first_over_time`. Use 3.16 for the repository tests. For managed monitoring, check both the query engine behind Grafana and the rule evaluator. If either lacks support, you can still scrape the SDK and graph raw metrics. Replacing anchored increases with ordinary increases changes how first errors and resets count.

## 2. Scrape the app

[Wrap the RPC client](../README.md#quick-start) with the SDK for your language. If you have an existing metrics listener, [mount a second path](guide.md#already-have-metrics) on it. Keep the existing scrape. For an SDK listener on port 9464, use `/metrics` and update the port instead.

Choose a distinct Prometheus **job** per application and environment, such as `rpc-xray-checkout-prod` and `rpc-xray-checkout-test`. Use the same job for all replicas of one deployment. Each [worker](guide.md#running-several-workers) needs its own target. Scraping a registry twice doubles its traffic. A single load-balanced address can hide workers.

### Prometheus configuration

Copy [rpc-xray.rules.yml](../alerts/rpc-xray.rules.yml) to the Prometheus server. Append the entries from [the Prometheus fragment](../monitoring/prometheus.yml) to the existing lists. Replace `checkout:8080` with the app address reachable by Prometheus. Avoid duplicate YAML keys.

The fragment includes the [provider label rules](../monitoring/provider-labels.yml). Keep the `metric_relabel_configs` block inside the rpc-xray scrape job. If you already scrape rpc-xray, append just those entries to your existing job and reload. The Operator examples include their equivalent under `metricRelabelings`.

If you [combine both metric families](guide.md#append-to-the-existing-response) on the original path, keep its single job, apply the same metric relabeling there and load the rule file. Choose job names starting with `rpc-xray-` for missing-metrics detection from startup. Other jobs become known after their first successful rpc-xray scrape.

If discovery already sets `app` and `environment` on your dedicated scrape targets, you can derive the job instead. Append this rule to that job's `relabel_configs`. Both source labels must be present before scraping. Labels added by the exporter are too late.

```yaml
relabel_configs:
  - source_labels: [app, environment]
    separator: /
    regex: '([^/]+)/([^/]+)'
    target_label: job
    replacement: 'rpc-xray-${1}/${2}'
```

Check the merged file with `promtool check config /etc/prometheus/prometheus.yml` using the server's flags, then reload Prometheus. Keep the intervals in the rules. Recording rules feed dashboard panels even if you have no notification receiver.

### Prometheus Operator

Use this path instead of the static scrape. Install [PrometheusRule](../alerts/rpc-xray.prometheusrule.yaml) once and choose **one** monitor per target.

| Monitor | Set the label `rpc-xray-job: rpc-xray-checkout-prod` on | Name this port `metrics` |
|---|---|---|
| [PodMonitor](../monitoring/podmonitor.yaml) | Pod template | Container port |
| [ServiceMonitor](../monitoring/servicemonitor.yaml) | Service metadata | Service port that maps to the metrics listener |

The examples select targets in the monitor's namespace. Match the selector value to the label, and adapt the path and port to the app. The monitor's `jobLabel` uses that label as the Prometheus job. Set the monitor and rule metadata labels and namespaces to match your Prometheus resource's selectors. A Helm installation may require a `release` label. Check the discovered targets after applying. Prometheus needs network access to each replica.

Check **Rules** in Prometheus even if Kubernetes accepted the manifest. The Operator also parses PromQL. In a local test with Prometheus 3.16, Operator 0.85.0 skipped the rules because it did not recognize `first_over_time`. Operator 0.96.0 loaded all 30 rules. If the groups are missing, check the Operator logs and events on the PrometheusRule for `InvalidConfiguration` before troubleshooting Grafana.

### Provider names

Prometheus groups hostnames by domain at scrape time. The SDK still sends each request and probe to its original URL. The same names appear in Grafana, alert labels and Slack links.

| SDK host | Provider |
|---|---|
| `bsc-mainnet.core.chainstack.com`, `ethereum-mainnet.core.chainstack.com`, `polygon-mainnet.core.chainstack.com` | Chainstack |
| `rpc.solidrpc.io` | SolidRPC |
| `shared.eu-central-1.getblock.io` | GetBlock |
| `eu.rpc.vendor.com` | vendor.com |

Distinct host counters keep their original host in `rpc_xray_host` so samples from the same worker and network cannot overwrite each other. Do not drop that label. Traffic and failures sum across the hosts. Within a registry, lag compares the best measured head per provider with another provider. Two hosts of one domain alone cannot establish lag.

For other DNS hosts the rules keep the last two labels, or three for common country suffixes such as `co.uk` and `com.au`. IP addresses, single-label hosts, `.local`, `.svc`, `.internal`, `.localhost` and `.home.arpa` keep their ports and names. For a private gateway, shared hosting suffix or custom brand, append a rule matching the original host. This example gives a tenant its own name.

```yaml
- source_labels: [__name__, rpc_xray_host]
  regex: 'rpc_xray_.+;(?:[a-z0-9-]+\.)*tenant\.example\.com(?::[0-9]+)?'
  target_label: provider
  replacement: Tenant
```

Only new scrapes use the new names. Transitions between monitors or label sets can leave old and new series visible together during Prometheus's lookback window. Older samples keep their original labels. Select a range after the change and reset any saved hostname filters. Update silences and routes that match old provider labels.

## 3. Verify collection

Check **Targets** for one UP target per worker. In **Rules**, check that the rpc-xray groups evaluate successfully. Run the first query before traffic, send some RPC calls, then run the second.

```promql
rpc_xray_info{job="rpc-xray-checkout-prod"}
```

```promql
sum by (job, instance) (rpc_xray_requests_total{job="rpc-xray-checkout-prod"})
```

Check that each active worker's counter advances. Allow two scrapes and a rule evaluation for rate panels. If scrapes work but incident charts are empty, check `rpc_xray:incident_evaluation_timestamp_seconds` in the same datasource.

## 4. Import Grafana dashboards

Download [RPC Performance](../dashboards/rpc-xray.json) and [Errors and Incidents](../dashboards/rpc-xray-errors.json) as raw JSON. In **Dashboards → New → Import**, upload each file and select the same Prometheus datasource when prompted. Keep both dashboard UIDs for cross-links. Back up any local edits before replacing a dashboard.

For provisioning or the dashboard save API, render the files first. Replace `metrics-prod` with your datasource **UID**. Point the file provider at the output directory or use those files in your API payloads.

```sh
sh dashboards/provision.sh metrics-prod ./tmp/grafana
```

Select **Job** to isolate one deployment, then **Network** and **Provider**. With **All**, traffic totals combine the selected jobs. Threshold charts show each job separately. Incident history combines the selected jobs by alert type. Select one job to isolate its history. Fleet history follows Job across all networks and providers. Simultaneous incidents count once per five-minute interval. Rule evaluation health is shared across the datasource.

## 5. Route alerts

If Prometheus already sends alerts to Alertmanager, the existing receiver can handle these alerts. The five incident rules evaluate each job separately. Include `job` in incident grouping and silences to distinguish apps sharing a provider. The `rpc_xray` label identifies `incident`, `monitoring` (missing metrics) and `offer` (the fleet-wide [optional offer](../README.md#who-maintains-this)).

For the supplied Slack format, merge the [Alertmanager fragment](../monitoring/alertmanager.yml) into your configuration.

1. Insert the child under `route.routes` before any matching catch-all. Keep your root receiver, unrelated routes and existing receivers.
2. Append the three receiver entries under `receivers`. Replace every `http://localhost:3000` with your Grafana base URL including any subpath, without a trailing slash. Mount your Slack webhook secret at `/etc/alertmanager/slack_url` or change the file paths.
3. Run `amtool check-config alertmanager.yml` on the merged file and reload Alertmanager. Confirm an unrelated alert still reaches its original receiver.

The offer route uses a 720-hour repeat interval. [Alertmanager retention](https://prometheus.io/docs/alerting/latest/configuration/#route) can shorten it. Check `--data.retention` before enabling this route. The bundled stack uses `744h`. If you want to keep a shorter retention period and suppress offers, [disable them in every exporter](../README.md#who-maintains-this).

For a local rehearsal, use a test job, a local RPC stub and a test receiver. After a successful baseline scrape, return HTTP 503 at one request per second for two minutes. Look for `RpcXrayHttpErrors` pending and then firing. Restore successful replies and wait for the three-minute window to clear. The chart and alert can disagree for one 30-second evaluation while the next check runs. Check both messages and their job, network and provider links. [Confirm recovery with fresh samples](guide.md#checking-recovery).

## Upgrading an existing rpc-xray installation

Update both dashboards, rules and notification templates together. A change to alert labels can close old alert identities and restart pending timers. Recheck job-specific routes and silences. Older recording samples without a job label appear only under **All**. Per-job incident minutes accumulate from the first evaluation of the new rules. SDK 0.4.5 needs no change.
