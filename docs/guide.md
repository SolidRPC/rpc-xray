# Integration and dashboard guide

[Existing stack](existing-stack.md) | [Try the demo](../README.md#try-the-demo) | [Workers](#running-several-workers) | [Stack](#start-the-monitoring-stack) | [Dashboards](#read-the-dashboards) | [Coding agent](#add-it-with-a-coding-agent) | [Development](#development-and-release-testing)

## Language SDKs

All four SDKs use the same metric names, labels, histogram buckets, and error classifications. They share the dashboards and alert rules.

See the [SDKs, packages and examples](../README.md#sdk-guides-and-specification).

For a registry install, use the [current examples](https://github.com/SolidRPC/rpc-xray/tree/main/examples). Source tags can predate the example lockfile update. Check `rpc_xray_info` on your app’s `/metrics` endpoint for the installed version. Once the app exposes `/metrics`, [connect your existing monitoring](existing-stack.md) or [start the monitoring stack](#start-the-monitoring-stack) for both dashboards, alerts and Slack. The example-specific Compose files run Prometheus alone. Avoid running both stacks on the same ports.

The SDK guides and examples use the public registries. Every example has `/metrics`, shutdown handling, and a matching Prometheus config. Run one example at a time on the default port 9464, or assign separate ports and scrape targets.

### Head monitoring

The 0.4.5 HTTP adapters check each endpoint URL and network every **15 seconds** by default. They skip `eth_blockNumber` if the app read a valid head there within the last interval. Without those reads, budget about **5,760 calls per day per endpoint** in each registry. Multiple providers, replicas or registries multiply that number. Probes have their own counters and do not enter application traffic, latency or error totals.

Choose a whole number from **1 to 60 seconds**. Longer intervals are capped at 60 so a delayed sample has room before observations expire after 120 seconds.

| SDK | Example interval | Disable scheduled probes |
|---|---|---|
| JavaScript | `probeIntervalSeconds: 30` | `probeIntervalSeconds: 0` |
| Python | `probe_interval_seconds=30` | `probe_interval_seconds=0` |
| Go | `ProbeIntervalSeconds: 30` | `DisableProbes: true` (zero interval selects the default) |
| Rust | `probe_interval_seconds: 30` | `probe_interval_seconds: 0` |

JavaScript can probe immediately, even if your first request reads the head. For zero extra calls, disable probes and supply `chain` to skip `eth_chainId` discovery.

Python, Go and Rust wait one interval before the first probe. A balance-only app can show **Missing heads** until that probe succeeds and Prometheus scrapes it. These SDKs do no network discovery. Rust takes an explicit chain argument. Python and Go use `unknown` when you omit the label. Set a distinct label for each network so Grafana and the lag comparison keep networks separate.

With probes off, successful `eth_blockNumber` and `eth_getBlockByNumber("latest", …)` calls still measure heads. Without a recent observation, Grafana shows **Missing heads** and leaves unavailable measurements unmeasured. Stale detection needs continued observations. Lag needs two measured providers on the same network in one registry and a measured block rate. Request errors and latency remain monitored.

## Install

For Python, Go and Rust, follow the examples above. The snippet below instruments a JavaScript app using viem.

Node.js 20 or newer. The package has no runtime dependencies.

```bash
npm install @solidrpc/rpc-xray
```

```ts
import { createPublicClient, http } from "viem";
import { xray, serveMetrics } from "@solidrpc/rpc-xray";

const client = createPublicClient({
  transport: http(url, {
    fetchFn: xray(fetch, { chain: "ethereum", probeIntervalSeconds: 0 }),
  }),
});
await serveMetrics({ host: "127.0.0.1", port: 9464 });
```

Here `url` is your existing endpoint. Supplying the chain skips discovery. Explicitly disabling probes also works with the published 0.2.3 package. [Request overhead](#what-it-does-to-your-requests)

Start with the [complete plain Node.js example](../examples/plain-node/README.md) for a runnable app, `/metrics`, shutdown handling, and matching Prometheus configuration. [Other JavaScript integrations](../js/README.md) cover ethers and existing HTTP servers.

## Already have `/metrics`?

[Connect an existing monitoring stack](existing-stack.md) for scraping, Kubernetes discovery, Grafana imports and notification routing.

If [several workers](#running-several-workers) share a port, give each worker its own scrape target first. Scraping the same rpc-xray registry twice under different jobs doubles traffic totals.

### Serve a second path on the same port (recommended)

Keep the app's existing handler and scrape job. Mount the SDK handler at `GET /metrics/rpc-xray`, or return the SDK text there with `Content-Type: text/plain; version=0.0.4; charset=utf-8`. Use the same registry as the wrapped client. In JavaScript use `metricsHandler()` for the shared registry. In Python return `telemetry.metrics().encode()`, in Go mount `telemetry.Handler()` and in Rust return `telemetry.metrics()`.

The first job represents your existing scrape. Add only the second job to your current `scrape_configs` list. Replace `app:8080` with the address Prometheus can reach. If you use the bundled stack, edit its existing rpc-xray job instead of adding another one.

```yaml
scrape_configs:
  - job_name: app
    metrics_path: /metrics
    static_configs:
      - targets: ["app:8080"]
  - job_name: rpc-xray-app
    metrics_path: /metrics/rpc-xray
    scrape_interval: 15s
    static_configs:
      - targets: ["app:8080"]
```

To group provider subdomains in Grafana and alerts, add the [provider relabeling entries](../monitoring/provider-labels.yml) to the rpc-xray job. The bundled stack already includes them. [Provider names and upgrades](existing-stack.md#provider-names)

The missing-metrics rule watches jobs named `rpc-xray` or starting with `rpc-xray-`. Use that name only for a job that serves `rpc_xray_info`.

### Append to the existing response

Use one scrape job. For a custom job name, the missing-metrics rule starts tracking the target after a successful rpc-xray scrape. Include the name in the rule matcher if you need detection from startup. Reserve the `rpc_xray_` prefix for the SDK so metric families do not collide. Combine only uncompressed [Prometheus text](https://prometheus.io/docs/instrumenting/exposition_formats/) compatible with version 0.0.4. Check your registry's format and names first. A nonempty first body must end in a newline. Send the combined body with the text content type above, set any content length from the final bytes and apply compression last. Do not append to protobuf, gzip data or an OpenMetrics stream ending in `# EOF`. Use the separate path if your handler negotiates formats you cannot control.

**JavaScript** with the application's registry in Prometheus text mode and the shared SDK registry. For new apps, [@prometheus-io/client](https://github.com/prometheus/client_js#installation) version 0.16.1 requires Node.js `^22 || ^24 || >=26`. The SDK itself supports Node.js 20 and later. If your app uses the deprecated `prom-client` package, keep `import { register } from "prom-client";` until you migrate. Use the same registry that holds your application metrics.

```js
import { register } from "@prometheus-io/client";
import { metrics } from "@solidrpc/rpc-xray";

const app = await register.metrics();
const body = app + (app && !app.endsWith("\n") ? "\n" : "") + metrics();
```

**Python** with prometheus_client and the instrumented `Xray` instance. Some releases advertise text version 1.0.0. Use this example only for metric families compatible with 0.0.4.

```python
from prometheus_client import generate_latest

app = generate_latest()
body = app + (b"\n" if app and not app.endswith(b"\n") else b"") + telemetry.metrics().encode()
```

**Go** with client_golang. Encode the gathered families into a buffer before writing the response. Import `bytes`, `github.com/prometheus/client_golang/prometheus` and `github.com/prometheus/common/expfmt`. The enclosing function returns `([]byte, error)`.

```go
families, err := prometheus.DefaultGatherer.Gather()
if err != nil {
    return nil, err
}
var body bytes.Buffer
for _, family := range families {
    if _, err := expfmt.MetricFamilyToText(&body, family); err != nil {
        return nil, err
    }
}
body.WriteString(telemetry.Metrics())
return body.Bytes(), nil
```

If you buffer an existing `promhttp.HandlerFor` response, use [`promhttp.HandlerOpts{DisableCompression: true}`](https://pkg.go.dev/github.com/prometheus/client_golang/prometheus/promhttp#HandlerOpts) and verify the negotiated format. Disabling compression alone does not force plain text.

**Rust** with the prometheus crate. Propagate encoding errors from the handler.

```rust
use prometheus::{Encoder, TextEncoder};

let mut body = Vec::new();
TextEncoder::new().encode(&prometheus::gather(), &mut body)?;
if !body.is_empty() && !body.ends_with(b"\n") {
    body.push(b'\n');
}
body.extend_from_slice(telemetry.metrics().as_bytes());
```

Check each endpoint with `curl -fsS URL | promtool check metrics`. Confirm that Prometheus sees one `rpc_xray_info` series per expected target and that the app's metrics are still present.

## Running several workers

Each process has its own rpc-xray counters. If workers share a metrics port, a scrape can reach just one worker and miss traffic or errors from the others, even when the target is **UP**.

Keep the application port shared. Give each worker a dedicated metrics port and list every port as a separate target in the same `rpc-xray` job. Scrape each registry exactly once. Adding a second path to a shared listener still sends each scrape to a single worker.

[Head probes](#head-monitoring) run per registry. Four workers polling the same endpoint at the default interval can make up to four times as many probe calls. The examples below disable scheduled probes because the app already reads `eth_blockNumber`. If those reads stop, head measurements expire after 120 seconds.

Choose [Gunicorn and Flask](#gunicorn-and-flask) or [Node cluster](#node-cluster). Run the example in an empty directory on a Unix host with `RPC_URL` set to an Ethereum HTTP endpoint. Both apps expose a local `/block` route. The JSON-RPC request ID identifies the worker by process ID in Gunicorn and by metrics port in Node.

Reserve the four metrics ports for that app. The examples bind to loopback. If your scraper needs another interface, set `METRICS_HOST` to a reachable address and restrict access to Prometheus.

### Gunicorn and Flask

Save this as `app.py`. Gunicorn imports it separately in each worker. Leave `--preload` off so each process creates its own registry, HTTP client and metrics listener after the fork. The worker binds the first free port in the range. A replacement reuses the freed port instead of calculating one from Gunicorn's increasing worker age.

```python
import errno
import os
import time
from threading import Thread
from wsgiref.simple_server import make_server

import httpx
from flask import Flask
from rpc_xray import CONTENT_TYPE, Transport, Xray

url = os.environ["RPC_URL"]
app = Flask(__name__)
metrics_app = Flask("metrics")
telemetry = Xray(probe_interval_seconds=0)
client = httpx.Client(transport=Transport(telemetry, chain="ethereum"), timeout=5)

@metrics_app.get("/metrics")
def metrics():
    return telemetry.metrics(), 200, {"Content-Type": CONTENT_TYPE}

host = os.getenv("METRICS_HOST", "127.0.0.1")

def serve_metrics():
    while True:
        for port in range(9470, 9474):
            try:
                server = make_server(host, port, metrics_app)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
            else:
                print(f"worker {os.getpid()} metrics {port}", flush=True)
                server.serve_forever()
        time.sleep(1)

Thread(target=serve_metrics, daemon=True).start()

@app.get("/block")
def block():
    payload = {"jsonrpc": "2.0", "id": os.getpid(), "method": "eth_blockNumber", "params": []}
    reply = client.post(url, json=payload)
    return reply.content, reply.status_code, {"Content-Type": "application/json"}
```

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'solidrpc-rpc-xray==0.4.5' httpx flask gunicorn
.venv/bin/gunicorn --workers 4 --bind 127.0.0.1:8000 app:app
```

### Node cluster

Save this as `cluster.mjs` and use Node.js 20 or later. The primary gives each replacement its predecessor's port. Using `cluster.worker.id` to calculate the port would eventually move a replacement outside the scrape list.

The application listener is shared. The metrics listener uses `exclusive: true` so two workers cannot silently share it.

```js
import cluster from "node:cluster";
import { createServer } from "node:http";
import { configure, metricsHandler, xray } from "@solidrpc/rpc-xray";

const url = process.env.RPC_URL;
if (!url) throw new Error("Set RPC_URL");

if (cluster.isPrimary) {
  function start(port) {
    const worker = cluster.fork({ METRICS_PORT: String(port) });
    worker.once("exit", (code) => {
      if (code === 2) process.exit(2);
      start(port);
    });
  }
  for (let port = 9480; port <= 9483; port++) start(port);
} else {
  const port = Number(process.env.METRICS_PORT);
  const host = process.env.METRICS_HOST || "127.0.0.1";
  configure({ probeIntervalSeconds: 0 });
  const rpc = xray(fetch, { chain: "ethereum" });
  const metrics = createServer(metricsHandler());
  metrics.on("error", (err) => {
    console.error("Metrics listener failed", port, err.code);
    process.exit(2);
  });
  metrics.listen({ port, host, exclusive: true }, () => {
    console.log("worker", process.pid, "metrics", port);
  });

  createServer(async (req, res) => {
    if (req.method !== "GET" || req.url !== "/block") {
      return res.writeHead(404).end();
    }
    try {
      const reply = await rpc(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: port, method: "eth_blockNumber", params: [] }),
        signal: AbortSignal.timeout(5000),
      });
      const body = await reply.text();
      res.writeHead(reply.status, { "content-type": "application/json" }).end(body);
    } catch {
      res.writeHead(502).end();
    }
  }).listen(8001, "127.0.0.1");
}
```

```sh
npm install @solidrpc/rpc-xray@0.4.5
node cluster.mjs
```

### Scrape every worker

For the [bundled stack](#start-the-monitoring-stack), put these groups in `stack/targets.yml`. Keep only the groups for the apps you run. The first group is Gunicorn and the second is Node. For Prometheus running directly on the same host, replace `host.docker.internal` with `127.0.0.1`.

```yaml
- targets:
    - host.docker.internal:9470
    - host.docker.internal:9471
    - host.docker.internal:9472
    - host.docker.internal:9473
- targets:
    - host.docker.internal:9480
    - host.docker.internal:9481
    - host.docker.internal:9482
    - host.docker.internal:9483
```

Check [Prometheus targets](http://localhost:9090/targets) for four **UP** targets per app. Call `curl http://127.0.0.1:8000/block` for Flask or `curl http://127.0.0.1:8001/block` for Node. After the next scrape, check `sum by (instance) (rpc_xray_requests_total{job="rpc-xray"})`. Each port should appear once it has served a call.

To check a restart, stop one worker by its logged PID. Look for a new PID on the same metrics port, confirm `rpc_xray_info{job="rpc-xray"}` is present for that instance and send more calls until its counter advances.

Keep the same four metrics ports during a Gunicorn `SIGHUP` reload. If all four are busy, a replacement worker serves requests while its metrics thread retries every second. Once a port is free, the worker exposes the calls it counted while waiting.

Add ports and update discovery if you increase the worker count. A restarted registry starts with fresh counters. Prometheus cannot recover calls made after a worker's last scrape and before it exited.

### Kubernetes

Use pod discovery or a PodMonitor to scrape each pod IP and metrics port directly. A load-balanced Service address as a single scrape target can hide replicas. With one worker per pod, every pod can use the same port. With several workers per pod, expose and discover every worker port on every pod. Bind the listeners to an interface reachable by Prometheus and limit access to the scraper.

## Add it with a coding agent

Paste this prompt into your coding agent, in your project:

```text
Integrate rpc-xray using https://github.com/SolidRPC/rpc-xray.

1. Read the root README and the README for the application's language.
   Find the existing HTTP JSON-RPC clients and a supported adapter.
2. Install the published package from the language’s registry with the existing
   package manager. Use a local package only when testing development changes.
3. Use the supported HTTP adapter without changing URLs, headers, retries,
   or timeouts. Explain any required call-site changes, including Rust's
   explicit reqwest response wrapper. Keep credentials out of code and logs.
4. Explain the probe budget for the installed version. In 0.4.5 all HTTP
   adapters check every 15 seconds by default and skip probes after a valid
   app head read on that URL and network within the interval. Allow 1 to 60
   seconds. For zero additional calls, supply the network and disable probes
   with probeIntervalSeconds: 0 in JavaScript, probe_interval_seconds=0 in
   Python, DisableProbes: true in Go or probe_interval_seconds: 0 in Rust.
   Explain missing head coverage if the app never reads the latest block.
   Python, Go and Rust 0.2.3 already use passive measurements.

5. Expose GET /metrics once per process using the same registry that wraps
   the client. In JavaScript, use serveMetrics for the shared registry or
   export your Xray instance's metrics(). Python and Rust export
   telemetry.metrics() through the application's HTTP server. Go exposes
   telemetry.Handler(). When serving raw metrics text, set Content-Type to
   text/plain; version=0.0.4; charset=utf-8 so Prometheus 3 accepts it.
   Check the process model. If several workers share an application port,
   give each worker a separate metrics listener and reuse its port after
   restart. Follow the Running several workers section in docs/guide.md.
6. Set the Prometheus host, port and metrics_path to the actual endpoint.
   For Docker, use host.docker.internal to reach the host, not localhost.
   Use docs/existing-stack.md for existing monitoring. Scrape each registry
   once and group workers by app and environment in one job. In Kubernetes,
   discover each pod IP and metrics port directly. A single load-balanced
   Service target can hide replicas. Verify that every target is UP,
   reports rpc_xray_info and counts its worker's application calls.
7. Run type checks and tests through the actual application client. Use
   local mock RPCs for failures, including compressed JSON-RPC errors,
   client timeouts, HTTP 429/500 with JSON-RPC bodies, and mixed batches.
   Check healthy traffic, missing head measurements, and no-incident
   dashboard states. Do not turn missing data into health. Verify that
   scraping metrics adds zero RPC calls and stop test apps afterward.
8. Report changed files, metrics URL, added RPC overhead, how to stop any
   example process, and clients that could not be wrapped.
```

## Start the monitoring stack

For an existing deployment, see [setup and compatibility](existing-stack.md), including the two flags for Prometheus 3.13.

Use Prometheus **3.16.0 or later** for the dashboards without flags. The bundled stack pins 3.16.0. [Prometheus 3.14](https://github.com/prometheus/prometheus/releases/tag/v3.14.0) made `first_over_time` stable. On [3.14](https://prometheus.io/docs/prometheus/3.14/feature_flags/) and [3.15](https://prometheus.io/docs/prometheus/3.15/feature_flags/), start Prometheus with `--enable-feature=promql-extended-range-selectors` for anchored `increase`. [3.16](https://prometheus.io/docs/prometheus/3.16/feature_flags/) enables both by default. These queries retain first observed failures across gaps and resets. Older query engines may reject them. Existing SDKs can keep exporting the same metrics.

The default target is `host.docker.internal:9464`. If your app uses a different address, edit `targets.yml` after cloning and before running Compose.

```bash
git clone https://github.com/SolidRPC/rpc-xray && cd rpc-xray/stack
docker compose up -d
```

Open [Grafana](http://localhost:3000) (set `GRAFANA_PORT` if 3000 is taken). The stack scrapes your app at `host.docker.internal:9464/metrics`. Start your instrumented app first, then confirm the target is **UP** at [Prometheus targets](http://localhost:9090/targets). If your metrics path differs, also set `metrics_path` in `stack/prometheus.yml`. Do not put RPC URLs or API keys in either file.

The bundled stack checks the targets file every 15 seconds. Allow another scrape for data. If the new target is missing from the targets page, your editor may have replaced the mounted file. Run `docker compose up -d --force-recreate prometheus` from the stack directory.

**Testing a single call?** Start the metrics endpoint before sending traffic. Wait for **UP**, then run [`rpc_xray_info` in Prometheus](http://localhost:9090/query?g0.expr=rpc_xray_info&g0.tab=1). Confirm your app’s job and instance return 1. Send the call, leave the exporter running through the next successful scrape and select **Last 5 minutes** in Grafana. If the app already sent traffic before its first scrape, send another call after this check. Totals can appear first. If **Traffic by method** or **Last chart sample** is empty, wait for the next chart interval and refresh. You do not need another call just to update a chart.

For a second local stack, put these overrides in its `stack/.env` and run `docker compose -p rpc-review up -d`. Use the same project name when stopping it. Give the second app its own metrics port and point its targets file there.

```dotenv
GRAFANA_PORT=3300
PROMETHEUS_PORT=9390
ALERTMANAGER_PORT=9393
RPC_XRAY_TARGETS=./targets.review.yml
```

For an app exposing metrics on port 9564, create `stack/targets.review.yml` before starting Compose.

```yaml
- targets: ["host.docker.internal:9564"]
```

Check [the second stack’s targets](http://localhost:9390/targets) and [Grafana](http://localhost:3300). For shared incident links, set `GRAFANA_EXTERNAL_URL=https://grafana.example.com` in the same file using your authenticated Grafana address. Recreate Alertmanager with `docker compose -p rpc-review up -d alertmanager`. The default localhost link works only on the machine running the stack.

Docker Desktop reaches the Mac or Windows host through `host.docker.internal`. On native Linux, bind the app metrics server to a Docker-reachable interface and restrict access, since the host gateway cannot reach loopback. See the [plain Node example](../examples/plain-node/README.md#scrape-with-prometheus).

Leave `SLACK_WEBHOOK_URL` unset to run without notifications. To enable Slack, set it in an ignored `stack/.env` file and recreate Alertmanager with `docker compose up -d --force-recreate alertmanager`.

To disable optional offer messages, set `offers: false` in JavaScript or Rust, `offers=False` in Python, or `DisableOffers: true` in Go. Incident alerts remain enabled.

To see both dashboards with sample traffic and scripted incidents before touching your own code:

```bash
(cd ../js && npm ci && npm run build)
RPC_XRAY_TARGETS=./targets.demo.yml docker compose --profile demo up -d
```

The demo uses only local mock servers. Its separate target file scrapes `demo:9464` instead of an absent host app. Stop it with `docker compose --profile demo down` before returning to the default app target. Stopping the monitoring stack does not stop your application or its RPC requests.

Open [Prometheus alerts](http://localhost:9090/alerts) to see the five incident rules. Expand a rule to inspect its threshold, hold time and provider labels. [Alertmanager](http://localhost:9093) shows the receiver for each firing alert.

### Checking recovery

**Alert cleared** means the rule stopped firing. Check recent successful calls and scrape health before treating the endpoint as recovered. A quiet app or a failed scrape can also clear the rule. The message gives the clearance time in UTC and the time spent firing. The bundled route waits 10 seconds before the first notification and groups updates every two minutes. A clearance can arrive almost two minutes after the rule clears. Click the message title to see **Incident history** for that network and provider. **Firing at range end** marks an incident that opened between the last plotted sample and the selected end time. The link starts ten minutes before the alert and ends at the current time while firing or at the recorded clearance time once resolved. The last red bar can touch the edge of a cleared chart. In the full dashboard, **History end** shows local time and its UTC offset. For example, `14:59:00 +01:00` matches `13:59:00 UTC` in Slack. Grafana needs access to the original Prometheus history.

Select **Check successful calls in the last 5 minutes** in a clearance message to open RPC Performance for the same provider and network. This link follows the current time. Compare **Successful calls**, **Est. errors** and **Request rate over time** with the clearance time. Check the [scrape target](http://localhost:9090/targets) if recent traffic is missing. Calls before clearance can still be in the five-minute view.

Successful calls can return a frozen block or arrive late. For all five incidents, the first link in the message body opens the matching threshold chart for the same provider and network. Firing messages show the 15 minutes before you open the link. Clearance messages preserve the 15 minutes ending at clearance, even when opened hours later. The same windows apply to **HTTP error codes**. To verify the endpoint after clearance, switch the chart to **Last 15 minutes** and check for fresh samples.

| Alert | What to check |
| --- | --- |
| Failing requests | **Check request failure rate** for a return to 5% or less. **HTTP error codes** breaks down 4xx and 5xx responses. A connection failure has no HTTP code, and a rate limit can arrive inside HTTP 200. |
| JSON-RPC errors | **Check JSON-RPC error rate** for a return to 5% or less. Check for provider errors and invalid replies even if HTTP requests succeeded. |
| Stale | **Check head age**. The age should drop below 180 seconds as blocks advance. |
| Lagging | **Check head lag**. The gap should return to 120 seconds or less. The comparison still uses the best measured head on the network in the same registry, even with one provider selected. |
| Slow | **Check p95 latency**. The line should return to one second or less. |

![Local Slack preview for a cleared lag alert with links to successful calls and head lag](../assets/slack-lag-resolved.png)

A gap in the chart leaves recovery unconfirmed. For a longer incident, open the title to see the full history and expand the time range on the threshold chart.

**Missing metrics.** After one minute without a successful scrape containing `rpc_xray_info`, `RpcXrayMetricsMissing` warns separately for each job and instance. It watches configured targets in `rpc-xray` and `rpc-xray-*` jobs from startup. It also tracks exporters previously observed under custom job names. Discovered targets warn individually. If all monitored targets disappear, one job warning lasts until a healthy replacement reports or the last observation ages out of the 24-hour window. Silence deliberately retired jobs during that window. For custom jobs that have never reported, extend the job matcher in the rule. A reachable idle exporter still exposes `rpc_xray_info`.

The default link uses localhost and `GRAFANA_PORT`. For teammates, set `GRAFANA_EXTERNAL_URL` to your shared Grafana base URL, including any path prefix. Keep anonymous local Grafana private. Recreate Alertmanager after changing the URL. `ALERTMANAGER_EXTERNAL_URL` controls Alertmanager’s own links separately. For standalone Alertmanager, replace every occurrence of `http://localhost:3000` in `alerts/alertmanager.yml` with your Grafana base URL before loading the configuration.

For a fresh installation, select **Last 5 minutes** so the first traffic is easy to see. Allow two scrapes plus a recording-rule evaluation for rate panels. Fleet rollups refresh every minute. Weekly charts use one sample per five-minute interval. Weekly comparisons need accumulated history. No data is not evidence of a healthy endpoint.

Already running Prometheus? [Merge these files into your existing stack](existing-stack.md).

| File | Use |
|---|---|
| [`alerts/rpc-xray.rules.yml`](../alerts/rpc-xray.rules.yml) | Recording and alert rules for Prometheus |
| [`alerts/rpc-xray.prometheusrule.yaml`](../alerts/rpc-xray.prometheusrule.yaml) | The same rules for the Prometheus Operator |
| [`alerts/alertmanager.yml`](../alerts/alertmanager.yml) | Alertmanager route and Slack messages |
| [`dashboards/rpc-xray.json`](../dashboards/rpc-xray.json) | RPC Performance, the default Grafana dashboard |
| [`dashboards/rpc-xray-errors.json`](../dashboards/rpc-xray-errors.json) | Errors and Incidents |

Select the same Prometheus datasource when importing both dashboards and keep their UIDs so the links between them work. If you already use the combined dashboard, back up any local edits before replacing it with RPC Performance.

## What you will see in the first hour

- Your success rate on real traffic.
- Every failed request, split by kind: HTTP errors, rate limits, timeouts, and errors hidden inside HTTP 200 answers.
- How old each provider's latest block is, and how far it lags behind your other providers.
- A Slack message when an incident opens and another when the rule clears. [See a firing alert and its recovery](#a-503-incident-from-firing-to-recovery).

## Incidents

See the [incident thresholds and traffic requirements](../README.md#incidents).

### A 503 incident, from firing to recovery

A local Node.js app called a simulated endpoint that began returning HTTP 503. The purple line shows the share of requests that failed over the preceding three minutes. The dashed line marks the 5% alert threshold. The rule fires after one minute above the threshold with more than 0.1 classified requests per second.

![Grafana shows the failure rate reaching 50%, then falling below the dashed 5% threshold shortly after 12:02 UTC.](../assets/alert-threshold.png)

**Slack notifications.** These previews use messages captured from Alertmanager during a separate local HTTP 503 test. Follow **HTTP error codes** to see how many responses returned 503.

![HTTP failure alert](../assets/slack-incident.png)

In a separate test the exporter stopped reporting while RPC failures continued. Monitoring raised a warning. A rule can clear when it runs out of samples, so check the scrape target and recent successes before assuming recovery.

![Missing metrics warning](../assets/slack-missing.png)

![Neutral alert clearance with the firing duration](../assets/slack-resolved.png)

To graph this rule in your own Grafana, plot `rpc_xray:transport_error_ratio:rate3m` for the affected chain and provider. Set the unit to **Percent (0.0 to 1.0)** and add a threshold at `0.05`. [Prometheus alert rules](../alerts/rpc-xray.rules.yml)

## Read the dashboards

Use the link at the top of either dashboard to switch views with the same network, provider and time range.

### RPC Performance

For accurate range totals, keep Prometheus at its default five-minute lookback (`--query.lookback-delta=5m`). A different lookback can give incorrect counts after a scrape gap. The bundled stack scrapes every 15 seconds. If scrapes are more than a minute apart, the total can miss up to one scrape interval at the start of the range. If a day of data loads slowly, select a shorter range or filter by network and provider.

Start in **Overview** and select a network, provider and time range. **Request rate** divides total calls by the full selected duration. For example, 600 calls in the last minute average 2 calls/s over five minutes, even if the app just started.

The SDK counts calls that reach the wrapped client. A viem retry can produce two attempts and a cache hit can produce none. Retries inside a requests adapter can hide intermediate failures. Compare these counts with your application operations and provider billing separately.

**Classification coverage** shows the share of observed calls with a known outcome. Even 100% coverage can exclude calls before the first baseline or after the last scrape. With 90 successes, 5 errors and 5 unverified calls, coverage is 95%. **Success rate** divides **Successful calls** by **Classified calls**, giving 90/95 or 94.74%. Unverified calls still contribute to traffic and HTTP counts.

**Cancelled calls** count toward traffic and classification coverage because we know the app stopped waiting. They contribute to neither side of the success or error ratios. For example, 90 successes and 10 cancellations give 100 observed calls, 100% coverage and 90 classified calls for a 100% success rate. With only cancellations there is no success rate. Latency and extra wait exclude cancelled calls. To see cancellations per second, use

```promql
sum by (chain, provider) (rate(rpc_xray_requests_total{outcome="cancelled"}[5m]))
```

When upgrading from 0.4.4, update both dashboards and the Prometheus rules before deploying SDKs that emit `cancelled`. Older queries can count the new outcome as an error or dilute failure rates. Previous samples retain their original labels.

Success stays neutral when coverage is partial or unknown. A low provider error rate also stays neutral with incomplete coverage. Success and coverage display `<100%` when rounding would hide a failure or an unverified call. Coverage and unverified counts are unavailable when the range includes older exporters or missing SDK metadata.

**Unmeasured** means there is no reliable starting value. If the first scrape already shows 100 calls, Grafana waits for another reading. A second reading of 115 means 15 observed calls. Two readings of 100 mean zero new calls. Totals can include a newer scrape before the next chart interval.

**Est. requests**, **Est. errors** and **HTTP classes · est.** use the same scrape boundaries. [Prometheus can look back five minutes by default](https://prometheus.io/docs/prometheus/latest/querying/basics/#staleness) for a sample before the range. The dashboards accept a starting reading only if it is less than one minute old and the series is still present. Otherwise they count changes from the first reading inside the range through the last scrape. This avoids counting a long gap as traffic in the selected range. With 15-second scrapes, if the first reading arrives 15 seconds into a five-minute range and the last lands at the end, the total covers 285 seconds. Calls near either boundary can fall on the other side of it.

The dashboards count each outcome over those boundaries. For example, 20 successes followed by 100 errors inside HTTP 200 in separate responses contribute 120 calls, 100 errors and 120 HTTP 200 responses. Rate charts and five-minute tables use their own rolling windows. After a gap, allow two readings for an existing counter before interpreting its rate.

When a new counter appears after an earlier successful scrape of the same target, the dashboard includes its first observed calls. For example, a first batch of 12 failures contributes 12 errors. Calls before monitoring started cannot reliably be assigned to the selected range. The same first-scrape check applies to decoded bytes and performance p95. Without a baseline, a flat positive failure or byte counter and a histogram with no measurable changes can show **Unmeasured**. Alert charts retain the exact rolling windows used by the rules. Keep the SDK’s `rpc_xray_info` series with matching `job` and `instance` labels so the queries can identify earlier scrapes. Short windows, restarts and gaps in collection can affect totals.

**Decoded bytes** estimates the total over the selected range. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage. **Bodies sized** shows the share over the selected range. The network table shows it as **Sized** over five minutes.

The **HTTP classes · est.** chart counts one response per HTTP exchange. A batch can have several RPC calls and one HTTP status. A timeout before headers counts as a failure and has no HTTP status. The traffic rankings count application calls, including individual batch members.

**Performance by network** shows calls per second, success, response bytes, block growth and p95 latency. The table covers the last five minutes of the selected range. Click a network to filter the dashboard and keep the time selection. **Status Code Distribution per Network** shows a bar for each network and exact HTTP code with its estimated response count, largest first. Select one network to see the mix of codes within it.

![HTTP 200, 429 and 503 responses on three networks in the local sample](../assets/network-status.png)

**Performance by provider** compares throughput, latency, success and response bytes. **With faults** counts providers with at least one provider-side failure. **Busiest provider** names the endpoint with the highest mean calls per second. **Slowest provider p95** names the endpoint with the highest 95th-percentile HTTP latency. **Highest error rate** names the endpoint with the largest share of classified calls ending in provider-side failures. All four follow the time range and filters. **Provider Load Distribution** counts application calls and **HTTP errors by provider** shows estimated response counts by provider, with separate bars for 4xx and 5xx. Scroll within the panel for additional rows. For JSON-RPC errors returned with HTTP 200, use **Error analytics**.

![Provider summaries during a simulated incident, with the busiest endpoint also reporting the highest error rate](../assets/provider-summaries.png)

![HTTP error counts by provider and status class for twelve simulated providers](../assets/provider-http-errors.png)

**Latest head and probes** separates data availability from freshness. **Measured** means the app has a recent observation, even if the height stayed flat. **Head age** turns red after 180 seconds without an advance. **No samples** under **Probes/s** means there is no measurable probe rate. An app that reads the latest block can keep head data current without sending a separate probe. A measured rate of zero means the counter stayed flat.

### Errors and Incidents

**Error analytics** groups failures by network, provider, method, outcome and exact HTTP status. The summary totals cover the selected range. Diagnostic tables marked **5m** use the final five minutes so you can see which endpoint is failing now. HTTP 429s and 503s have separate series. If two lines overlap in **Provider failures over time**, compare the last reported rate for each outcome in the legend.

In both five-minute tables, **Error %** divides **Failed calls** by **Classified**. Grafana rounds the displayed counts to whole calls. The percentage uses the unrounded estimates, so dividing the displayed numbers can give a slightly different result.

| Card | What it counts |
|---|---|
| Errors/s | All failed RPC calls, including request and contract errors, divided by the selected duration in seconds. For example, 30 errors in 5 minutes average 0.1 errors/s. |
| Provider error rate | Provider failures divided by classified calls. |
| Classified requests | Calls with a success or error outcome. Excludes `unverified` and `cancelled`. This is the denominator for Provider error rate. |
| Provider failures | Calls that hit an HTTP 4xx (excluding identified caller errors) or 5xx, a rate limit, a timeout, a network failure, a provider JSON-RPC error or an invalid response. A failed connection can have no HTTP status. |
| Caller errors | Calls the endpoint rejected because of the request or transaction, such as invalid parameters, a contract revert or insufficient funds. The SDK labels these `caller_error`. |
| Unverified | Calls whose outcome could not be determined. Check response sizes, compression support and whether the app finishes reading each reply. |
| Last chart sample | Time of the last sample in Provider failures over time, including zero. No samples means there is no plotted point. |
| Extra wait | Add up the time beyond the first second of each HTTP request except cancelled calls. Two parallel requests taking 3 seconds each contribute 4 seconds in total. A batch counts once. |

The **HTTP errors by code** chart shows how many HTTP errors returned each 4xx or 5xx code and its share of all HTTP errors. The chart includes 4xx responses classified as caller errors. HTTP 401 and 403 always count as provider failures, even if the body reports a caller mistake. Each batch has one HTTP response. Use **Observed errors by outcome** for timeouts and errors returned inside HTTP 200.

![Errors per second and provider error percentage with HTTP errors grouped by code during a simulated incident](../assets/provider-failures.png)

**Incidents.** The status card shows **Firing** if any selected incident is firing, then **Pending** if any is waiting for its hold time. Compare the two error charts with the dashed 5% line. The first counts HTTP failures, rate limits, timeouts and network failures. The second counts provider JSON-RPC errors and invalid responses, including failures inside HTTP 200. A rate limit inside HTTP 200 goes in the first chart. Each rule fires after its own three-minute ratio exceeds 5% for one minute at more than 0.1 classified calls/s. **Missing heads** means at least one selected app and provider lacks recent block data. **Quiet** means the rules evaluated without an open incident and the reporting targets have heads. A single measured provider still cannot establish peer lag. **Awaiting rules** means there is traffic but no incident check in the last hour. **No samples** means there was no matching request telemetry.

This local replay uses five simulated incidents across five endpoints. Head age and estimated lag crossed their thresholds. The block count stays neutral because the time represented by a block varies by network.

![Five firing incidents, head age and estimated lag in red, and the matching threshold charts](../assets/incidents-firing.png)

For a **Stale**, **Lagging**, or **Slow** incident, select its network and provider and open the matching chart under **Incidents**. Head lag in seconds uses the observed block rate and requires two measured providers on the same network in one registry. The adjacent block count gives context. An unmeasured head appears in a neutral color. The dashed lines mark 180 seconds since the last head advance, 120 seconds behind the best head, and 1 second of one-minute p95 latency. Stale fires on the first evaluation above its line. Lagging requires five continuous minutes above its line. Slow requires three. The SDKs add latency boundaries at 1.1, 1.25, 1.5, 1.75 and 2 seconds. This adds five series per active histogram. Upgrade all exporters contributing to the same histogram together. Use a time range after the rollout when comparing percentiles. Prometheus estimates p95 from latency buckets, so the value can differ from an individual request duration. The latency chart and Slow rule require more than 0.1 calls/s over three minutes after excluding cancellations. Unverified calls still contribute when their duration is measured.

![Local Grafana replay showing head age, head lag and p95 latency crossing their dashed alert thresholds and recovering](../assets/incident-thresholds.png)

**Fleet history** covers every chain and provider in the selected jobs. The trend card compares estimated failure counts across two seven-day periods. It shows **Need two weeks** until both periods have all 2,016 five-minute samples. It compares weekly failure counts, projects failures at the observed weekly rate and shows incident minutes over the last seven days. Check **Coverage · 7d** when a projection is missing. The rules refresh every minute and use one observation per five-minute interval, so an occasional missed evaluation can recover and older five-minute history still works. A missing interval blocks the dashboard forecast until it leaves the seven-day window. For gaps, check [Prometheus Rules](http://localhost:9090/rules) and `increase(prometheus_rule_evaluation_failures_total[1h])`. The bundled stack scrapes itself. An empty result means the query has no samples. Check [targets](http://localhost:9090/targets) or look for `prometheus_rule_evaluation_failures_total` directly in [Prometheus metrics](http://localhost:9090/metrics).

### Gaps in incident history

The incident rules run every 30 seconds. Grafana allows 15 more seconds for each check to finish. A newer check supersedes the previous alert state as soon as it arrives. Keep the browser and Prometheus clocks synchronized. Clock differences larger than the grace period can still cause false gaps.

With request samples present, **Rule gap** means the last check is at least 45 seconds old. Grafana looks back one hour for the latest recorded check, even when the ordinary Prometheus lookback is shorter. If it finds no check in that hour, the dashboard shows **Awaiting rules**. A break in history leaves recovery unconfirmed.

**Missed checks** counts missing 30-second intervals between the first and last checks recorded in the selected range. It needs two samples and counts each missing interval once across the entire rule group, regardless of provider filters. An ongoing gap appears in **Status** before it contributes to the count. The count updates when checks resume, provided the selected range still includes both sides of the gap. Zoom in to see short gaps between chart points.

In this local replay, two missed checks interrupt the red bar. The alert is still firing when the next check arrives.

![Incident history showing two amber rule gaps and the HTTP alert still firing](../assets/incident-gaps.png)

Check [Prometheus rules](http://localhost:9090/rules) for evaluation errors and [active alerts](http://localhost:9090/alerts) for current state. If Prometheus scrapes itself, inspect `prometheus_rule_group_iterations_missed_total` and `prometheus_rule_evaluation_failures_total` for the incident group. Check rule duration, host load, clock adjustments and suspended VMs. The counter reports scheduler skips, while Grafana counts missing stored samples. They can differ. Check the original signal and scrape health before treating a gap as a clearance.

## What it does to your requests

[Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) defines how the SDKs match IDs, validate results and classify errors.

The JavaScript fetch wrapper keeps its original pass-through behavior:

- The wrapped client returns exactly what the underlying client returns: the same promise, the same response, the same error.
- Any failure inside rpc-xray is swallowed and never reaches your code.
- Recording happens after your code has the response. Nothing is awaited on the request path.
- URLs, headers, bodies, retries and timeouts are never changed.
- Response inspection uses a bounded copy, up to 1 MiB by default. Larger answers keep their HTTP code and can be unverified.
- API keys never reach metrics or logs. SDK output uses the host and any non-default port. The supplied Prometheus jobs [group DNS names by domain](existing-stack.md#provider-names).
- rpc-xray makes no network calls except to the endpoints you already use. Nothing is sent to SolidRPC.

Python and Go wrap HTTP transports. They return the underlying response while observing bounded copies as your code reads its body. Rust provides an explicit reqwest response wrapper and an Alloy HTTP transport that observes the original status before decoding packets. These adapters do not add body reads, retries, or deadline changes. Read each SDK's body-consumption notes before using streaming clients. Metrics are available after consumption or closure. The shared [specification](../spec/README.md) describes these language boundaries.

JavaScript calls `eth_chainId` only when you omit `chain` (up to three attempts). It checks immediately and then every 15 seconds by default. Without recent application head reads, that costs about 173,000 calls per endpoint per 30 days.

For **zero additional RPC calls**, set `probeIntervalSeconds: 0` and supply an explicit `chain` to every wrapper. Disabling probes alone does not disable chain detection. Request counters and latency remain available. The wrapper measures head age from matching block-number and latest-block responses while observations remain fresh. The dashboard needs two measured providers on the same chain to show peer lag. Scraping `/metrics` itself never triggers RPC calls.

## Configuration

The following options apply to JavaScript. See the SDK guides for other languages.

| Option | Default | Meaning |
|---|---|---|
| `chain` | detected with `eth_chainId` | Chain label for this wrapped client |
| `probeIntervalSeconds` | `15` | Seconds between head probes, capped at 60. Set `0` to disable. |
| `maxBodyBytes` | `1048576` | Largest response body that is inspected |
| `valuePerRequest` | not set | Optional USD value per call exported as `rpc_xray_value_per_request_usd` |
| `revenuePerHour` | not set | Revenue per hour in USD, exported for your own panels |
| `offers` | `true` | Set to `false` to disable optional offer messages |
| `logger` | `console.info` | Reports metrics server startup failures even when offers are disabled. Also writes the one-time offer when enabled. |

## Development and release testing

Maintainers can prepare and publish releases with the [manual npm release workflow](../RELEASING.md). Its default mode validates and packages without publishing.

Python, Go, and Rust are versioned independently. Their CI jobs validate packages and examples but do not publish or create release tags. Release preparation for these languages is documented in [RELEASING.md](../RELEASING.md#python-go-and-rust).

The allowlists, buckets, and error patterns live in `spec/contract.json`. After changing it, run `python3 scripts/generate-contract.py`. All four languages run `spec/vectors.json` in CI. Generated copies are checked for drift.

### JavaScript package development

These steps are for contributors and pre-release testing. Application integrations use the npm package and import `@solidrpc/rpc-xray`.

To test changes before a release, build a local package from a checkout:

```bash
git clone https://github.com/SolidRPC/rpc-xray.git
cd rpc-xray/js
npm ci
npm pack
```

`npm pack` builds the package and creates `solidrpc-rpc-xray-0.4.5.tgz`, including its license. Install that tarball in a test app using its actual path:

```bash
npm install --no-save --package-lock=false /absolute/path/to/rpc-xray/js/solidrpc-rpc-xray-0.4.5.tgz
```

The application import stays `@solidrpc/rpc-xray`. The [plain Node example](../examples/plain-node/README.md#test-before-publication) and CI exercise this packaged build without requiring a published release.
