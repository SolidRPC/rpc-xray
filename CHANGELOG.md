# Changelog

## Unreleased

- Group DNS hosts by provider in the supplied scrape configurations. Existing installations can [add the relabeling rules](docs/existing-stack.md#provider-names) with SDK 0.4.5. Older samples keep their host labels.

- Import both dashboards with your Prometheus datasource. [Connect existing monitoring](docs/existing-stack.md) using scrape, Operator and Alertmanager fragments. The dashboards, incident rules and Slack links now distinguish deployments by job. Update the monitoring files together. No SDK upgrade is required.

## 0.4.5

[Examples with published 0.4.5 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/8f81fdd0f364c5adc458dbcd4f83072986c8cfbe/examples)

Both Go examples at the `go/v0.4.5` tag depend on v0.4.4. To run v0.4.5, use the [net/http](https://github.com/SolidRPC/rpc-xray/tree/8f81fdd0f364c5adc458dbcd4f83072986c8cfbe/examples/plain-go) or [go-ethereum](https://github.com/SolidRPC/rpc-xray/tree/8f81fdd0f364c5adc458dbcd4f83072986c8cfbe/examples/go-ethereum) example from the verified revision.

- JavaScript counts bare aborts, including viem deadlines, as timeouts. Pass an explicit reason such as `controller.abort(new Error("stop polling"))` to mark a cancellation. The Node example separates its 4.5-second deadline from shutdown.
- JavaScript and Go preserve independent connection failures during cleanup or shared cancellation. In Go, a timeout propagated as the cause of a sibling cancellation counts as `cancelled` on that sibling. The Slow alert and its Grafana chart now exclude cancellations from the traffic minimum.
- All four SDKs distinguish `cancelled` from `timeout`. Cancelled calls count toward traffic and coverage but do not affect latency, extra wait or failure rates. Update both Grafana dashboards and the Prometheus rules before upgrading the SDKs. Historical samples keep their original outcomes.
- The integration guides explain first-call costs, retries, metrics registries and startup errors, body inspection limits, receipt lookups, probe authentication and how each client reports cancellation.

## 0.4.4

[Examples with published 0.4.4 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/15135ab64635582490338c37c8ef065bf12b4102/examples)

Update both dashboards, the Prometheus rules and the Alertmanager configuration together. Keep the 30-second incident interval. Existing 0.4.3 exporters work with the new monitoring files. Upgrade all SDKs to 0.4.4 for consistent HTTP error classification.

- Recognize JSON-RPC caller mistakes on HTTP 4xx except 401, 403 and 429 in all four SDKs. These calls retain their HTTP status and no longer count as provider failures.
- Show network, provider and status labels even with a single bar. Show the last rate for overlapping failure series and distinguish stale heads from missing measurements.
- JavaScript `serveMetrics()` waits for the listen attempt and logs a startup failure once through the configured logger without rejecting.
- Allow 15 seconds for each incident check to finish. Use `rpc_xray:incident_evaluation_timestamp_seconds` to flag ongoing gaps for up to an hour and count missing checks between recorded evaluations. Show the UTC offset beside the history end time.
- Reduce Go response allocations by retaining raw result data and sizing the capture buffer from a known, in-limit Content-Length.
- Link every opening and clearance to the corresponding threshold chart. Pin clearance charts and HTTP error codes to the 15 minutes ending at clearance. Keep the recent successful calls link live.
- Document serving rpc-xray alongside existing Prometheus metrics on a second path or in the same response for all four SDKs.
- Share Prometheus HELP descriptions across all four SDKs and expand guidance on retries, probes, response bodies, serving metrics and shutdown. Metric names and labels are unchanged.
- Show a client wrapper and metrics endpoint for each SDK at the start of the README. Move the Rust 0.3.x upgrade guidance to the Rust guide and the 0.4.0 entry.

## 0.4.3

[Examples with published 0.4.3 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/f36946e490bb675156fbe8b5a1b66fb9c9dffb48/examples)

Update RPC Performance and the Alertmanager configuration. The 0.4.3 packages include updated integration guides. SDK behavior and alert rules are unchanged. Existing 0.4.2 installations can use the updated stack.

- Network status codes and provider HTTP errors now show a labeled bar and count for each group.
- Slack clearance messages for stale, lagging and slow endpoints link to recent head age, lag or p95 latency.
- The SDK guides clarify probe timing and chain labels, and include buffered async HTTPX and Axum metrics examples.

## 0.4.2

[Examples with published 0.4.2 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/c37299aabbbfaa972cc30207617d4b7eda479b79/examples)

Update both Grafana dashboards and the Alertmanager configuration together. SDK behavior is unchanged.

- Rate charts avoid false traffic spikes after missed scrapes. Range totals discard stale starting values and show **Unmeasured** when a first reading has no baseline.
- Provider rankings, head rows and chart legends have more space for endpoint names.
- Slack clearance messages link to recent successful calls alongside the incident history.
- The SDK guides cover shared registries, shutdown, retries and background probes.

## 0.4.1

[Examples with published 0.4.1 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/4edfa5198ed01ef8b25be9f3d6fc9d0f4a3b03ae/examples)

Update the dashboards and Alertmanager configuration together to pick up these fixes. SDK behavior is unchanged.

- Slack clearance links end when the rule cleared. They no longer show predicted health after clearance.
- Network metrics and provider head tables have more room for values. Provider charts put counts below their pies.
- All five incident charts show their alert limits in the title.
- The Python guide now explains default head probes alongside the HTTP adapter setup and shows how to disable them.

## 0.4.0

[Examples with published 0.4.0 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/2b17178ba71fd8195fb5f58a859df9a8f03e9788/examples)

**Breaking change for Rust probes when upgrading from 0.3.x.** Reqwest and Alloy probes use a separate redirect-disabled client. If the application uses `ClientBuilder::default_headers` for authentication, custom DNS, proxy settings, TLS roots or client certificates, pass the same settings to `Xray::with_probe_client_builder`. Set `probe_interval_seconds: 0` for passive monitoring. Each endpoint and network logs its first HTTP 401, 403 or 3xx probe response with the provider host. A default client initialization failure reports its cause once per registry. [Rust setup](rust/README.md#metrics-and-optional-probes)

- JavaScript snapshots probe credentials at dispatch. JavaScript discovery and head probes reject redirects.
- Python clients sharing a registry, endpoint and network keep one polling schedule as requests alternate between clients.
- All four SDKs compare each head with the highest block observed in the preceding 120 seconds. Older highs expire individually so a multi-step rollback can recover as the chain advances. Repeated or alternating heights still age toward the Stale threshold. The displayed head and peer lag still reflect the latest observation.
- JavaScript requests beyond the 32-endpoint limit retain the supplied network under `provider="other"`. Overflow endpoints contribute request metrics. Only the first 32 endpoints contribute head gauges and scheduled probes.

## 0.3.0

[Examples with published 0.3.0 dependencies and checksums](https://github.com/SolidRPC/rpc-xray/tree/4e3b80335f52a535dfc7d5d14afb270fb51a3658/examples)

The Python, Go and Rust HTTP adapters now schedule head probes by default. This changes request volume. All four SDKs use a 15-second interval and cap it at 60 seconds. [Configuration and opt-out](spec/README.md#head-probe). Grafana identifies missing head observations. Peer lag requires two observed providers. A gap longer than 120 seconds resets the stale timer.

**Upgrade all SDKs that feed the same latency histogram together.** Mixed bucket sets can give incorrect p95 values. Each histogram gains five series at 1.1, 1.25, 1.5, 1.75 and 2 seconds. Refresh the Prometheus rules, Alertmanager configuration and both Grafana dashboards together.

- All adapters skip a scheduled probe after a valid application head read within the interval on the same URL and network. They resume when reads stop. Probes omit common tracing, request ID and idempotency headers. JavaScript follows credential rotation in request order and uses application heads even with probes enabled. Rust restarts polling on the next request after its Tokio runtime shuts down.
- `RpcXrayMetricsMissing` and its monitoring Slack route warn about unhealthy discovered instances. If targets disappear, the job warning requires no healthy replacement and expires when the last observation leaves the 24-hour window.
- Slack shows **Alert cleared** in gray and asks readers to verify traffic and scrape health. HTTP alerts list the failures they count. Grafana marks incidents that open after the last plotted sample.
- All SDKs classify duplicate fields directly inside `result` or `error` and lone surrogate ID echoes as `rpc_error`. Go rejects ambiguous IDs. Rust checks every `Content-Encoding` field.
- The six registry example tests verify the installed SDK version.

Go, Python and Rust now use the project name rpc-xray in Prometheus `# HELP` descriptions. This wording change leaves metric names, labels and values unchanged.

## 0.2.3

JavaScript and Go reject malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

## 0.2.2

All four SDKs introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.
