# Changelog

## 0.3.0 (unreleased)

JavaScript now defaults `probeIntervalSeconds` to `0`. This is a breaking change for apps that rely on automatic head measurements. Set `probeIntervalSeconds: 15` to restore the immediate probe and the previous schedule. Without probes, stale and lag checks need successful application reads of the latest head. Omit `chain` only if you want `eth_chainId` discovery. Supplying it gives zero additional RPC calls with the new default. Python, Go and Rust already use passive measurement.

## 0.2.3

JavaScript and Go reject malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

## 0.2.2

All four SDKs introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.
