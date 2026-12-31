# rpc-xray

## See which RPC calls fail, how often and why.

Wrap your existing HTTP client and expose `/metrics`. rpc-xray records traffic, latency, HTTP status codes and JSON-RPC outcomes, including errors inside HTTP 200. JavaScript, Python, Go and Rust share the same Prometheus metrics, Grafana dashboards and incident rules.

## Quick start

[Install your SDK](#sdk-guides-and-specification) and replace `ethereum` with your network.

[Running several workers?](docs/guide.md#running-several-workers) A shared metrics port can hide requests and errors.

[Node.js](js/README.md#plain-fetch) with fetch. Keep the app running and call `rpcFetch`.

```js
import { xray, serveMetrics } from "@solidrpc/rpc-xray";
const rpcFetch = xray(fetch, { chain: "ethereum" });
await serveMetrics({ host: "127.0.0.1" });
```

Use loopback only when Prometheus shares the app’s network namespace. For a separate Docker container or Kubernetes pod, use `await serveMetrics()` to listen on `0.0.0.0:9464` and restrict access to your scraper.

[Python](python/README.md#integrate) with HTTPX and a Flask `app`. Use `import httpx` and `from rpc_xray import Xray, Transport, CONTENT_TYPE`.

```python
telemetry = Xray()
client = httpx.Client(transport=Transport(telemetry, chain="ethereum"))
@app.get("/metrics")
def metrics():
    return telemetry.metrics(), 200, {"Content-Type": CONTENT_TYPE}
```

[Go](go/README.md#integrate) with an existing `*http.Client` and `*http.ServeMux`. Import `rpcxray "github.com/SolidRPC/rpc-xray/go"` and wrap the client before first use.

```go
telemetry := rpcxray.New(rpcxray.Options{})
defer telemetry.Close()
client.Transport = &rpcxray.Transport{Xray: telemetry, Chain: "ethereum", Base: client.Transport}
mux.Handle("GET /metrics", telemetry.Handler())
```

[Rust](rust/README.md#axum-metrics-route) with reqwest and Axum. Use the linked `metrics_router` helper at startup. Run the last two lines for each request with the same registry.

```rust
let telemetry = solidrpc_rpc_xray::Xray::default();
let app = app.merge(metrics_router(telemetry.clone()));
let response = telemetry.execute(&client, request, "ethereum").await?;
let body = response.bytes().await?;
```

## Already have Prometheus and Grafana?

[Use your existing stack](docs/existing-stack.md). Add a scrape job per app and environment, load the rules and choose your datasource during import. Includes PodMonitor, ServiceMonitor and Alertmanager examples.

## Try the demo

Try both dashboards with simulated RPC traffic using Git, Node.js 20+, npm and Docker Compose. No RPC key or Slack webhook required.

```sh
git clone https://github.com/SolidRPC/rpc-xray.git
cd rpc-xray
(cd js && npm ci && npm run build)
cd stack
RPC_XRAY_TARGETS=./targets.demo.yml docker compose --profile demo up -d
```

Open [Grafana](http://localhost:3000) and check the demo target is **UP** in [Prometheus](http://localhost:9090/targets). Allow two scrapes for rates and several minutes for [alerts](http://localhost:9090/alerts). Stop the demo with `docker compose --profile demo down` from `stack`.

<a id="start-the-monitoring-stack"></a>
<a id="add-it-with-a-coding-agent"></a>

[Stack and Slack setup](docs/guide.md#start-the-monitoring-stack) | [Coding agent prompt](docs/guide.md#add-it-with-a-coding-agent) | [Prometheus 3.13 to 3.15 flags](docs/existing-stack.md#1-check-prometheus). Prometheus 3.16+ needs no flags.

### Head monitoring

By default, 0.4.5 checks each endpoint URL and network every **15 seconds**. Adapters skip `eth_blockNumber` if the app read a valid head there within the last interval. Without those reads, budget about **5,760 calls per day per endpoint** in each registry. Multiple providers, replicas or registries multiply that number. Probes have their own counters and do not enter application traffic, latency or error totals.

Choose **1 to 60 whole seconds**. The 60-second cap leaves time for delayed samples before observations expire at 120 seconds.

| SDK | Example interval | Disable scheduled probes |
|---|---|---|
| JavaScript | `probeIntervalSeconds: 30` | `probeIntervalSeconds: 0` |
| Python | `probe_interval_seconds=30` | `probe_interval_seconds=0` |
| Go | `ProbeIntervalSeconds: 30` | `DisableProbes: true` (zero interval selects the default) |
| Rust | `probe_interval_seconds: 30` | `probe_interval_seconds: 0` |

JavaScript can probe immediately, even if your first request reads the head. For zero extra calls, disable probes and supply `chain` to skip `eth_chainId` discovery.

Python, Go and Rust wait one interval before the first probe. A balance-only app can show **Missing heads** until that probe succeeds and Prometheus scrapes it. These SDKs do no network discovery. Rust takes an explicit chain argument. Python and Go use `unknown` when you omit the label. Set a distinct label for each network so Grafana and the lag comparison keep networks separate.

With probes off, successful `eth_blockNumber` and `eth_getBlockByNumber("latest", …)` calls still measure heads. Without a recent observation, Grafana shows **Missing heads** and leaves unavailable measurements unmeasured. Stale detection needs continued observations. Lag needs two measured providers on the same network in one registry and a measured block rate. Request errors and latency remain monitored.

<a id="configuration"></a>
<details>
<summary>JavaScript configuration</summary>

See the SDK guides for other languages.

| Option | Default | Meaning |
|---|---|---|
| `chain` | detected with `eth_chainId` | Chain label for this wrapped client |
| `probeIntervalSeconds` | `15` | Seconds between head probes, capped at 60. Set `0` to disable. |
| `maxBodyBytes` | `1048576` | Largest response body that is inspected |
| `valuePerRequest` | not set | Optional USD value per call exported as `rpc_xray_value_per_request_usd` |
| `revenuePerHour` | not set | Revenue per hour in USD, exported for your own panels |
| `offers` | `true` | Set to `false` to disable optional offer messages |
| `logger` | `console.info` | Receives metrics server startup errors and the optional offer line |

</details>

<a id="read-the-dashboards"></a>

## Screenshots

**RPC Performance** shows traffic across six simulated endpoints on three networks. HTTP status counts describe responses. Estimated errors include failed calls inside HTTP 200. [How range totals work](docs/guide.md#rpc-performance).

![rpc-xray traffic, status classes and request rates](assets/dashboard.png)

**Errors and Incidents** shows which providers crossed an alert threshold. In this local replay, head age, lag and latency recover after crossing their limits.

![Head age, lag and latency against their alert thresholds](assets/incident-thresholds.png)

These Slack previews show local Alertmanager messages for an HTTP 503 incident and a separate missing metrics test. Open the incident title for history. The threshold chart shows the latest 15 minutes while firing. In a clearance message, it shows the 15 minutes ending at the UTC clearance time. The link to [check recent successful calls](docs/guide.md#checking-recovery) stays live.

![HTTP failure alert](assets/slack-incident.png)

![Missing metrics warning](assets/slack-missing.png)

![Alert clearance and recovery checks](assets/slack-resolved.png)

## Incidents

Prometheus evaluates each network and provider separately.

| Incident | Opens when |
|---|---|
| Stale | No new block for 3 minutes |
| Lagging | More than 2 minutes of blocks behind your best source for 5 continuous minutes |
| Failing requests | More than 5% of classified requests over 3 minutes return HTTP 4xx (excluding identified caller errors) or 5xx, are rate limited, time out or never connect |
| JSON-RPC errors | More than 5% of classified requests over 3 minutes return a provider error or invalid JSON-RPC reply, excluding rate limits and caller errors |
| Slow | p95 latency above 1 second for 3 minutes |

- [Caller cancellations](spec/README.md#outcomes) count toward traffic. They add no latency samples and do not enter success or error rates. Client timeouts still count as failures.
- Recognized reverts, invalid parameters and rejected transactions count as `caller_error` on HTTP 2xx and 4xx except 401, 403 and 429. They do not count toward either failure-rate incident.
- A null receipt, an empty log list and a zero balance are valid answers. They count as `ok`.
- Both error rules require more than 0.1 classified calls/s and one continuous minute above the threshold. Unverified and cancelled calls cannot dilute a known failure or satisfy this traffic minimum.
- With one endpoint, peer lag is unavailable and head age measures staleness. With two or more endpoints on the same chain, lag shows which one is behind.

A separate warning reports missing SDK metrics. See the [dashboard guide](docs/guide.md#read-the-dashboards) for range totals, coverage, fleet history and how to investigate a [503 incident](docs/guide.md#a-503-incident-from-firing-to-recovery).

## Who maintains this

[SolidRPC](https://solidrpc.io) builds and maintains rpc-xray under [Apache-2.0](LICENSE). The SDKs make outbound calls only to your configured RPC endpoints. They send no telemetry to SolidRPC. Prometheus scrapes your app. If you configure Slack, Alertmanager sends notifications to your webhook.

The optional SolidRPC trial offer has two delivery paths.

- **Slack.** The fleet must project at least 100 million requests per 30 days from the last seven days, have a recorded incident in those seven days and have offers enabled on at least one exporter. All conditions must hold for one hour. The supplied route repeats an unchanged firing alert every 30 days. A new firing or lost notification history can send another message sooner.
- **Local log.** With one shared registry, the SDK logs at most once per process. Each registry checks every 10,000 calls after 24 hours. It requires the same projected volume for that registry and either at least 1% failed calls or a stale head observation. This check runs independently of Prometheus.

Disable offers on every registry to stop both paths. Use `offers: false` in JavaScript and Rust, `offers=False` in Python or `DisableOffers: true` in Go. [Offer details](spec/README.md#offer)

## SDK guides and specification

| Language | Supported integration | Package | Complete example |
|---|---|---|---|
| [JavaScript / TypeScript](js/README.md) | fetch, viem, ethers | [@solidrpc/rpc-xray 0.4.5 on npm](https://www.npmjs.com/package/@solidrpc/rpc-xray/v/0.4.5) | [Node.js](examples/plain-node/README.md) |
| [Python](python/README.md) | HTTPX sync and async, requests, web3.py HTTPProvider | [solidrpc-rpc-xray 0.4.5 on PyPI](https://pypi.org/project/solidrpc-rpc-xray/0.4.5/) | [Python](examples/plain-python/README.md) |
| [Go](go/README.md) | `net/http`, `go-ethereum` | [github.com/SolidRPC/rpc-xray/go v0.4.5](https://pkg.go.dev/github.com/SolidRPC/rpc-xray/go@v0.4.5) | [HTTP](examples/plain-go/README.md), [go-ethereum](examples/go-ethereum/README.md) |
| [Rust](rust/README.md) | reqwest 0.13, Alloy 2.x from 2.5 | [solidrpc-rpc-xray 0.4.5 on crates.io](https://crates.io/crates/solidrpc-rpc-xray/0.4.5) | [reqwest](examples/plain-rust/README.md), [Alloy](examples/alloy/README.md) |

<a id="development-and-release-testing"></a>

Read the [shared specification](spec/README.md), [reply classification](spec/README.md#outcomes), [changelog and versioned examples](CHANGELOG.md), [contribution guide](CONTRIBUTING.md) and [security policy](SECURITY.md).
