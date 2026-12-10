# go-ethereum with Prometheus

A complete `ethclient` app that reads `eth_blockNumber` from one existing endpoint at most once per second, serves its latest result at `/`, and exports `/metrics`. rpc-xray wraps the HTTP transport supplied to `rpc.DialOptions`. The application keeps using the usual `ethclient.BlockNumber` API.

This example requires Go 1.24 or newer because it uses go-ethereum v1.17.5. The SDK itself requires Go 1.23 and has no dependencies outside the standard library. This example is a separate module using the released Go SDK. [Installation guide](../../go/README.md)

Read a chunked body through EOF to confirm success and measure bytes. If you close early after decoding a complete JSON value, the transport can still classify an explicit error or observe a matching block head. A result stays `unverified` and the partial body contributes no bytes. [Go transport behavior](../../go/README.md)

## Install and run

From this example directory:

```bash
go mod download
mkdir -p ../../tmp
go build -o ../../tmp/rpc-xray-go-ethereum .
cp .env.example .env
chmod 600 .env
```

Edit `.env` with your existing endpoint and chain label. Quote values containing shell special characters and keep this ignored file local. Start the app from this directory:

```bash
set -a
. ./.env
set +a
../../tmp/rpc-xray-go-ethereum
```

The app listens on `127.0.0.1:9464`. With the pinned 0.2.3 SDK it sends only `eth_blockNumber`, with no chain discovery, head probes, application retries, or overlapping polls. Each call has a 4.5 second deadline. `/metrics` uses the same registry as the transport and adds no RPC requests. Head gauges come from the app's own `eth_blockNumber` answers, so stale-head and lag incidents work with no extra calls.

When testing the 0.3.0 source, the adapter checks every 15 seconds. It skips the probe while the app keeps reading valid heads from that endpoint and network. The one-second limit applies to application polling. See [probe settings](../../spec/README.md#head-probe) to opt out when integrating.

```bash
curl http://127.0.0.1:9464/
curl http://127.0.0.1:9464/metrics
```

The root endpoint returns `chain`, `status`, and `blockNumber`. A successful poll produces `status="ok"` and `rpc_xray_requests_total` with `method="eth_blockNumber"` and `outcome="ok"`. A failed poll changes the status to `error`, without printing the endpoint URL or upstream message.

Press Ctrl+C to stop. Shutdown cancels an in-flight request, stops polling, closes the metrics listener, and closes the RPC client. Stop the app when you no longer need its provider traffic.

## Check the metrics

After the first RPC response, check the HTTP status and measured response bytes at the default metrics port.

```sh
curl -fsS http://127.0.0.1:9464/metrics | grep -E '^rpc_xray_(http_responses|response_bytes)_total[{]'
```

With the [full monitoring stack](../../docs/guide.md#read-the-dashboards), open **RPC Performance** for traffic and response bytes. Switch to **Errors and Incidents** for failed calls per second and the HTTP error breakdown. A healthy endpoint can show only HTTP 200 and an empty HTTP error pie. JSON-RPC errors inside HTTP 200 appear under **Observed errors by outcome**.

## Integrate an existing client

The essential wiring in [main.go](main.go) is:

```go
telemetry := rpcxray.New(rpcxray.Options{})
httpClient := &http.Client{
    Transport: &rpcxray.Transport{
        Xray: telemetry,
        Chain: "ethereum",
        Base: http.DefaultTransport,
    },
    Timeout: 4500 * time.Millisecond,
}
rpcClient, err := rpc.DialOptions(ctx, rpcURL, rpc.WithHTTPClient(httpClient))
if err != nil {
    return err
}
client := ethclient.NewClient(rpcClient)
defer client.Close()
mux.Handle("GET /metrics", telemetry.Handler())
head, err := client.BlockNumber(ctx)
```

For an existing application, wrap its current transport and retain its headers, timeouts, and client options. The complete file includes imports, environment validation, server setup, polling, and signal handling. This adapter covers HTTP JSON-RPC, not WebSocket subscriptions.

If your app uses `rpcClient.BatchCallContext`, request counters record each logical batch item with its own outcome. One HTTP batch of three calls produces three request observations and one duration observation with `method="batch"`. Inspect each `rpc.BatchElem.Error`, since go-ethereum can return a nil batch-level error when individual items failed.

## Prometheus

In another terminal in this directory:

```bash
docker compose up -d
```

The matching [Prometheus config](prometheus.yml) scrapes `host.docker.internal:9464/metrics` every 15 seconds and loads the shared recording and alert rules. Docker Desktop on macOS and Windows reaches the host through this address. Open [Prometheus targets](http://localhost:9090/targets) and confirm `rpc-xray-go-ethereum` is **UP**. After two scrapes, query:

```promql
sum by (chain, provider) (rate(rpc_xray_requests_total[1m]))
```

A healthy endpoint approaches one request per second. The shared `rpc_xray:success_ratio:rate1h` rule becomes available after evaluation. Missing samples are not evidence of health.

On native Linux, set `HOST=0.0.0.0` or choose an interface Docker can reach. Restrict access with your firewall because the example has no HTTP authentication. A native Prometheus process on the same host can instead target `127.0.0.1:9464` and use an absolute local path to `alerts/rpc-xray.rules.yml`.

If you change `PORT`, update the Prometheus target. Other examples share port 9464, so run one at a time or assign separate ports. Set `PROMETHEUS_PORT=9091` if 9090 is occupied.

```bash
docker compose down
```

This stops Prometheus. Stop the app separately with Ctrl+C.

## Local verification

From this example directory:

```bash
go test -race ./...
go vet ./...
```

Tests use local HTTP fixtures and exercise real go-ethereum clients. They check preserved results and typed batch errors, per-item metrics, header preservation, credentials staying out of labels, no extra requests from metrics scrapes, `http.Client.Timeout`, and shutdown cancellation.

From the repository root, the shared example check builds on the binary created above:

```bash
python3 scripts/test-example.py go-ethereum
```

It verifies `/metrics`, recovery after an RPC error, request pacing, and SIGTERM shutdown without real provider credentials.

See [Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) for the shared outcome rules.
