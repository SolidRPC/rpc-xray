# rpc-xray specification

Every language package implements this contract and passes `vectors.json`. Alert rules and dashboards depend only on what is written here.

## Pass-through rules

1. Request URLs, headers, and bodies are preserved. Adapters do not add retries or change timeouts. JavaScript returns the original promise and response. Python and Go preserve response values and errors while wrapping the body stream. Rust reqwest uses an explicit response adapter. The Alloy HTTP transport uses the existing reqwest client and preserves Alloy response packets and errors while retaining the HTTP status for metrics.
2. Telemetry parsing or recording failures do not replace application results. A poisoned Rust registry is skipped. Native runtime failures such as allocation failure or application panics are not intercepted.
3. No extra network reads are awaited to collect telemetry. JavaScript observes a cloned response asynchronously. Python, Go, and Rust reqwest observe bytes as the caller consumes them. Alloy observes the body read required by its HTTP transport before decoding it into packets. Bounded local parsing and counter updates add some CPU work to these native adapters.
4. The URL, method, headers and body of a request are never changed.
5. The default inspection limit is 1 MiB of decoded body data. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Go can recognize an explicit error in a complete JSON value before EOF. A success requires completion. Streaming requests that cannot be copied safely are skipped. Python preserves native decoding exceptions and records malformed compressed replies as RPC errors when no HTTP error takes precedence.
6. Only JSON-RPC requests are recorded: a POST whose body is a JSON object or array carrying `method`.
7. No network calls are made except to the endpoints the application already calls.
8. Credentials never appear in metrics or logs. The SDK `provider` label is the URL host, including any non-default port. The supplied Prometheus jobs [group hosts by domain](../docs/existing-stack.md#provider-names) after collection.

## Outcomes

One outcome per JSON-RPC call. A batch yields one outcome per entry.

| Outcome | Meaning |
|---|---|
| `ok` | Inspected JSON-RPC result, including a valid null result |
| `unverified` | No definitive outcome, for example an unread, oversized or still-encoded reply |
| `http_error` | HTTP 5xx or HTTP 4xx except 429 and identified caller errors |
| `rate_limited` | HTTP 429, or an HTTP 2xx JSON-RPC error that says the caller was throttled |
| `rpc_error` | HTTP 2xx carrying a JSON-RPC error that is the provider's fault, or a body that is not valid JSON-RPC |
| `caller_error` | HTTP 2xx or 4xx (except 401, 403 and 429) carrying a JSON-RPC error caused by the request itself, such as a revert, invalid parameters, an unknown method, a rejected transaction |
| `timeout` | A transport timeout or expired request deadline, including during a response-body read |
| `cancelled` | The application stopped waiting before the exchange finished, including during an observed body read |
| `network` | A transport operation failed for another reason, including an inspected response-body read in native adapters |

A successful reply needs `"jsonrpc": "2.0"`, a matching string or numeric ID and a `result` field. A null result is valid. A missing, null, mismatched or ambiguous ID counts as `rpc_error` on a result. Repeated fields in a request or reply envelope prevent a confirmed success and a passive head update. A reply also counts as `rpc_error` with both `result` and `error`, even when `error` is null. A single call expects an object and a batch expects an array. An explicit error with a missing or null ID can reject the entire request. HTTP and transport failures keep their own classifications. An ID containing an unpaired Unicode surrogate cannot confirm success, even if echoed exactly. Use unique string IDs or safe integers. JavaScript accepts only safe integers as numeric IDs. Duplicate request or response IDs invalidate the affected entries. Only matching result envelopes can update a passive head. Explicit errors can still be classified when the version is omitted. An explicitly invalid version counts as `rpc_error`. Body completion follows the client decoder. The SDK does no independent compression integrity check.

Classification order for a JSON-RPC error object `{code, message}`:

1. `rate_limited` if `code` is 429, or the lower-cased message matches `rate limit`, `too many requests`, `throttl`, `capacity exceeded`, `quota exceeded` or `exceeded the quota`.
2. `caller_error` if `code` is one of 3, -32600, -32601, -32602, -32700, or the lower-cased message contains one of: `execution reverted`, `revert`, `nonce too low`, `nonce too high`, `already known`, `insufficient funds`, `underpriced`, `intrinsic gas too low`, `gas required exceeds`, `out of gas`, `exceeds block gas limit`, `max fee per gas less than block base fee`, `invalid opcode`, `invalid sender`, `invalid params`, `method not found`, `does not exist/is not available`.
3. `rpc_error` otherwise.

HTTP 429 is always `rate_limited`. HTTP 401, 403 and 5xx always count as `http_error`, so authentication and access failures remain visible even if the body matches a caller error. For every other HTTP 4xx, apply the same reply and ID checks as for HTTP 2xx. Keep `caller_error` for each identified caller mistake and record `http_error` for every other entry, including missing, unreadable or malformed replies. The HTTP response counter keeps the original status code. The Alloy HTTP transport observes status before Alloy's packet decoding can discard it.

A fetch deadline can surface as a bare `AbortError`, including when viem enforces its HTTP timeout. JavaScript counts ambiguous aborts as `timeout`. Use an explicit reason such as `controller.abort(new Error("stop polling"))` for a caller cancellation. In JavaScript and Go, a later cancellation of the signal or shared context does not override an unrelated network failure.

A cancellation records one `cancelled` outcome per pending call. Keep any HTTP status already observed. HTTP errors take precedence over a later cancellation or timeout. When an outer timer cancels a task or drops a future, the transport can see only the cancellation. Configure the HTTP client deadline when you need that expiry counted as `timeout`.

In a batch, each request entry takes the outcome of the response entry with the same `id`. An entry with no matching response is `rpc_error`. A single error object with a null or missing ID rejects the whole batch, so each entry takes that error outcome. Any other singleton response to a batch is malformed and every entry receives `rpc_error`. Request counters count logical JSON-RPC items, while the duration histogram counts HTTP exchanges. One completed HTTP batch containing three calls adds three request observations and one duration observation. A cancelled batch adds three cancelled calls and no duration.

## Labels

| Label | Values |
|---|---|
| `chain` | A name from the built-in chain list, `eip155:<id>` for other chains, or `unknown` |
| `provider` | URL host, lower-cased, including any non-default port. Endpoints beyond the first 32 use `other` and keep their supplied chain label. JavaScript uses `unknown` when an overflow call has no supplied chain. |
| `method` | A name from the built-in method list, `other` for anything else, `batch` on the duration histogram for a batched request |
| `outcome` | One of the outcomes above |
| `status_code` | The three-digit HTTP status observed by the adapter, from `100` through `599` |

## Metrics

| Metric | Type | Labels |
|---|---|---|
| `rpc_xray_requests_total` | counter | `chain`, `provider`, `method`, `outcome` |
| `rpc_xray_response_bytes_total` | counter | `chain`, `provider` |
| `rpc_xray_sized_responses_total` | counter | `chain`, `provider` |
| `rpc_xray_http_responses_total` | counter | `chain`, `provider`, `status_code` |
| `rpc_xray_request_duration_seconds` | histogram | `chain`, `provider`, `method` |
| `rpc_xray_slow_seconds_total` | counter | `chain`, `provider` |
| `rpc_xray_head_block` | gauge | `chain`, `provider` |
| `rpc_xray_head_last_advance_timestamp_seconds` | gauge | `chain`, `provider` |
| `rpc_xray_head_age_seconds` | gauge | `chain`, `provider` |
| `rpc_xray_head_lag_blocks` | gauge | `chain`, `provider` |
| `rpc_xray_probe_requests_total` | counter | `chain`, `provider`, `result` (`ok`, `error`) |
| `rpc_xray_value_per_request_usd` | gauge | none, only when configured |
| `rpc_xray_revenue_per_hour_usd` | gauge | none, only when configured |
| `rpc_xray_offers_enabled` | gauge | none |
| `rpc_xray_info` | gauge | `version`, `lang`, `classification` |

- Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.
- Each observed application HTTP response increments its exact status code once, including a response to a JSON-RPC batch. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"`, and each call keeps its classified outcome. A body read failure after headers retains the observed code. The HTTP client determines which responses an adapter sees during redirects or retries. SDK probes have their own counter.
- If a call fails before response headers arrive, rpc-xray records the RPC outcome without an HTTP status code. The latency histogram includes exchanges classified as `timeout` or `network` and excludes those classified as `cancelled`.
- The [shared contract](contract.json) defines the finite upper bounds for `rpc_xray_request_duration_seconds` in seconds. They are 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 5, and 10. The `+Inf` bucket counts all recorded durations.
- Calls classified as `cancelled` count toward traffic and classification coverage. They contribute no duration, extra wait or failures. Dashboards and incident rules exclude them from both sides of success and error ratios.
- Duration includes the observed body read, including HTTP error bodies. Rust measures through completion, failure or drop, even when parsing is skipped. Other adapters can finish earlier when inspection reaches its size limit or the body is unavailable. Consume or close responses promptly. HTTP 429 and other HTTP error statuses keep their classification if a later body read fails.
- `rpc_xray_slow_seconds_total` adds `duration - 1` for every recorded duration above 1 second.
- `rpc_xray_head_lag_blocks` is the highest head among the endpoints of the same chain minus this endpoint's head.

## Head probe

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

Each valid application read refreshes the interval even if the height stays the same. A failed or mismatched reply does not refresh it. Checks resume sending probes on the first scheduled tick without a recent read. A probe that already started can finish.

Probes preserve authorization, cookies and custom API keys. The adapters remove common request IDs, correlation IDs, tracing headers and `Idempotency-Key` from the copied headers. Application requests keep their original headers. Client defaults or middleware can add headers again. Use passive mode for custom per-request headers that must never be reused.

JavaScript checks immediately, so its first probe may start before the application reply arrives. The other HTTP adapters start after the first interval following an instrumented request. Background calls use the endpoint and the headers from its latest instrumented request. JavaScript snapshots headers at dispatch and rejects redirects on discovery and probes. Python clients sharing a registry, URL and chain share a probe schedule. Rust uses a separate reqwest client with redirects disabled. Supply its builder if you use custom DNS, TLS, proxies or client defaults. See the [Rust configuration](../rust/README.md#metrics-and-optional-probes). Use passive mode for signatures or credentials that cannot be replayed. Keep registries scoped to one credential context. Stop background polling with `close()` in JavaScript, Python and Rust or `Close()` in Go. Async HTTPX polling requires asyncio. Close Python transports when finished. Manual observation APIs have no transport and never schedule probes. Rust automatic polling requires the reqwest feature and a Tokio runtime.

All four SDKs can read the head from application traffic. JavaScript also does this while scheduled probes are enabled. A successful exchange can supply either a hexadecimal `eth_blockNumber` result or the `result.number` of an `eth_getBlockByNumber` call whose first parameter is `"latest"`. Both require an inspected body, HTTP status below 400, a matching non-null response ID, no error, and a `0x`-prefixed height of 1 to 16 hex digits. JavaScript limits heights and numeric IDs to safe integers. The highest matching head in a batch wins. Passive reads do not increment `rpc_xray_probe_requests_total`.

Python, Go and Rust applications can also record results from separate unwrapped probes with `record_probe` / `RecordProbe`. A failed probe increments the `error` result and leaves the last known head intact. Probe calls are counted only in `rpc_xray_probe_requests_total`.

The head gauge follows the latest observation, including a lower height after a rollback. Each SDK compares a new height with the highest earlier reading in the trailing 120 seconds, including readings exactly 120 seconds old. A strictly higher block updates the last-advance timestamp. Each reading expires independently, so a second drop during rollback recovery does not start another fixed waiting period. For example, a provider alternating between 100 and 101 becomes stale once it has spent more than 180 seconds without reaching 102. After more than 120 seconds without observations the next measurement starts a new window, so an unobserved gap cannot trigger a stale incident. Every head observation refreshes a last-seen time. In passive mode SDKs export the four head gauges only for endpoints observed within the last 120 seconds, and compute lag among those endpoints only. This keeps an application that stops polling from raising a false stale-head incident, while an application that keeps polling a frozen provider still sees the head age grow. Without recent observations, head gauges are absent. Native SDKs aggregate head observations by chain and provider host, so use distinct hosts if individual routes need independent head measurements.

## Offer

All four SDKs export `rpc_xray_offers_enabled 1` unless the application turns offers off (`offers: false` in JavaScript and Rust, `offers=False` in Python, `DisableOffers: true` in Go). The `RpcXrayTrialOffer` alert requires this gauge to be `1`.

Each SDK also writes at most one log line per registry (once per process with one shared registry). The check runs once per 10,000 recorded calls and needs all of: at least 24 hours since the registry was created, a projected 30-day volume of at least 100M calls, and either at least 1% of calls in a failure outcome (`http_error`, `rate_limited`, `rpc_error`, `timeout`, `network`) or a stale head seen (an observation where the head had not advanced for more than 180 seconds). The line names the 14-day free trial or $100 credit and hello@solidrpc.io, and says how to turn it off. JavaScript writes it with `console.info`, Python to the `rpc_xray` logger at WARNING, Go through the standard `log` package, and Rust to stderr. Each accepts a custom logger. A logger failure never reaches the application. Nothing is sent to SolidRPC.

`rpc_xray_info` language values are `js`, `python`, `go`, and `rust`. Each SDK reports its own package version. The label `classification="verified"` identifies exporters that distinguish unverified calls. Coverage is unavailable for ranges containing older exporters.

## Shared sources and conformance

`contract.json` is the source for chain names, method names, Prometheus HELP descriptions (`metricHelp`), histogram buckets, caller codes, error patterns and the headers excluded from probes. Use lowercase names in `probeDroppedHeaders` and lowercase prefixes in `probeDroppedHeaderPrefixes`. Each adapter handles HTTP body framing separately. `scripts/generate-contract.py` writes the language copies. Run it after contract edits and commit the results together. CI checks that generated files match.

`vectors.json` is run by all four SDKs. Each implementation also tests transport behavior, bounded capture, and metric output. Real-client tests cover web3.py and HTTPX sync/async compressed responses, Go client timeouts, and Alloy HTTP status precedence. Python CI tests the minimum HTTPX version and the latest compatible release, including the installed wheel's compression tests. The complete HTTP, go-ethereum, and Alloy examples use only local mock RPCs in CI. They verify `/metrics`, errors and recovery, pacing, credential omission, and shutdown.
