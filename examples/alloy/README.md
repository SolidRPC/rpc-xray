# Alloy with Prometheus

An Alloy app that reads `eth_blockNumber` from one endpoint at most once per second, serves its latest result at `/`, and exports `/metrics`. It uses the published Rust SDK. [Installation guide](../../rust/README.md)

It builds the normal Alloy provider around `XrayHttp`, using the app's existing reqwest client. The transport records HTTP status before Alloy decodes the body, so HTTP 429 remains `rate_limited` even when the JSON-RPC body contains an invalid-params error. It preserves Alloy's returned packets and errors.

The `"2.5"` requirement allows newer compatible 2.x versions, including 2.8.0. Use `cargo tree -p alloy` to check your build.

## Install and run

From this example directory:

```bash
cargo build --locked
cp .env.example .env
chmod 600 .env
```

Edit `.env` with your existing RPC endpoint and its chain label. Quote values containing shell special characters. Keep this ignored file local. Run from this directory:

```bash
set -a
. ./.env
set +a
./target/debug/rpc-xray-alloy-example
```

The app listens on `127.0.0.1:9464` by default. Polls do not overlap and requests time out after 4.5 seconds. The example disables reqwest retries and redirects. There are no application retries. Metrics scrapes add zero RPC requests. Successful `eth_blockNumber` replies update head freshness. Lag detection requires a second observed provider on the same network.

The 0.4.5 adapter checks every 15 seconds. It sends an extra `eth_blockNumber` only if the app has supplied no valid head for that endpoint and network during the interval. The one-second limit applies to application polling. See [probe settings](../../spec/README.md#head-probe) to opt out when integrating.

```bash
curl http://127.0.0.1:9464/
curl http://127.0.0.1:9464/metrics
```

Expect JSON with `status`, `chain`, and `blockNumber` at `/`. After a successful poll, `/metrics` includes `rpc_xray_requests_total` with `outcome="ok"`. Upstream errors produce `status="error"` without printing upstream messages or endpoint credentials.

Press Ctrl+C to stop. Shutdown stops polling and closes the HTTP listener. Shutdown cancels an in-flight request. Do not leave the example running when you no longer need its RPC traffic.

## Check the metrics

After the first RPC response, check the HTTP status and measured response bytes at the default metrics port.

```sh
curl -fsS http://127.0.0.1:9464/metrics | grep -E '^rpc_xray_(http_responses|response_bytes)_total[{]'
```

With the [full monitoring stack](../../docs/guide.md#read-the-dashboards), open **RPC Performance** for traffic and response bytes. Switch to **Errors and Incidents** for failed calls per second and the HTTP error breakdown. A healthy endpoint can show only HTTP 200 and an empty HTTP error pie. JSON-RPC errors inside HTTP 200 appear under **Observed errors by outcome**.

If the app prints a block but rpc-xray reports `rpc_error`, check the reply ID. Alloy can accept a result whose ID differs from the request. The [classification rules](../../spec/README.md#outcomes) require a match.

## Prometheus

In another terminal in this directory:

```bash
docker compose up -d
```

The matching [Prometheus config](prometheus.yml) scrapes `host.docker.internal:9464/metrics` every 15 seconds and loads the shared recording and alert rules. Docker Desktop on macOS and Windows can reach the host through this address. Open [Prometheus targets](http://localhost:9090/targets) and confirm `rpc-xray-alloy` is **UP**. Allow two scrapes, then query:

```promql
sum by (chain, provider) (rate(rpc_xray_requests_total[1m]))
```

A healthy endpoint approaches one request per second. The shared `rpc_xray:success_ratio:rate1h` recording rule becomes available after a rule evaluation. Missing data is not a healthy result.

On native Linux, set `HOST=0.0.0.0` or bind to an interface Docker can reach. Restrict access with your firewall because the example has no HTTP authentication. A native Prometheus process on the same host can use `127.0.0.1:9464`, with an absolute local path to `alerts/rpc-xray.rules.yml`.

If you change `PORT`, update `prometheus.yml`. All language examples use port 9464 by default, so run one at a time or assign different ports. Set `PROMETHEUS_PORT=9091` if 9090 is occupied. The full [Grafana stack](../../stack) can scrape the same endpoint instead of this example's Prometheus.

```bash
docker compose down
```

Stopping Prometheus does not stop the app. Stop the app separately with Ctrl+C.

## Local verification

The repository CI starts this example against a local mock RPC server, checks `/metrics` and request pacing, and confirms shutdown stops traffic. It never uses real provider credentials.

See [Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) for the shared outcome rules.
