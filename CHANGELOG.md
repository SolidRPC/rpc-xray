# Changelog

## Unreleased

Go, Python and Rust now use the project name rpc-xray in Prometheus `# HELP` descriptions. This wording change leaves metric names, labels and values unchanged.

## 0.2.3

JavaScript and Go reject malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

## 0.2.2

All four SDKs introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.
