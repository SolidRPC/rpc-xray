# rpc-xray for Python

Prometheus metrics for HTTPX sync and async clients, requests, and web3.py's synchronous HTTPProvider. Python 3.10 or newer.

Start with the [runnable example and its `/metrics` endpoint](https://github.com/SolidRPC/rpc-xray/tree/main/examples/plain-python). Then [connect your existing monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/docs/existing-stack.md) or [start the full monitoring stack](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#start-the-monitoring-stack) for both Grafana dashboards, alerts and optional Slack notifications.

[Sync HTTPX](#integrate) · [Async HTTPX](#async-httpx) · [requests](#requests-without-web3py) · [web3.py](#requests-and-web3py)

## Monitoring

[Already have `/metrics`?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#already-have-metrics) Serve rpc-xray on a second path or combine compatible Prometheus text responses.

Use [RPC Performance](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray.json) to compare traffic, response bytes and latency. Open [Errors and Incidents](https://github.com/SolidRPC/rpc-xray/blob/main/dashboards/rpc-xray-errors.json) to see errors per second, exact HTTP status codes and incident thresholds.

[Reply classification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#outcomes) defines how the SDKs match IDs, validate results and classify errors.

A batch contributes one HTTP response and one outcome per RPC call. An HTTP 200 response can still contain failed calls. If the adapter cannot inspect a reply, the call is `unverified` unless an HTTP error or transport failure already determines its outcome. The exact HTTP code is still recorded when available. Response bytes count complete decoded bodies within the capture limit, once per HTTP exchange. Headers, probes, incomplete reads and still-encoded bodies are excluded. A declared Content-Length never supplies a measurement. Compare `rpc_xray_sized_responses_total` with `rpc_xray_http_responses_total` to check coverage.

## Install

The package name is `solidrpc-rpc-xray` and the import is `rpc_xray`. Install a released version from PyPI with pip.

```bash
pip install solidrpc-rpc-xray
```

## Integrate

For a Flask app named `app`, import `httpx` and run `from rpc_xray import Xray, Transport, CONTENT_TYPE`. Use `client` for RPC calls and close it before closing `telemetry` at shutdown.

```python
telemetry = Xray()
client = httpx.Client(transport=Transport(telemetry, chain="ethereum"))
@app.get("/metrics")
def metrics():
    return telemetry.metrics(), 200, {"Content-Type": CONTENT_TYPE}
```

[Running several Gunicorn workers?](https://github.com/SolidRPC/rpc-xray/blob/main/docs/guide.md#running-several-workers) A shared Flask route can miss calls. Scrape each worker on its own metrics port.

For an HTTPX client without Flask, start with the following setup.

```python
import httpx
from rpc_xray import Xray, Transport

telemetry = Xray()
transport = Transport(telemetry, chain="ethereum", transport=httpx.HTTPTransport())
client = httpx.Client(transport=transport, timeout=4.5)
```

Use the same registry for multiple networks. For example, inside the lifetime of the Ethereum client, open a second client with `with httpx.Client(transport=Transport(telemetry, chain="base"), timeout=4.5) as base:` and send Base calls through it. Close both clients before closing `telemetry`. A balance-only client can show missing heads until the first scheduled probe after 15 seconds and the next scrape.

For streamed or compressed replies, see [response streaming and compression](#response-streaming-and-compression). The same inspection rules apply to sync and async HTTPX.

### Metrics handler

For a standalone process, append this handler after creating the client. Run the file with `RPC_URL` set to your Ethereum endpoint. It serves [metrics](http://127.0.0.1:9464/metrics) on loopback by default. Set `PORT` if 9464 is busy and update your scrape target to match. For local Prometheus, scrape `127.0.0.1:9464`. If Prometheus runs in Docker, use the [network setup in the full example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/plain-python/README.md). Wait until the target is **UP** and `rpc_xray_info` returns 1 for this instance. Press Enter to send one call. Leave the process running through the next scrape. Press Enter again for another call or Ctrl+C to stop. In an existing web app, register the route on your server and reuse the same telemetry instance.

```python
import os
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from rpc_xray import CONTENT_TYPE

class Metrics(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            return self.send_error(404)
        data = telemetry.metrics().encode()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPE)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

host = os.environ.get("HOST", "127.0.0.1")
port = int(os.environ.get("PORT", "9464"))
with closing(telemetry), client, ThreadingHTTPServer((host, port), Metrics) as server:
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while True:
            input("Check the Prometheus scrape, then press Enter for one RPC call. ")
            try:
                response = client.post(os.environ["RPC_URL"], json={
                    "jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []
                })
                print("HTTP", response.status_code)
            except httpx.HTTPError as exc:
                print(type(exc).__name__)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        server.shutdown()
        thread.join()
```

### Async HTTPX

The first call buffers the response with `client.post()`. The optional second call streams it and reads the body before closing. Set `chain` on each transport to distinguish networks. The default label is `unknown`.

Set `RPC_URL` to an Ethereum endpoint. Optionally set `BASE_RPC_URL` to include a second network. Both transports share one registry. In a service, put the polling loop inside the client contexts and serve `telemetry.metrics()` through the handler above. Close clients first and the registry last, while the event loop is still running. The stream context closes the response even on cancellation. If you use manual streaming, call `await response.aclose()` in a `finally` block.

```python
import asyncio
import os
import httpx
from rpc_xray import AsyncTransport, Xray

telemetry = Xray()

async def read_head(client, url, *, stream=False):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []}
    if not stream:
        response = await client.post(url, json=payload)
        return response.json()
    async with client.stream("POST", url, json=payload) as response:
        await response.aread()
        return response.json()

async def main():
    transport = AsyncTransport(telemetry, chain="ethereum")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=4.5) as client:
            print(await read_head(client, os.environ["RPC_URL"]))
            if "BASE_RPC_URL" in os.environ:
                base = AsyncTransport(telemetry, chain="base")
                async with httpx.AsyncClient(transport=base, timeout=4.5) as second:
                    print(await read_head(second, os.environ["BASE_RPC_URL"], stream=True))
            print(telemetry.metrics())
    finally:
        telemetry.close()

asyncio.run(main())
```

Keep your existing client configuration, request URLs, headers, retry policy, and timeouts. For async clients use `AsyncTransport` with your `httpx.AsyncHTTPTransport` and pass it to `httpx.AsyncClient`. Close clients normally, including `await client.aclose()` for async clients.

Expose `telemetry.metrics()` from the same instance at `GET /metrics` with `Content-Type: text/plain; version=0.0.4; charset=utf-8`. The [complete example](https://github.com/SolidRPC/rpc-xray/blob/main/examples/plain-python/README.md) includes a server, polling, shutdown, and Prometheus configuration.

If you cancel a pending HTTPX call before headers or during a read, `asyncio.CancelledError` propagates and the outcome is `cancelled`. An outer deadline that cancels the task looks the same to the transport. Use an HTTPX timeout to record `timeout` when the client raises `httpx.ReadTimeout`. An HTTP error status already received keeps its classification.

### Response streaming and compression

The adapters observe buffered POST requests. Streaming request bodies are skipped without reading them. Response bytes are copied as the application consumes the body, up to 1 MiB by default. Complete inspected bodies receive JSON-RPC classification. Oversized or prematurely closed responses can be `unverified`. The adapter never reads ahead or retries application calls. By default, it can send a separate `eth_blockNumber` probe every 15 seconds if the app has not read a valid head. Set `probe_interval_seconds=0` for passive measurement. Metrics appear when the body is consumed or closed, so close streamed responses even when you do not read them.

Both HTTPX adapters and the requests adapter observe bytes already decoded for the caller. The body cap applies to decoded bytes, so a small compressed response cannot bypass the inspection limit by expanding into a large body. Instrumentation does not change Accept-Encoding or perform a second decompression.

HTTPX compression works with normal buffered responses and decoded streaming methods, including `read()` / `aread()`, `iter_bytes()` / `aiter_bytes()`, and text or line iteration. The adapter decorates the response's decoded byte iterator and close method while preserving the response object, headers, bytes, and original exceptions. It waits until decoded iteration completes, including the final buffered chunks after the network stream closes, before classifying JSON-RPC content.

Gzip and deflate use HTTPX's built-in decoders. Brotli and Zstandard work when supported by the installed HTTPX version and its optional decoder dependencies. See [HTTPX response decoding](https://www.python-httpx.org/quickstart/#binary-response-content) for installation details. rpc-xray adds no runtime decoder dependency. An HTTPX decoding failure during inspection counts as `rpc_error` and still raises the original `httpx.DecodingError` to the application.

Completion means the HTTP client finished delivering decoded bytes normally. rpc-xray does no independent compression integrity check. For example, HTTPX can finish a truncated gzip stream after returning valid JSON but before delivering trailing whitespace. Both sync and async adapters then measure only the bytes HTTPX delivered.

Raw `iter_raw()` / `aiter_raw()` reads retain their original wire bytes. Compressed raw reads, unread or partially consumed responses, and bodies exceeding the decoded cap can be `unverified`. Repeated reads and closes do not count a request again. These boundaries apply equally to sync and async clients.

### Headless async service

This standalone process polls Ethereum and serves the same registry at `http://127.0.0.1:9464/metrics`. Set `RPC_URL` first. Use Ctrl+C to stop. The metrics server runs in a separate thread, so scrapes do not depend on the polling loop.

```python
import asyncio
import os
from threading import Thread
from wsgiref.simple_server import make_server

import httpx
from rpc_xray import AsyncTransport, CONTENT_TYPE, Xray

async def main():
    url = os.environ["RPC_URL"]
    telemetry = Xray()

    def metrics(environ, start_response):
        if environ["PATH_INFO"] != "/metrics" or environ["REQUEST_METHOD"] != "GET":
            start_response("404 Not Found", [])
            return []
        start_response("200 OK", [("Content-Type", CONTENT_TYPE)])
        return [telemetry.metrics().encode()]

    with make_server("127.0.0.1", int(os.getenv("PORT", "9464")), metrics) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            transport = AsyncTransport(telemetry, chain="ethereum")
            async with httpx.AsyncClient(transport=transport, timeout=5) as client:
                while True:
                    try:
                        await client.post(url, json={
                            "jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []
                        })
                    except httpx.HTTPError as error:
                        print(type(error).__name__)
                    await asyncio.sleep(15)
        finally:
            await asyncio.to_thread(server.shutdown)
            thread.join()
            telemetry.close()

try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
```

## requests without web3.py

Install `pip install 'solidrpc-rpc-xray[requests]'`. This includes the SDK's HTTPX dependency. Use the [metrics handler](#metrics-handler) with the same registry. Retries inside the requests adapter expose only the final response to rpc-xray. A successful retry can hide an intermediate HTTP 503. Set `RPC_URL` and run this example. In a service, keep the session open across calls and serve the same registry at `/metrics`.

```python
import os
import requests
from rpc_xray import Xray
from rpc_xray.requests import instrument_requests

telemetry = Xray()
try:
    with instrument_requests(requests.Session(), telemetry, chain="ethereum") as session:
        payload = {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []}
        with session.post(os.environ["RPC_URL"], json=payload, timeout=5) as response:
            print(response.json())
    print(telemetry.metrics())
finally:
    telemetry.close()
```

`instrument_requests` preserves the adapter’s retry policy. If it retries an HTTP 503 internally and returns HTTP 200 with a successful result, the metrics record one HTTP 200 and one successful call. A retry in your own application makes another observed call. Close the registry with `telemetry.close()` after all sessions finish.

## requests and web3.py

Install the `requests` extra with `pip install 'solidrpc-rpc-xray[requests]'` for a released version. Use the [wheel installation recipe](#test-and-package) for an unreleased version. Install `web3` separately when using its HTTPProvider.

```python
import requests
from web3 import HTTPProvider, Web3
from rpc_xray import Xray
from rpc_xray.requests import instrument_requests

telemetry = Xray()
session = instrument_requests(requests.Session(), telemetry, chain="ethereum")
provider = HTTPProvider(url, session=session, request_kwargs={"timeout": 4.5}, exception_retry_configuration=None)
w3 = Web3(provider)
```

Here `url` is your existing endpoint. Use the application's existing timeout and retry configuration when integrating. `instrument_requests` wraps each existing session adapter and preserves its configuration. See [how adapter retries are counted](#requests-without-web3py). Close the session when finished. Normal requests body consumption and `iter_content()` are observed, while direct lower-level raw methods other than `read()` and `stream()` are outside the adapter's inspection scope.

Read the entire decoded reply to distinguish invalid parameters on HTTP 400 (`caller_error`) from an unread HTTP 400 (`http_error`). Closing a streamed response alone cannot identify the caller mistake.

Gzip success and JSON-RPC error responses are classified when requests consumes them through `.content`, `.json()`, or `.iter_content()`. Raw `.read()` and `.stream()` calls are inspected when their bytes are unencoded or decoding is enabled with `decode_content=True` or `response.raw.decode_content = True`, and the underlying client supports that content encoding. Reading compressed raw bytes without decoding can leave a call `unverified`. The adapter never changes Accept-Encoding or performs its own decompression.

The web3.py integration supports synchronous HTTPProvider on web3.py 7 and 8. AsyncHTTPProvider uses aiohttp and is not wrapped by this release. HTTPX async clients are supported through `AsyncTransport`.

web3.py may send `eth_chainId` during `eth_call` even with SDK probes disabled. For example, 20 application reads in a local test produced 28 POSTs, including eight chain ID lookups with and without the wrapper. A valid `eth_getTransactionReceipt` reply with `result: null` counts as `ok` even when web3.py raises `TransactionNotFound`. The node answered that no receipt is available. A recognized execution revert counts as `caller_error`.

For other clients, `telemetry.start(url, chain, request_bytes)` returns an optional observation. Call `observation.finish(status, response_bytes)` once after the client's existing body read, or `observation.finish(failure="timeout")`, `failure="network"` or `failure="cancelled"`. Preserve and re-raise the original exception.

If HTTPX lacks a decoder for a response encoding, the adapter preserves the bytes HTTPX returns and records `unverified` unless HTTP indicates failure. Install the matching optional HTTPX decoder to classify JSON-RPC errors inside those responses.

## Metrics and optional probes

`rpc_xray_http_responses_total{chain,provider,status_code}` counts each observed HTTP response once, including a batch. Filter by an exact code such as `429` or `503`. An HTTP 200 carrying a JSON-RPC error increments `status_code="200"` and the corresponding RPC outcome.

If a call fails before response headers arrive, rpc-xray records the RPC outcome without an HTTP status code. The latency histogram includes exchanges classified as `timeout` or `network` and excludes those classified as `cancelled`.

The [shared specification](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md) defines all names, labels, histogram buckets, and error classifications. A batch counts each RPC call and one HTTP duration. Provider labels contain only the host and any non-default port, never credentials, paths, or query strings. Custom method names fold into `other`. Endpoints and metric series are bounded.

Supply `chain` explicitly or get `unknown`. Optional `value_per_request` and `revenue_per_hour` constructor values enable the corresponding USD gauges.

The HTTP adapter checks each endpoint and network every 15 seconds. After each interval it sends `eth_blockNumber` only if the app has supplied no valid head during that interval. Set `probe_interval_seconds=30` for 30 seconds. Intervals above 60 seconds are capped. Set `probe_interval_seconds=0` for passive measurement, including when credentials require per-request signatures. Async HTTPX polling uses the running asyncio loop. Close the transport before closing that loop. Stop polling with `close()` on the registry. See [head monitoring](https://github.com/SolidRPC/rpc-xray/blob/main/spec/README.md#head-probe).

Application traffic can also measure freshness. A successful `eth_blockNumber` response or a block object returned by `eth_getBlockByNumber("latest", false)` or its full-transaction variant updates the head, head age, last-advance and lag gauges for that chain and provider. A batch entry counts too. Reading an application response adds no calls. Head gauges are exported while observations stay fresh, up to 120 seconds after the last one, so an app that stops polling does not raise a false stale-head incident. With one observed provider the raw lag gauge is zero, but Grafana marks peer lag unavailable. A second fresh provider on the same chain makes comparison possible.

If scheduled probes are off and your application never reads the latest head, run a separate head probe through an unwrapped client and record it with `telemetry.record_probe(url, chain, head)`, or `head=None` for failure. Probe results are also counted in `rpc_xray_probe_requests_total`. Without any head observations those gauges are absent, not zero. Scraping metrics never sends a request.

## Test and package

To test an unreleased version, build and install the distributable wheel from the repository root. This example includes the requests adapter and web3.py:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install build
.venv/bin/python -m build python
.venv/bin/python -m pip install 'python/dist/solidrpc_rpc_xray-0.4.5-py3-none-any.whl[requests]' 'web3>=7,<9'
```

For an HTTPX-only app, install the same wheel without `[requests]` or `web3`. Existing applications can install the wheel into their own environment and retain their supported web3.py version. The wheel installs the package, not an editable checkout. Building it does not publish anything.

For SDK contributors, install the editable package and test dependencies from the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e './python[test,requests]'
.venv/bin/python -m pytest python/tests
.venv/bin/python -m build python
.venv/bin/python scripts/test-example.py python --gzip
```

Tests use shared classification vectors, real local HTTP fixtures, and mock transports. The gzip example check runs the complete async app, verifies error counters and recovery through `/metrics`, and stops it afterward. CI runs the compression tests against both the minimum supported HTTPX version and the latest compatible version, including a freshly installed wheel. Building the wheel and source distribution does not publish them.
