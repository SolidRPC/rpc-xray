# RPC X-Ray for Go

A standard-library HTTP transport wrapper with Prometheus metrics. Go 1.23 or newer. No runtime dependencies outside the standard library.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-go). Then [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

## Monitoring

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

Version 0.2.3 rejects malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

Version 0.2.2 introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.

A successful reply needs `"jsonrpc": "2.0"`, a matching string or numeric ID and a `result` field. A null result is valid. A missing, null, mismatched or ambiguous ID counts as `rpc_error` on a result. Repeated fields in a request or reply envelope, or directly inside a result or error object, prevent a confirmed success and a passive head update. A reply also counts as `rpc_error` with both `result` and `error`, even when `error` is null. A single call expects an object and a batch expects an array. An explicit error with a missing or null ID can reject the entire request. HTTP and transport failures keep their own classifications. Use unique string IDs or safe integers for consistent matching across languages.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

The module path is `github.com/SolidRPC/rpc-xray/go`. Install the tagged module with the Go CLI.

```bash
go get github.com/SolidRPC/rpc-xray/go@v0.2.3
```

To test an unreleased checkout, run the following in a disposable application module. Set `XRAY` to the repository root. Verify the replacement path in the binary and record the checkout commit because version strings can match a published release.

```bash
go mod edit -replace="github.com/SolidRPC/rpc-xray/go=$XRAY/go"
go mod tidy
go build -o sample .
go version -m sample
git -C "$XRAY" rev-parse HEAD
```

Releases from this subdirectory require tags such as `go/v0.2.3`.

## Integrate

```go
telemetry := rpcxray.New(rpcxray.Options{})
client := &http.Client{
    Transport: &rpcxray.Transport{
        Xray: telemetry,
        Chain: "ethereum",
        Base: http.DefaultTransport,
    },
    Timeout: 5 * time.Second,
}
mux.Handle("GET /metrics", telemetry.Handler())
```

Import `rpcxray "github.com/SolidRPC/rpc-xray/go"`, `net/http`, and `time`. Wrap your existing transport and preserve your client settings. For `go-ethereum`, pass this HTTP client to `rpc.DialOptions(ctx, url, rpc.WithHTTPClient(client))`, then construct `ethclient.NewClient(rpcClient)`. JSON-RPC calls made by that client flow through the wrapper.

The [complete go-ethereum example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/go-ethereum/README.md) includes a runnable `ethclient` app, `/metrics`, graceful shutdown, local integration tests, and matching Prometheus configuration. It uses a separate module, so the SDK itself keeps its standard-library-only dependency footprint.

The wrapper only inspects POST bodies that provide `Request.GetBody`. `http.NewRequest` supplies this for `bytes.Reader`, `bytes.Buffer`, and `strings.Reader`. Non-replayable streaming requests are skipped without consuming them. Responses retain their status, headers, and body bytes. The body wrapper copies at most 1 MiB as the caller reads, with no read-ahead or extra network calls. Always close response bodies.

go-ethereum v1.17.5 drains the remaining HTTP body when closing a successful response. A custom JSON decoder can stop after the first value while chunks remain. For a trusted, bounded response you can finish reading with `_, err := io.Copy(io.Discard, resp.Body)` before closing. Check the error and keep application timeouts and size limits in place.

Read through EOF for chunked responses when you need confirmed success and body size. If `json.Decoder.Decode` returns a complete JSON value before close, the wrapper can still identify explicit RPC errors and a block head. Other calls remain `unverified` until completion. The wrapper never reads ahead. Read errors retain the original exception and count as `network` or `timeout` unless an HTTP error already determines the outcome.

`rpc_xray_requests_total` counts logical JSON-RPC items. One batch HTTP exchange containing three calls increments this counter three times, with each item's method and outcome. The duration histogram records the exchange once with `method="batch"`. go-ethereum reports item failures on each `rpc.BatchElem.Error`, so a nil error from `BatchCallContext` does not mean every item succeeded. Instrumentation preserves this behavior.

## Metrics and optional probes

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome. A failure before headers produces only an RPC outcome.


All metric names, labels, buckets, and outcomes follow the [shared specification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md). Unknown methods use `other`. Provider labels contain only host and non-default port. Paths, query strings, credentials, and upstream messages are never exported. A mutex protects concurrent requests and scrapes. Endpoint and series counts are bounded.

To disable offer logging and eligibility, construct the registry with `rpcxray.New(rpcxray.Options{DisableOffers: true})`. This corresponds to `offers: false` in JavaScript.

The SDK adds no RPC calls. It does not discover chain IDs or schedule probes. Supply `Chain`, otherwise it exports `unknown`. Set `ValuePerRequest` or `RevenuePerHour` pointers in `Options` to export the optional USD gauges.

Head freshness comes from traffic you already send. A successful `eth_blockNumber` response or a block object returned by `eth_getBlockByNumber("latest", false)` or its full-transaction variant updates the head, head age, last-advance and lag gauges for that chain and provider. A batch entry counts too. No extra request is made. Head gauges are exported while observations stay fresh, up to 120 seconds after the last one, so an app that stops polling does not raise a false stale-head incident. With one observed provider, lag is zero. A second fresh provider on the same chain makes comparison possible. `ethclient.BlockNumber` sends `eth_blockNumber`, so most go-ethereum apps get head metrics with no change.

If your app never reads the latest head, run a separate head probe through an unwrapped client and call `telemetry.RecordProbe(url, chain, &head)`, or `nil` on failure. Probe results are also counted in `rpc_xray_probe_requests_total`. With no head observations, head gauges are absent. Metrics scrapes do not send RPC requests.

For custom clients, `telemetry.Start(url, chain, requestBytes)` returns an optional observation with `Finish(status, responseBytes, failure)`. Supply an empty failure for HTTP responses or `timeout` / `network`. `Finish` is nil-safe and records at most once.

## Test

From this directory:

```bash
go test -race ./...
go vet ./...
```

The [complete server example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/plain-go/README.md) includes polling, `/metrics`, shutdown, and a matching Prometheus configuration.
