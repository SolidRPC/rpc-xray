# rpc-xray for Go

A standard-library HTTP transport wrapper with Prometheus metrics. Go 1.23 or newer. No runtime dependencies outside the standard library.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-go). Then [connect your existing monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/docs/existing-stack.md) or [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

[net/http](#integrate) · [go-ethereum example](https://github.com/SolidRPC/rpc-xray/tree/main/examples/go-ethereum) · [Metrics and probes](#metrics-and-optional-probes)

## Monitoring

[Already have `/metrics`?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#already-have-metrics) Serve rpc-xray on a second path or combine compatible Prometheus text responses.

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

[Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) defines how the SDKs match IDs, validate results and classify errors.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

The module path is `github.com/SolidRPC/rpc-xray/go`. Install the tagged module with the Go CLI.

```bash
go get github.com/SolidRPC/rpc-xray/go@v0.4.5
```

Go module tags such as `go/v0.4.5` identify the SDK release. The examples at that tag can still depend on the previous version because we update their checksums after publication. Use the [verified examples for your release](https://github.com/SolidRPC/rpc-xray/blob/main/CHANGELOG.md).

Run this command from either Go example directory to check which SDK version it uses.

```bash
GOWORK=off go list -m github.com/SolidRPC/rpc-xray/go
```

To test an unreleased checkout, run the following in a disposable application module. Set `XRAY` to the repository root. Verify the replacement path in the binary and record the checkout commit because version strings can match a published release.

```bash
go mod edit -replace="github.com/SolidRPC/rpc-xray/go=$XRAY/go"
go mod tidy
go build -o sample .
go version -m sample
git -C "$XRAY" rev-parse HEAD
```

## Integrate

Import `rpcxray "github.com/SolidRPC/rpc-xray/go"`. In the function that runs your service, wrap your dedicated `*http.Client` before first use and register the handler on your `*http.ServeMux`.

```go
telemetry := rpcxray.New(rpcxray.Options{})
defer telemetry.Close()
client.Transport = &rpcxray.Transport{Xray: telemetry, Chain: "ethereum", Base: client.Transport}
mux.Handle("GET /metrics", telemetry.Handler())
```

For multiple networks, give each client its own chain label.

Use a replayable POST body such as `http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(payload))`. The transport skips requests without `GetBody`. Your `Base` middleware also processes scheduled probes. It can add headers after the probe filters run, so scope per-request headers to application calls.

```go
telemetry := rpcxray.New(rpcxray.Options{})
defer telemetry.Close()
clientFor := func(chain string) *http.Client {
    return &http.Client{
        Transport: &rpcxray.Transport{
            Xray: telemetry,
            Chain: chain,
            Base: http.DefaultTransport,
        },
        Timeout: 5 * time.Second,
    }
}
ethereum := clientFor("ethereum")
base := clientFor("base")
defer ethereum.CloseIdleConnections()
defer base.CloseIdleConnections()
mux.Handle("GET /metrics", telemetry.Handler())
```

Import `rpcxray "github.com/SolidRPC/rpc-xray/go"`, `net/http`, and `time`. Put this code in `main` or the function that runs your service, with your existing `http.ServeMux` named `mux`. Use `ethereum` and `base` for the corresponding calls. Both clients share a connection pool and one registry. For two providers on one network, use the same chain label and registry so lag can be measured. Preserve your transport and timeout settings. Close the registry once after the clients finish. A short-lived client factory would run the deferred close too early.

The standalone SDK requires Go 1.23 or later. The go-ethereum example uses Go 1.24 or later. For `go-ethereum`, pass the matching HTTP client to `rpc.DialOptions(ctx, url, rpc.WithHTTPClient(ethereum))`, then construct `ethclient.NewClient(rpcClient)`. JSON-RPC calls made by that client flow through the wrapper.

A valid `eth_getTransactionReceipt` response with `"result": null` counts as `ok`. The node answered that no receipt is available. The higher-level `ethclient.TransactionReceipt` method returns `ethereum.NotFound` for that answer.

The [complete go-ethereum example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/go-ethereum/README.md) includes a runnable `ethclient` app, `/metrics`, graceful shutdown, local integration tests, and matching Prometheus configuration. It uses a separate module, so the SDK itself keeps its standard-library-only dependency footprint.

The wrapper only inspects POST bodies that provide `Request.GetBody`. `http.NewRequest` supplies this for `bytes.Reader`, `bytes.Buffer`, and `strings.Reader`. Non-replayable streaming requests are skipped without consuming them. Responses retain their status, headers, and body bytes. The default inspection limit is 1 MiB per request or response body. The wrapper copies the response as the caller reads, without reading ahead. Always close response bodies. Separate [head probes](#metrics-and-optional-probes) run by default when your app has not read a valid head in 15 seconds. If your app only calls `eth_getBalance`, expect the first head after one probe interval and the next scrape. Use `rpcxray.Options{DisableProbes: true}` for zero extra calls.

Set `rpcxray.Options{MaxBodyBytes: 2 << 20}` to inspect up to 2 MiB per body. Larger requests are skipped and larger successful responses can be `unverified`. For a known response length within the limit, the wrapper reserves that many bytes up front. Raising the cap increases potential memory use for every concurrent response.

go-ethereum v1.17.5 drains the remaining HTTP body when closing a successful response. A custom JSON decoder can stop after the first value while chunks remain. For a trusted, bounded response you can finish reading with `_, err := io.Copy(io.Discard, resp.Body)` before closing. Check the error and keep application timeouts and size limits in place.

Read through EOF for chunked responses when you need confirmed success and body size. If `json.Decoder.Decode` returns a complete JSON value before close, the wrapper can still identify explicit RPC errors and a block head. Other calls remain `unverified` until completion. The wrapper never reads ahead. The wrapper preserves the original error. A returned `context.Canceled`, the matching cancellation cause or a legacy HTTP cancellation counts as `cancelled`. If one provider times out and its error cancels a shared context, only that provider records `timeout`. A sibling returning the same cancellation cause records `cancelled`. An independent connection reset or unexpected EOF still counts as `network`. Expired deadlines and client timeouts count as `timeout`. Other transport failures count as `network`. An HTTP error status already received takes precedence.

`rpc_xray_requests_total` counts logical JSON-RPC items. One batch HTTP exchange containing three calls increments this counter three times, with each item's method and outcome. The duration histogram records the exchange once with `method="batch"`. go-ethereum reports item failures on each `rpc.BatchElem.Error`, so a nil error from `BatchCallContext` does not mean every item succeeded. Instrumentation preserves this behavior.

## Metrics and optional probes

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome.

If a call fails before response headers arrive, rpc-xray records the RPC outcome without an HTTP status code. The latency histogram includes exchanges classified as `timeout` or `network` and excludes those classified as `cancelled`.

All metric names, labels, buckets, and outcomes follow the [shared specification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md). Unknown methods use `other`. Provider labels contain only host and non-default port. Paths, query strings, credentials, and upstream messages are never exported. A mutex protects concurrent requests and scrapes. Endpoint and series counts are bounded.

To disable offer logging and eligibility, construct the registry with `rpcxray.New(rpcxray.Options{DisableOffers: true})`. This corresponds to `offers: false` in JavaScript.

Supply `Chain`, otherwise it exports `unknown`. Set `ValuePerRequest` or `RevenuePerHour` pointers in `Options` to export the optional USD gauges.

The HTTP adapter checks each endpoint and network every 15 seconds. After each interval it sends `eth_blockNumber` only if the app has supplied no valid head during that interval. Set `ProbeIntervalSeconds: 30` for 30 seconds. Intervals above 60 seconds are capped. Set `DisableProbes: true` for passive measurement, including when credentials require per-request signatures. Stop polling with `Close()` on the registry. See [head monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#head-probe).

Application traffic can also measure freshness. A successful `eth_blockNumber` response or a block object returned by `eth_getBlockByNumber("latest", false)` or its full-transaction variant updates the head, head age, last-advance and lag gauges for that chain and provider. A batch entry counts too. Reading an application response adds no calls. Head gauges are exported while observations stay fresh, up to 120 seconds after the last one, so an app that stops polling does not raise a false stale-head incident. With one observed provider the raw lag gauge is zero, but Grafana marks peer lag unavailable. A second fresh provider on the same chain makes comparison possible. `ethclient.BlockNumber` sends `eth_blockNumber`, so most go-ethereum apps get head metrics with no change.

If scheduled probes are off and your app never reads the latest head, run a separate head probe through an unwrapped client and call `telemetry.RecordProbe(url, chain, &head)`, or `nil` on failure. Probe results are also counted in `rpc_xray_probe_requests_total`. With no head observations, head gauges are absent. Metrics scrapes do not send RPC requests.

For custom clients, `telemetry.Start(url, chain, requestBytes)` returns an optional observation with `Finish(status, responseBytes, failure)`. Supply an empty failure for HTTP responses or pass `timeout`, `network` or `cancelled`. `Finish` is nil-safe and records at most once.

## Test

From this directory:

```bash
go test -race ./...
go vet ./...
```

The [complete server example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/plain-go/README.md) includes polling, `/metrics`, shutdown, and a matching Prometheus configuration.
