# Changelog

## Unreleased

**Breaking change for Rust probes.** Reqwest and Alloy probes use a separate redirect-disabled client. If the application uses `ClientBuilder::default_headers` for authentication, custom DNS, proxy settings, TLS roots or client certificates, pass the same settings to `Xray::with_probe_client_builder`. Set `probe_interval_seconds: 0` for passive monitoring. The first HTTP 401, 403 or 3xx probe response produces a diagnostic through the registry logger or stderr. [Rust setup](rust/README.md#metrics-and-optional-probes)

- JavaScript snapshots probe credentials at dispatch. JavaScript discovery and head probes reject redirects.
- Python clients sharing a registry, endpoint and network keep one polling schedule as requests alternate between clients.
- Across all four SDKs, heights at or below the tracked high leave the last-advance timestamp unchanged. After 120 seconds of observations strictly below that high, the SDK uses the highest block in the lower window as its new baseline and recognizes further progress. The displayed head and peer lag still reflect the latest observation.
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
