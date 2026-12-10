# @solidrpc/rpc-xray

**See which RPC calls fail, how often and why.**

A pass-through wrapper for JavaScript and TypeScript. It measures your real EVM JSON-RPC traffic and exposes Prometheus metrics. Dashboards, alert rules and Slack incident messages are in the [main repository](https://github.com/SolidRPC/rpc-xray).

Node.js 20 or newer. No runtime dependencies.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-node). Then [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

## Monitoring

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

Version 0.2.3 rejects malformed UTF-8 during RPC inspection. Invalid bytes cannot match a request ID or advance the observed head. The caller still receives the original response.

Version 0.2.2 introduced verified outcomes and measured response sizes. Earlier SDKs can count unread replies as successful and include declared sizes.

A successful reply needs `"jsonrpc": "2.0"`, a matching string or numeric ID and a `result` field. A null result is valid. A missing, null, mismatched or ambiguous ID counts as `rpc_error` on a result. Repeated fields in a request or reply envelope, or directly inside a result or error object, prevent a confirmed success and a passive head update. A reply also counts as `rpc_error` with both `result` and `error`, even when `error` is null. A single call expects an object and a batch expects an array. An explicit error with a missing or null ID can reject the entire request. HTTP and transport failures keep their own classifications. Use unique string IDs or safe integers for consistent matching across languages.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

```bash
npm install @solidrpc/rpc-xray
```

To test unreleased changes locally, see the [development instructions](https://github.com/SolidRPC/rpc-xray#development-and-release-testing). They build a local npm tarball without changing the application's package import.

For a runnable app without a framework, use the [complete plain Node.js example](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-node). It includes `/metrics`, a matching Prometheus config, a local mock test and graceful shutdown.

## First-request cost

For a new endpoint, one application call has the following cost when discovery succeeds on the first attempt.

| Fetch wrapper options                            |                                First RPC requests | Background requests             |
| ------------------------------------------------ | ------------------------------------------------: | ------------------------------- |
| Default                                          | 3 (application, `eth_chainId`, `eth_blockNumber`) | One head probe every 15 seconds |
| `{ probeIntervalSeconds: 0 }`                    |                 2 (application and `eth_chainId`) | None after discovery            |
| `{ chain: "ethereum", probeIntervalSeconds: 0 }` |                              1 (application only) | None                            |

Set the chain to match your endpoint. Discovery can take up to three attempts. Scraping `/metrics` adds zero RPC requests in all three modes. The examples below use passive measurement.

## viem

```ts
import { createPublicClient, http } from "viem";
import { xray, serveMetrics } from "@solidrpc/rpc-xray";

const client = createPublicClient({
  transport: http(url, { fetchFn: xray(fetch, { chain: "ethereum", probeIntervalSeconds: 0 }) }),
});
await serveMetrics();
```

## ethers v6

```ts
import { FetchRequest, JsonRpcProvider } from "ethers";
import { xrayEthers, serveMetrics } from "@solidrpc/rpc-xray";

const request = new FetchRequest(url);
request.getUrlFunc = xrayEthers({ chain: "ethereum", probeIntervalSeconds: 0 });
const provider = new JsonRpcProvider(request);
await serveMetrics();
```

`xrayEthers()` uses the default ethers v6 transport, including its timeout, cancellation and redirect handling. Assigning it replaces any per-request custom transport. Use the final RPC URL for complete metrics. When ethers follows a redirect it creates a new request without the adapter. RPC X-Ray records the redirect status and leaves the final RPC outcome uncounted.

## Plain fetch

Pass a URL and JSON body or a constructed POST `Request`. The wrapper reads a bounded copy of a request stream. Locked, unreadable and oversized request bodies can pass through without metrics.

```ts
import { xray } from "@solidrpc/rpc-xray";

const rpcFetch = xray(fetch, { chain: "ethereum", probeIntervalSeconds: 0 });
const response = await rpcFetch(url, { method: "POST", body: JSON.stringify(call) });
```

Requests that are not JSON-RPC pass through and are not recorded.

## Metrics

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome. A failure before headers produces only an RPC outcome.

For a separate server, import and call `serveMetrics({ host: "127.0.0.1", port: 9464 })`. It starts an unreferenced server, so it does not keep an otherwise idle process alive. Your app must own its normal lifecycle.

For an existing Node HTTP server:

```js
import { createServer } from "node:http";
import { metricsHandler } from "@solidrpc/rpc-xray";

const handleMetrics = metricsHandler();
createServer((request, response) => {
  if (request.method === "GET" && request.url === "/metrics") {
    handleMetrics(request, response);
    return;
  }
  response.writeHead(404);
  response.end("Not found");
}).listen(9464, "127.0.0.1");
```

`metricsHandler()` does not route requests itself. In Express, mount it with `app.get("/metrics", metricsHandler())`. In Fastify, use `reply.hijack()` and pass `request.raw` and `reply.raw` to the handler. For a fetch-style router, import `metricsResponse` and return `metricsResponse()` from your GET `/metrics` route. Import `metrics` to obtain the raw Prometheus text.

These convenience exports share the registry used by `xray()` and `xrayEthers()`. If you created your own `telemetry = new Xray()`, use that same instance in your route. A scrape of the shared registry can succeed with no application counters. Prometheus 3 needs a supported Content-Type. In the Node handler above, replace `handleMetrics(request, response)` with these lines.

```js
response.setHeader("Content-Type", "text/plain; version=0.0.4; charset=utf-8");
response.end(telemetry.metrics());
```

Prometheus must target the server's actual host, port and path. A Docker scraper uses `host.docker.internal:9464` to reach the host, not `localhost:9464`. See the runnable example for a complete configuration and Linux networking details.

## Options

Response inspection uses the bytes your HTTP runtime decodes. Some Node versions accept gzip with a truncated trailer. If the decoded JSON is complete and matches the request, telemetry can report success and update the head. Use separate integrity checks if your application needs to verify compressed bytes.

Pass options as the second argument: `xray(fetch, { chain: "base", offers: false })`. The full list is in the [main README](https://github.com/SolidRPC/rpc-xray#configuration).

## Request budget and lifecycle

For no additional RPC traffic:

```js
import { Xray } from "@solidrpc/rpc-xray";

const telemetry = new Xray({ probeIntervalSeconds: 0, offers: false });
const rpcFetch = telemetry.wrap(fetch, { chain: "ethereum" });
```

Supply the correct chain for every endpoint. Setting only `probeIntervalSeconds: 0` still permits `eth_chainId` detection. With explicit chains and probes off, request and latency metrics remain available, and the wrapper measures head freshness from successful `eth_blockNumber` or `eth_getBlockByNumber("latest", …)` responses matched by ID. Passive head observations expire after 120 seconds. Scraping metrics never makes an RPC call. Call `telemetry.close()` during shutdown to clear its timers. Your app remains responsible for cancelling its requests and stopping its HTTP server.

Probes use the headers and fetch implementation from the latest instrumented request to the same URL and chain. After rotating a token, send a request with the new credentials. For per-request signatures, set the chain and disable probes. Successful application head reads also refresh the observed head while probing is enabled. If all observations stop, the head expires after 120 seconds or three probe intervals, whichever is longer. Check `rpc_xray_probe_requests_total{result="error"}` when head data disappears.

With defaults, each discovered endpoint receives up to three chain-detection calls and an immediate head probe, followed by a head probe every 15 seconds. Options other than `chain` apply to the entire registry, so configure them consistently across wrappers. A provider label is the endpoint host, including a non-default port. Distinct paths on the same host and chain share metric labels.

## Add it with a coding agent

Use the [integration prompt](https://github.com/SolidRPC/rpc-xray#add-it-with-a-coding-agent). It covers package availability, request overhead, registry ownership and scrape verification.

## License

Apache-2.0
