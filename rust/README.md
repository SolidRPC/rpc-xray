# rpc-xray for Rust

Prometheus metrics for reqwest 0.13 and Alloy 2.x HTTP JSON-RPC clients starting at 2.5. Rust 1.94.1 or newer.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-rust). Then [connect your existing monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/docs/existing-stack.md) or [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

[reqwest](#reqwest) · [Axum metrics route](#axum-metrics-route) · [Alloy](#alloy) · [Metrics and probes](#metrics-and-optional-probes)

## Monitoring

[Already have `/metrics`?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#already-have-metrics) Serve rpc-xray on a second path or combine compatible Prometheus text responses.

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

[Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) defines how the SDKs match IDs, validate results and classify errors.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

The crate name is `solidrpc-rpc-xray` and the import is `solidrpc_rpc_xray`. Install a released version from crates.io with Cargo.

```bash
cargo add solidrpc-rpc-xray
```

The [complete reqwest example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/plain-rust/README.md) uses the crate from crates.io and exposes its metrics through an HTTP server.

## reqwest

Add the direct dependencies used below to your app. Enable `gzip` if your endpoint compresses replies. With that feature enabled, reqwest normally decodes gzip automatically. Check that your client has not disabled decoding with `.no_gzip()`. Still-compressed bytes cannot establish a successful JSON reply. For example, if four HTTP responses arrive and only one body is measured, the HTTP response counter rises by four, the sized response counter rises by one and **Bodies sized** shows 25%.

```toml
[dependencies]
solidrpc-rpc-xray = "0.4.5"
reqwest = { version = "0.13", default-features = false, features = ["json", "rustls", "gzip"] }
serde_json = "1"
```

```rust,no_run
use solidrpc_rpc_xray::Xray;

async fn call(telemetry: &Xray, client: &reqwest::Client, url: &str) -> Result<serde_json::Value, Box<dyn std::error::Error + Send + Sync>> {
    let request = client.post(url).json(&serde_json::json!({
        "jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []
    })).build()?;
    let response = telemetry.execute(client, request, "ethereum").await?;
    response.json().await
}
```

Create `let telemetry = Xray::default();` once at application startup. Pass `&telemetry` to every call and expose its `metrics()` at `GET /metrics` using `solidrpc_rpc_xray::CONTENT_TYPE`. Clones share the same registry.

`execute` uses your existing client and request unchanged. It returns an explicit `solidrpc_rpc_xray::Response` wrapper, with `status()`, `headers()`, and `url()` available through dereferencing. Consume it through `bytes()`, `json()`, `chunk()`, or `bytes_stream()`. Transport and body errors remain the original reqwest errors. `json()` returns a boxed transport or serde error. The wrapper does not provide every consuming method on reqwest's Response.

When streaming, read until `chunk()` returns `None` if you need a confirmed outcome and measured size. A parser can finish before the body ends. Dropping the response at that point can leave the call `unverified`. This example counts consumed bytes without storing the body.

```rust,no_run
async fn consume(mut response: solidrpc_rpc_xray::Response) -> Result<usize, reqwest::Error> {
    let mut size = 0;
    while let Some(bytes) = response.chunk().await? {
        size += bytes.len();
    }
    Ok(size)
}
```

Only buffered POST bodies are observed. Response bytes are copied as consumed up to 1 MiB by default. Oversized or unread responses can be `unverified`. The wrapper does not read ahead, retry application calls or change timeouts. Dropping an in-flight reqwest or Alloy future before headers counts as `cancelled`. Dropping the response during a pending read also counts as `cancelled` unless an HTTP error status already determines the outcome. Dropping an unread response without a pending read can leave a call `unverified`. An outer `tokio::time::timeout` that drops the future looks like cancellation. Set a reqwest timeout to record `timeout` when the client expires the request. This SDK does not install a panic hook or catch application panics.

**Background calls.** By default, every 15 seconds the registry sends `eth_blockNumber` to each endpoint and network where the app has not read a valid head during that interval. These calls use a [separate probe client](#metrics-and-optional-probes). If your app configures authentication on the client, configure that client too. For zero extra RPC calls, create one passive registry instead of `Xray::default()` and share its clones.

```rust
use solidrpc_rpc_xray::{Options, Xray};

let telemetry = Xray::new(Options {
    probe_interval_seconds: 0,
    ..Options::default()
});
```

Call `telemetry.close()` once at shutdown. Closing any clone stops probes for the shared registry. Dropping an application HTTP client alone does not stop them.

### Axum metrics route

For an Axum 0.8 service, add `axum = "0.8"` to your dependencies. Merge `metrics_router(telemetry.clone())` into the app that serves HTTP. Pass the same registry to your RPC calls.

```rust
use axum::{extract::State, http::header, response::IntoResponse, routing::get, Router};
use solidrpc_rpc_xray::{Xray, CONTENT_TYPE};

async fn metrics(State(telemetry): State<Xray>) -> impl IntoResponse {
    ([(header::CONTENT_TYPE, CONTENT_TYPE)], telemetry.metrics())
}

fn metrics_router(telemetry: Xray) -> Router {
    Router::new().route("/metrics", get(metrics)).with_state(telemetry)
}
```

With the helper above, merge the route into an Axum router at startup. Reuse the same registry for each built reqwest request. The last two lines run in your async call path.

```rust
let telemetry = solidrpc_rpc_xray::Xray::default();
let app = app.merge(metrics_router(telemetry.clone()));
let response = telemetry.execute(&client, request, "ethereum").await?;
let body = response.bytes().await?;
```

## Alloy

Cargo accepts compatible versions from 2.5 up to, but excluding, 3.0 for `version = "2.5"`. Check `cargo tree -p alloy` for the version in your build.

Run `cargo add solidrpc-rpc-xray --features alloy` and use `XrayHttp` as the HTTP transport. This feature includes reqwest support, including when default features are disabled. It uses the reqwest client you already configured. Provider calls remain unchanged.

```toml
[dependencies]
alloy = { version = "2.5", default-features = false, features = ["providers", "rpc-client", "reqwest-rustls-tls"] }
solidrpc-rpc-xray = { version = "0.4.5", features = ["alloy"] }
reqwest = { version = "0.13", default-features = false, features = ["json", "rustls"] }
```

```rust,no_run
use alloy::{providers::ProviderBuilder, rpc::client::ClientBuilder};
use solidrpc_rpc_xray::{Xray, XrayHttp};

fn integrate(existing_http: reqwest::Client, url: reqwest::Url, telemetry: &Xray) -> impl alloy::providers::Provider {
    let transport = XrayHttp::new(existing_http, url, telemetry.clone(), "ethereum");
    let is_local = transport.guess_local();
    let client = ClientBuilder::default().transport(transport, is_local);
    ProviderBuilder::new().connect_client(client)
}
```

Create `let telemetry = Xray::default();` once. Pass `&telemetry` to `integrate` for both Ethereum URLs so lag compares the two providers. Expose the same `telemetry.metrics()` at `/metrics` and close the registry once after both providers finish. The [complete Alloy example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/alloy/README.md) includes the provider, HTTP server, shutdown handling, and matching Prometheus configuration. Its build and mock integration test run in CI.

For example, consider two HTTP 429 replies with `Retry-After: 7`. With a JSON-RPC invalid-params error, Alloy can return only code `-32602`. With a plain-text body it can report the seven-second retry delay. Both increment `rpc_xray_http_responses_total{status_code="429"}` and `rpc_xray_requests_total{outcome="rate_limited"}`.

`XrayHttp` observes HTTP status before Alloy decodes JSON-RPC errors. HTTP 400 can carry a recognized `caller_error`. HTTP 500 is `http_error` and HTTP 429 is `rate_limited`, even when the body is a valid JSON-RPC error or success packet. The packets and errors returned to Alloy callers match its HTTP transport, including error bodies and `Retry-After`. Inspection is bounded by `max_body_bytes`. Like Alloy's HTTP transport, it reads the full response body for decoding, with no additional reads for telemetry. Application calls keep your client settings. Head probes use the separate client described below.

Check the application result separately. Alloy can reject a valid null result when the requested Rust type requires a value. A mismatched reply ID can also fail telemetry validation even if the caller accepts the payload. Use unique string IDs or plain safe integers.

Use this transport once per request path. Do not also wrap the same request with `Xray::execute` or another rpc-xray adapter. If you add Alloy retry or fallback layers through `ClientBuilder`, the transport measures each attempt that reaches it. Retries or redirects configured inside the existing reqwest client remain one transport operation. Subscriptions and WebSocket traffic are outside this HTTP transport's scope.

The unreleased `XrayLayer` packet adapter has been replaced by `XrayHttp`. Packet-level instrumentation cannot preserve HTTP status precedence because Alloy can discard the status when decoding an error body.

## Metrics and optional probes

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome.

If a call fails before response headers arrive, rpc-xray records the RPC outcome without an HTTP status code. The latency histogram includes exchanges classified as `timeout` or `network` and excludes those classified as `cancelled`.

The [shared contract](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md) supplies the same labels, buckets, and outcomes as the other SDKs. Unknown methods use `other`. Provider labels contain only the host and any non-default port. Endpoint and metric-series counts are bounded.

Duration runs through completion, read failure or drop, excluding calls classified as `cancelled`. Consume or drop the response promptly. Fully captured HTTP error bodies also contribute to response bytes.

Supply a chain label explicitly. `Options` accepts `probe_interval_seconds`, `max_body_bytes`, `value_per_request`, `revenue_per_hour`, `offers`, and `logger`.

**Upgrading Rust from 0.3.x?** Background probes use a separate reqwest client and reject all redirects. Set the endpoint to its final URL. Request-level authentication headers are copied from the latest call. If your application relies on custom DNS, proxy settings, TLS roots, client certificates or client-level default headers, configure the probe client with the same settings before observing traffic, or use passive measurement. For example, if `http_settings()` returns your application's configured `reqwest::ClientBuilder`, construct the registry with `Xray::with_probe_client_builder(Options::default(), http_settings())?`. The SDK applies the no-redirect policy to that builder.

For each endpoint URL and network, the first HTTP 401, 403 or 3xx probe response triggers one diagnostic through `Options::logger` or stderr. The message identifies the provider by host and optional port and omits the URL path and query. If the default probe client fails to initialize, the registry reports the cause once and suggests `Xray::with_probe_client_builder`. An explicit builder returns initialization errors directly. Subsequent probe failures continue to increment `rpc_xray_probe_requests_total{result="error"}`.

For an API key configured through reqwest's `default_headers`, use one settings function for both clients.

```rust,no_run
use reqwest::{header::HeaderMap, Client};
use solidrpc_rpc_xray::{Options, Xray};

fn clients(headers: HeaderMap) -> Result<(Client, Xray), reqwest::Error> {
    let settings = || Client::builder().default_headers(headers.clone());
    let app = settings().build()?;
    let telemetry = Xray::with_probe_client_builder(Options::default(), settings())?;
    Ok((app, telemetry))
}
```

To check probe authentication locally, set `probe_interval_seconds: 1` in the options above and make an `eth_getBalance` call through the wrapper. Keep the registry open for two intervals and check `rpc_xray_probe_requests_total`. A successful application head read can suppress a scheduled probe, so use a balance read for this check.

The HTTP adapter checks each endpoint and network every 15 seconds. After each interval it sends `eth_blockNumber` only if the app has supplied no valid head during that interval. Set `probe_interval_seconds: 30` for 30 seconds. Intervals above 60 seconds are capped. Set `probe_interval_seconds: 0` for passive measurement, including when credentials require per-request signatures. Stop polling with `close()` on the registry. See [head monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#head-probe).

Application traffic can also measure freshness. A successful `eth_blockNumber` response or a block object returned by `eth_getBlockByNumber("latest", false)` or its full-transaction variant updates the head, head age, last-advance and lag gauges for that chain and provider. A batch entry counts too. Reading an application response adds no calls. Head gauges are exported while observations stay fresh, up to 120 seconds after the last one, so an app that stops polling does not raise a false stale-head incident. With one observed provider the raw lag gauge is zero, but Grafana marks peer lag unavailable. A second fresh provider on the same chain makes comparison possible. Alloy's `get_block_number` sends `eth_blockNumber`, so most Alloy apps get head metrics with no change.

If scheduled probes are off and your app never reads the latest head, call `telemetry.record_probe(url, chain, Some(head))`, or `None` on failure, after a separate unwrapped probe. Probe results are also counted in `rpc_xray_probe_requests_total`. With no head observations, head gauges remain absent. Scraping metrics never contacts an RPC endpoint.

## Test and package

From this directory:

```bash
cargo test --all-features
cargo clippy --all-targets --all-features -- -D warnings
cargo package --allow-dirty
```

Tests use shared vectors and local mocks. `cargo package` validates a distributable crate without publishing it.
