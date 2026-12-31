# @solidrpc/rpc-xray

**See which RPC calls fail, how often and why.**

A pass-through wrapper for JavaScript and TypeScript. It measures your real EVM JSON-RPC traffic and exposes Prometheus metrics. Dashboards, alert rules and Slack incident messages are in the [main repository](https://github.com/SolidRPC/rpc-xray).

Node.js 20 or newer. No runtime dependencies.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-node). Then [connect your existing monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/docs/existing-stack.md) or [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

[viem](#viem) · [ethers v6](#ethers-v6) · [Plain fetch](#plain-fetch) · [Shared registry](#share-a-custom-registry)

## Monitoring

[Already have `/metrics`?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#already-have-metrics) Serve rpc-xray on a second path or combine compatible Prometheus text responses.

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

[Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) defines how the SDKs match IDs, validate results and classify errors.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

Version 0.4.5 checks the head every 15 seconds by default and skips redundant probes.

```bash
npm install @solidrpc/rpc-xray@0.4.5
```

To test unreleased changes locally, see the [development instructions](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#development-and-release-testing). They build a local npm tarball without changing the application's package import.

For a runnable app without a framework, use the [complete plain Node.js example](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-node). It includes `/metrics`, a matching Prometheus config, a local mock test and graceful shutdown.

## First-request cost

The first probe can run immediately, even while your first application head read is in flight. At each check, rpc-xray skips the probe if the app read a valid head from the same URL and network within the last interval. Set `probeIntervalSeconds` to 1 through 60 seconds, or zero to disable. Larger values are capped at 60. Supply `chain` as well for zero extra calls.

For a new endpoint, one application call has the following cost when discovery succeeds on the first attempt and the app supplies no head.

| Fetch wrapper options                            |                First RPC requests | Background requests        |
| ------------------------------------------------ | --------------------------------: | -------------------------- |
| Default                                          | 3 (application, discovery, probe) | One probe every 15 seconds |
| `{ chain: "ethereum" }`                          |         2 (application and probe) | One probe every 15 seconds |
| `{ probeIntervalSeconds: 0 }`                    |     2 (application and discovery) | None                       |
| `{ chain: "ethereum", probeIntervalSeconds: 0 }` |              1 (application only) | None                       |

Set the chain to match your endpoint. Discovery can take up to three attempts. Scraping `/metrics` adds zero RPC requests in all four modes. The examples below use the default probes unless explicitly disabled.

## viem

One viem operation can make several HTTP attempts on retries, or none on a cache hit. Compare `rpc_xray_http_responses_total` with responses at your endpoint. A batch produces one HTTP response and a separate outcome per RPC call. For a one-call check, set `cacheTime: 0` on the client and `retryCount: 0` on the HTTP transport, then disable probes and supply `chain`.

```ts
import { createPublicClient, http } from "viem";
import { xray, serveMetrics } from "@solidrpc/rpc-xray";

const client = createPublicClient({
  transport: http(url, { fetchFn: xray(fetch, { chain: "ethereum" }) }),
});
await serveMetrics();
```

Keep viem's `timeout` enabled. Its timer can abort fetch without a reason, before headers or while reading the body. rpc-xray records both as `timeout` and keeps any HTTP status already received. A timed-out attempt contributes to latency and failure rates even if a retry succeeds.

For several networks with one [custom registry](#share-a-custom-registry), pass `http(url, { fetchFn: telemetry.wrap(fetch, { chain: "ethereum" }) })` to viem. Reuse `telemetry` for the other transports and the metrics route.

## ethers v6

```ts
import { FetchRequest, JsonRpcProvider } from "ethers";
import { xrayEthers, serveMetrics } from "@solidrpc/rpc-xray";

const request = new FetchRequest(url);
request.getUrlFunc = xrayEthers({ chain: "ethereum" });
const provider = new JsonRpcProvider(request);
await serveMetrics();
```

`xrayEthers()` uses the default ethers v6 transport, including its timeout, cancellation and redirect handling. Assigning it replaces any per-request custom transport. Use the final RPC URL for complete metrics. When ethers follows a redirect it creates a new request without the adapter. rpc-xray records the redirect status and leaves the final RPC outcome uncounted.

One balance lookup can produce two outcomes. If ethers retries HTTP 429 and the next request succeeds with HTTP 200, rpc-xray records both `rate_limited` and `ok`. An ethers `CANCELLED` error counts as `cancelled`. A `TIMEOUT` error counts as `timeout`.

The `chain` label does not control ethers network discovery. ethers can call `eth_chainId` and batch multiple calls in a single exchange. For an endpoint with a fixed, known network, ethers supports `new JsonRpcProvider(request, 1, { staticNetwork: true, batchMaxCount: 1 })` to test Ethereum mainnet without discovery or batching. Keep normal network checks for endpoints that can change networks.

For graceful shutdown use the [owned HTTP server](#metrics) below in place of `serveMetrics()`. Stop polling, finish outstanding calls, then run `provider.destroy()`, `configure({ probeIntervalSeconds: 0 })` and `server.close()`. Import `configure` from this package. This stops scheduled probes for **all** clients using the default registry.

## Plain fetch

For a running Node.js service, wrap fetch and start a local metrics listener. Use `rpcFetch` for JSON-RPC requests.

```js
import { xray, serveMetrics } from "@solidrpc/rpc-xray";
const rpcFetch = xray(fetch, { chain: "ethereum" });
await serveMetrics({ host: "127.0.0.1" });
```

[Running Node cluster?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#running-several-workers) Calling `serveMetrics()` on the same port in every worker can hide traffic. Give each worker a separate scrape target.

Use loopback only when Prometheus shares the app’s network namespace. For a separate Docker container or Kubernetes pod, use `await serveMetrics()` to listen on `0.0.0.0:9464` and restrict access to your scraper.

Use `AbortSignal.timeout(ms)` for a deadline. A bare `controller.abort()` produces the same `AbortError` used by some client timers, so it counts as `timeout`. To mark a deliberate cancellation, pass an explicit reason such as `controller.abort(new Error("stop polling"))`. The wrapper preserves the original rejection. Aborting a controller during cleanup cannot turn an unrelated connection failure into a cancellation.

Pass a URL and JSON body or a constructed POST `Request`. The wrapper reads a bounded copy of a request stream. Locked, unreadable and oversized request bodies can pass through without metrics.

```ts
import { xray } from "@solidrpc/rpc-xray";

const rpcFetch = xray(fetch, { chain: "ethereum" });
const response = await rpcFetch(url, { method: "POST", body: JSON.stringify(call) });
```

Requests that are not JSON-RPC pass through and are not recorded. See [the metrics handler](#metrics) or [a shared custom registry](#share-a-custom-registry).

For a first successful balance call with a supplied chain, the initial probe can complete before the first scrape. Check the two counters separately.

```text
rpc_xray_requests_total{chain="ethereum",provider="rpc.example",method="eth_getBalance",outcome="ok"} 1
rpc_xray_probe_requests_total{chain="ethereum",provider="rpc.example",result="ok"} 1
```

## Metrics

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome.

If a call fails before response headers arrive, rpc-xray records the RPC outcome without an HTTP status code. The latency histogram includes exchanges classified as `timeout` or `network` and excludes those classified as `cancelled`.

For a separate server, `serveMetrics()` listens on `0.0.0.0:9464` by default so an external Prometheus can scrape it. When only local processes need access, use `serveMetrics({ host: "127.0.0.1" })`. The server does not keep an otherwise idle process alive.

The promise resolves after the server starts listening or the attempt fails. A failure logs one line through the configured `logger` (default `console.info`), for example `rpc-xray: metrics server failed on 0.0.0.0:9464: EADDRINUSE`. If the error has no code, the log includes its message. The promise does not reject. Check the log or scrape `/metrics` to confirm availability.

For an existing Node HTTP server:

```js
import { createServer } from "node:http";
import { metricsHandler } from "@solidrpc/rpc-xray";

const handleMetrics = metricsHandler();
const server = createServer((request, response) => {
  if (request.method === "GET" && request.url === "/metrics") {
    handleMetrics(request, response);
    return;
  }
  response.writeHead(404);
  response.end("Not found");
}).listen(9464, "127.0.0.1");
```

`metricsHandler()` does not route requests itself. In Express, mount it with `app.get("/metrics", metricsHandler())`. In Fastify, use `reply.hijack()` and pass `request.raw` and `reply.raw` to the handler. For a fetch-style router, import `metricsResponse` and return `metricsResponse()` from your GET `/metrics` route. Import `metrics` to obtain the raw Prometheus text.

### Share a custom registry

`metricsHandler()` serves the default registry used by `xray()` and `xrayEthers()`. If you created your own `Xray`, a scrape of the default registry can succeed with no application counters. Use the same instance for each wrapper and your route. For viem, pass the matching wrapped fetch as `fetchFn`.

```js
import { createServer } from "node:http";
import { Xray } from "@solidrpc/rpc-xray";

const telemetry = new Xray();
const ethereumFetch = telemetry.wrap(fetch, { chain: "ethereum" });
const baseFetch = telemetry.wrap(fetch, { chain: "base" });
const server = createServer((request, response) => {
  if (request.method !== "GET" || request.url !== "/metrics") {
    response.writeHead(404).end();
    return;
  }
  response.setHeader("Content-Type", "text/plain; version=0.0.4; charset=utf-8");
  response.end(telemetry.metrics());
}).listen(Number(process.env.PORT ?? 9464), "127.0.0.1");

function shutdown() {
  telemetry.close();
  server.close();
}

process.once("SIGTERM", shutdown);
process.once("SIGINT", shutdown);
```

Use `ethereumFetch` and `baseFetch` in place of `fetch` for the corresponding endpoints. Stop your application polling and finish or cancel in-flight calls before shutdown. The response header lets Prometheus 3 parse the metrics.

Prometheus must target the server's actual host, port and path. A Docker scraper uses `host.docker.internal:9464` to reach the host, not `localhost:9464`. See the runnable example for a complete configuration and Linux networking details.

## Options

Response inspection uses the bytes your HTTP runtime decodes. Some Node versions accept gzip with a truncated trailer. If the decoded JSON is complete and matches the request, telemetry can report success and update the head. Use separate integrity checks if your application needs to verify compressed bytes.

Pass options as the second argument: `xray(fetch, { chain: "base", offers: false })`. The full list is in the [main README](https://github.com/SolidRPC/rpc-xray#configuration).

## Request budget and lifecycle

For no additional RPC traffic:

```js
import { Xray } from "@solidrpc/rpc-xray";

const telemetry = new Xray({ offers: false, probeIntervalSeconds: 0 });
const rpcFetch = telemetry.wrap(fetch, { chain: "ethereum" });
```

Supply the correct chain for every endpoint. Setting only `probeIntervalSeconds: 0` still permits `eth_chainId` detection. With explicit chains and probes off, request and latency metrics remain available, and the wrapper measures head freshness from successful `eth_blockNumber` or `eth_getBlockByNumber("latest", …)` responses matched by ID. Passive head observations expire after 120 seconds. Scraping metrics never makes an RPC call. Call `telemetry.close()` during shutdown to clear its timers. Your app remains responsible for cancelling its requests and stopping its HTTP server.

Probes use a snapshot of the headers and the fetch implementation from the latest instrumented request to the same URL and chain. Discovery and probes reject redirects. Configure the final RPC URL for both. After rotating a token, send a request with the new credentials. For per-request signatures, set the chain and disable probes. Successful application head reads also refresh the observed head while probing is enabled. If all observations stop, the head expires after 120 seconds. Check `rpc_xray_probe_requests_total{result="error"}` when head data disappears.

Options other than `chain` apply to the entire registry, so configure them consistently across wrappers. A provider label is the endpoint host, including a non-default port. Distinct paths on the same host and chain share metric labels.

## Add it with a coding agent

Use the [integration prompt](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#add-it-with-a-coding-agent). It covers package availability, request overhead, registry ownership and scrape verification.

## License

Apache-2.0
