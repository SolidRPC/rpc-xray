# Changelog

## 0.3.0 (unreleased)

The Python, Go and Rust HTTP adapters now schedule head probes by default. This changes request volume. All four SDKs use a 15-second interval and cap it at 60 seconds. [Configuration and opt-out](spec/README.md#head-probe). Grafana identifies missing head observations. Peer lag requires two observed providers. A gap longer than 120 seconds resets the stale timer.

## Unreleased

Go, Python and Rust now use the project name rpc-xray in Prometheus `# HELP` descriptions. This wording change leaves metric names, labels and values unchanged.

## 0.2.3

JavaScript and Go reject malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

## 0.2.2

All four SDKs introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.
