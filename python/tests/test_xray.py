import asyncio
import importlib.util
import json
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
from prometheus_client.parser import text_string_to_metric_families

from rpc_xray import AsyncTransport, Transport, Xray, chain_label
from rpc_xray.core import classify, head_from, parse_request

ROOT = Path(__file__).resolve().parents[2]
REQUEST = b'{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}'
OK = b'{"jsonrpc":"2.0","id":1,"result":"0x10"}'


@pytest.mark.parametrize(
    "vector",
    json.loads((ROOT / "spec/vectors.json").read_text()),
    ids=lambda v: v["name"],
)
def test_shared_vectors(vector):
    assert (
        classify(
            parse_request(vector["request"]),
            vector.get("status", 200),
            vector.get("response"),
            vector.get("failure"),
        )
        == vector["expected"]
    )

    if vector.get("status") == 200 and all(
        entry["outcome"] == "rpc_error" for entry in vector["expected"]
    ):
        assert (
            head_from(parse_request(vector["request"]), vector.get("response")) is None
        )


def samples(xray):
    return [
        sample
        for family in text_string_to_metric_families(xray.metrics())
        for sample in family.samples
    ]


def test_passthrough_batch_metrics_and_privacy():
    seen = []
    body = b'[{"id":2,"error":{"code":3,"message":"revert"}},{"jsonrpc":"2.0","id":1,"result":null}]'
    batch = b'[{"id":1,"method":"eth_blockNumber"},{"id":2,"method":"eth_call"}]'

    def handle(request):
        seen.append((request.content, request.headers["x-fixture"], str(request.url)))
        return httpx.Response(200, content=body, headers={"x-response": "unchanged"})

    xray = Xray()
    with httpx.Client(
        transport=Transport(xray, chain="base", transport=httpx.MockTransport(handle))
    ) as client:
        response = client.post(
            "https://name:secret@RPC.EXAMPLE:8545/private?key=secret",
            content=batch,
            headers={"x-fixture": "test"},
        )
        assert (
            response.content == body and response.headers["x-response"] == "unchanged"
        )
    assert len(seen) == 1 and seen[0][0] == batch and seen[0][1] == "test"
    metrics = xray.metrics()
    assert all(value not in metrics for value in ["secret", "private", "name:", "key="])
    requests = [s for s in samples(xray) if s.name == "rpc_xray_requests_total"]
    assert {(s.labels["method"], s.labels["outcome"], s.value) for s in requests} == {
        ("eth_blockNumber", "ok", 1),
        ("eth_call", "caller_error", 1),
    }
    counts = [s for s in samples(xray) if s.name.endswith("duration_seconds_count")]
    assert (
        len(counts) == 1
        and counts[0].labels["method"] == "batch"
        and counts[0].value == 1
    )
    assert 'provider="rpc.example:8545"' in metrics


@pytest.mark.parametrize(
    "exception,outcome",
    [
        (httpx.ReadTimeout("timeout"), "timeout"),
        (httpx.ConnectError("offline"), "network"),
    ],
)
def test_preserves_exception(exception, outcome):
    def fail(_):
        raise exception

    xray = Xray()
    with httpx.Client(
        transport=Transport(xray, transport=httpx.MockTransport(fail))
    ) as client:
        with pytest.raises(type(exception)) as result:
            client.post("https://rpc.example", content=REQUEST)
    assert result.value is exception
    assert f'outcome="{outcome}"' in xray.metrics()


def test_stream_cap_close_and_no_read_ahead():
    reads = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for chunk in [b"x" * 80, b"y" * 80]:
                reads.append(1)
                yield chunk

    xray = Xray(max_body_bytes=100)
    with httpx.Client(
        transport=Transport(
            xray,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, stream=Stream())
            ),
        )
    ) as client:
        with client.stream("POST", "https://rpc.example", content=REQUEST) as response:
            assert not reads
            assert response.read() == b"x" * 80 + b"y" * 80
    assert len(reads) == 2
    assert 'outcome="unverified"} 1' in xray.metrics()
    assert 'outcome="rpc_error"' not in xray.metrics()


async def test_async_and_cancellation():
    xray = Xray()

    async def handle(_):
        return httpx.Response(200, content=OK)

    async with httpx.AsyncClient(
        transport=AsyncTransport(xray, transport=httpx.MockTransport(handle))
    ) as client:
        assert (await client.post("https://rpc.example", content=REQUEST)).content == OK
    assert 'outcome="ok"} 1' in xray.metrics()
    entered = asyncio.Event()

    async def blocked(_):
        entered.set()
        await asyncio.Event().wait()

    async with httpx.AsyncClient(
        transport=AsyncTransport(xray, transport=httpx.MockTransport(blocked))
    ) as client:
        task = asyncio.create_task(client.post("https://rpc.example", content=REQUEST))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    metrics = xray.metrics()
    assert 'outcome="cancelled"} 1' in metrics
    assert 'outcome="timeout"' not in metrics
    assert metrics.count('status_code="200"} 1') == 1
    assert sum(
        sample.value
        for family in text_string_to_metric_families(metrics)
        for sample in family.samples
        if sample.name == "rpc_xray_request_duration_seconds_count"
    ) == 1
    assert xray._failed == 0


def test_fail_open_non_rpc_and_streaming_request():
    xray = Xray()
    xray.start = lambda *_: (_ for _ in ()).throw(RuntimeError("telemetry failure"))
    seen = []

    def handle(request):
        seen.append(request.read())
        return httpx.Response(200, content=OK)

    with httpx.Client(
        transport=Transport(xray, transport=httpx.MockTransport(handle))
    ) as client:
        assert client.post("https://rpc.example", content=REQUEST).content == OK
        assert client.post("https://rpc.example", content=iter([REQUEST])).content == OK
    assert seen == [REQUEST, REQUEST]
    assert "rpc_xray_requests_total" not in xray.metrics()


def test_probe_metrics_concurrency_and_limits():
    xray = Xray(value_per_request=0.1, revenue_per_hour=100)

    def record():
        for _ in range(50):
            o = xray.start("https://rpc.example/secret", "ethereum", REQUEST)
            o.finish(200, OK)
            o.finish(500, b"")
            list(samples(xray))

    threads = [threading.Thread(target=record) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert 'outcome="ok"} 200' in xray.metrics()
    xray.record_probe("https://rpc.example/secret", "ethereum", 10)
    xray.record_probe("https://second.example", "ethereum", 20)
    xray.record_probe("https://rpc.example/secret", "ethereum", None)
    values = samples(xray)
    lag = next(
        s
        for s in values
        if s.name == "rpc_xray_head_lag_blocks"
        and s.labels["provider"] == "rpc.example"
    )
    assert lag.value == 10
    bounds = json.loads((ROOT / "spec/contract.json").read_text())["buckets"]
    assert {
        s.labels["le"] for s in values if s.name.endswith("duration_seconds_bucket")
    } == {*map(str, bounds), "+Inf"}
    for i in range(40):
        xray.start(f"https://rpc{i}.example", "ethereum", REQUEST).finish(200, OK)
    assert len(xray._endpoints) == 32
    assert 'provider="other"' in xray.metrics()
    assert chain_label(1) == "ethereum" and chain_label(123456) == "eip155:123456"


def test_plain_example_local_only():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    calls = []

    class Mock(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(
                json.loads(self.rfile.read(int(self.headers["content-length"])))
            )
            self.send_response(200)
            self.send_header("Content-Length", str(len(OK)))
            self.end_headers()
            self.wfile.write(OK)

        def log_message(self, *_):
            pass

    mock = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    thread = threading.Thread(target=mock.serve_forever)
    thread.start()
    spec = importlib.util.spec_from_file_location(
        "plain_python", ROOT / "examples/plain-python/server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = module.App(f"http://127.0.0.1:{mock.server_port}/secret", "ethereum", port=0)
    try:
        with httpx.Client() as client:
            for _ in range(100):
                if client.get(f"http://127.0.0.1:{app.port}/").json()["status"] == "ok":
                    break
                time.sleep(0.01)
            else:
                pytest.fail("example did not poll")
            for _ in range(5):
                response = client.get(f"http://127.0.0.1:{app.port}/metrics")
                assert (
                    "rpc_xray_requests_total" in response.text
                    and "secret" not in response.text
                )
            assert [call["method"] for call in calls] == ["eth_blockNumber"]
    finally:
        app.close()
        mock.shutdown()
        mock.server_close()
        thread.join()
    count = len(calls)
    time.sleep(1.05)
    assert len(calls) == count


def test_metric_contract():
    xray = Xray(value_per_request=0.1, revenue_per_hour=100)
    observation = xray.start("https://rpc.example", "ethereum", REQUEST)
    observation.started -= 1.5
    observation.finish(200, OK)
    xray.record_probe("https://rpc.example", "ethereum", 10)
    if path := os.environ.get("RPC_XRAY_METRICS_FIXTURE"):
        Path(path).write_text(xray.metrics())
    assert len(list(text_string_to_metric_families(xray.metrics()))) == 15
    assert gauge(xray, "rpc_xray_response_bytes_total") == len(OK)
    assert gauge(xray, "rpc_xray_sized_responses_total") == 1


def gauge(xray, name, provider="rpc.example"):
    return next(
        (
            s.value
            for s in samples(xray)
            if s.name == name and s.labels.get("provider") == provider
        ),
        None,
    )


def test_passive_head_from_block_number_answers():
    xray = Xray()
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    assert gauge(xray, "rpc_xray_head_block") == 16
    batch = b'[{"id":"a","method":"eth_call"},{"id":"b","method":"eth_blockNumber"}]'
    for bad in (
        b'{"jsonrpc":"2.0","id":"a","result":"0xffff"}',
        b'{"result":"0xffff"}',
    ):
        xray.start("https://rpc.example", "ethereum", batch).finish(200, bad)
        assert gauge(xray, "rpc_xray_head_block") == 16
    answer = b'[{"jsonrpc":"2.0","id":"b","result":"0x20"},{"jsonrpc":"2.0","id":"a","result":"0x99"}]'
    xray.start("https://rpc.example", "ethereum", batch).finish(200, answer)
    assert gauge(xray, "rpc_xray_head_block") == 32
    for body in (
        b'{"jsonrpc":"2.0","id":2,"result":"0x1"}',
        b'{"jsonrpc":"2.0","id":1,"result":"latest"}',
        b'{"id":1,"error":{"code":-32000,"message":"x"}}',
    ):
        xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, body)
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(
        500, b'{"jsonrpc":"2.0","id":1,"result":"0x99"}'
    )
    assert gauge(xray, "rpc_xray_head_block") == 32
    call = b'{"id":1,"method":"eth_call"}'
    xray.start("https://other.example", "ethereum", call).finish(
        200, b'{"jsonrpc":"2.0","id":1,"result":"0x99"}'
    )
    assert gauge(xray, "rpc_xray_head_block", "other.example") is None
    assert gauge(xray, "rpc_xray_probe_requests_total") is None


@pytest.mark.parametrize(
    "response,expected,head",
    [
        ({"id": 1, "result": "0x20"}, "rpc_error", None),
        ({"id": 2, "result": "0x20"}, "rpc_error", None),
        ({"id": None, "result": "0x20"}, "rpc_error", None),
        ({"id": 1, "error": {"code": 429}}, "rpc_error", None),
        ({"id": None, "error": {"code": 429}}, "rate_limited", None),
        ({"error": {"code": -32600}}, "caller_error", None),
    ],
)
def test_batch_single_object(response, expected, head):
    xray = Xray()
    batch = b'[{"id":1,"method":"eth_blockNumber"},{"id":2,"method":"eth_getBalance"}]'
    xray.start("https://rpc.example", "ethereum", batch).finish(
        200, json.dumps(response).encode()
    )
    counts = [s for s in samples(xray) if s.name == "rpc_xray_requests_total"]
    assert {(s.labels["method"], s.labels["outcome"], s.value) for s in counts} == {
        ("eth_blockNumber", expected, 1),
        ("eth_getBalance", expected, 1),
    }
    assert gauge(xray, "rpc_xray_head_block") == head


def test_relative_head_lag_after_backwards_observation(monkeypatch):
    xray = Xray()
    url = "https://rpc.example"
    peer = "https://peer.example"
    monkeypatch.setattr(time, "time", lambda: 1000)
    xray.record_probe(url, "ethereum", 160)
    xray.record_probe(peer, "ethereum", 159)
    for timestamp in (1001, 1002):
        monkeypatch.setattr(time, "time", lambda: timestamp)
        xray.start(url, "ethereum", REQUEST).finish(
            200, b'{"jsonrpc":"2.0","id":1,"result":"0x96"}'
        )
        assert gauge(xray, "rpc_xray_head_block") == 150
        assert gauge(xray, "rpc_xray_head_lag_blocks") == 9
        assert gauge(xray, "rpc_xray_head_lag_blocks", "peer.example") == 0
        assert gauge(xray, "rpc_xray_head_last_advance_timestamp_seconds") == 1000
    monkeypatch.setattr(time, "time", lambda: 1003)
    xray.record_probe(url, "ethereum", 151)
    assert gauge(xray, "rpc_xray_head_lag_blocks") == 8
    for height in (160, 159, 160):
        xray.record_probe(url, "ethereum", height)
        assert gauge(xray, "rpc_xray_head_last_advance_timestamp_seconds") == 1000
    xray.record_probe(url, "ethereum", 161)
    assert gauge(xray, "rpc_xray_head_last_advance_timestamp_seconds") == 1003


def test_passive_head_expires_when_app_stops_polling(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1000)
    xray = Xray()
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    monkeypatch.setattr(time, "time", lambda: 1600)
    assert gauge(xray, "rpc_xray_head_age_seconds") is None
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    assert "# HELP rpc_xray_head_age_seconds Seconds since the first observed head" in xray.metrics()
    assert gauge(xray, "rpc_xray_head_age_seconds") < 5
    assert not xray._stale_seen


def test_offer_enabled_by_default_and_logged_once():
    lines = []
    xray = Xray(logger=lines.append)
    assert gauge(xray, "rpc_xray_offers_enabled", None) == 1
    xray._started -= 24 * 3600
    xray._total, xray._failed = 39_999_999, 500_000
    for _ in range(3):
        xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    xray._total = 49_999_999
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    assert len(lines) == 1
    assert "hello@solidrpc.io" in lines[0] and "offers=False" in lines[0]
    assert "\u2014" not in lines[0]


def test_offer_requires_problems_and_volume():
    lines = []
    healthy = Xray(logger=lines.append)
    healthy._started -= 24 * 3600
    healthy._total = 39_999_999
    healthy.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    quiet = Xray(logger=lines.append)
    quiet._started -= 30 * 24 * 3600
    quiet._total, quiet._failed = 9_999, 5_000
    quiet.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    off = Xray(offers=False, logger=lines.append)
    off._started -= 24 * 3600
    off._total, off._failed = 39_999_999, 5_000_000
    off.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    assert lines == []
    assert gauge(off, "rpc_xray_offers_enabled", None) == 0


def test_offer_logger_failure_is_swallowed():
    def boom(_):
        raise RuntimeError("logger down")

    xray = Xray(logger=boom)
    xray._started -= 24 * 3600
    xray._total, xray._failed = 39_999_999, 5_000_000
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(200, OK)
    assert xray._offered


def test_passive_latest_block_batch():
    request = b'[{"method":"eth_getBlockByNumber","params":["latest",false],"id":1},{"method":"eth_getBlockByNumber","params":["safe",false],"id":2},{"method":"eth_getBlockByNumber","params":["latest",false],"id":3}]'
    response = b'[{"jsonrpc":"2.0","id":2,"result":{"number":"0xffff"}},{"jsonrpc":"2.0","id":1,"result":{"number":"0x29"}},{"jsonrpc":"2.0","id":3,"result":{"number":"wrong"}},{"jsonrpc":"2.0","id":9,"result":{"number":"0xff"}}]'
    xray = Xray()
    xray.start("https://rpc.example", "ethereum", request).finish(200, response)
    assert gauge(xray, "rpc_xray_head_block") == 41


def test_http_status_is_per_exchange():
    xray = Xray()
    batch = b"[" + REQUEST + b"," + REQUEST + b"]"
    for status in (200, 418, 429, 503):
        xray.start("https://rpc.example", "ethereum", batch).finish(status, b"{}")
    xray.start("https://rpc.example", "ethereum", REQUEST).finish(failure="timeout")
    codes = {
        s.labels["status_code"]: s.value
        for s in samples(xray)
        if s.name == "rpc_xray_http_responses_total"
    }
    assert codes == {"200": 1, "418": 1, "429": 1, "503": 1}


def test_adapter_guide_discloses_default_probes_and_passive_mode():
    guide = (ROOT / "python/README.md").read_text()
    setup = guide.split("The adapters observe buffered POST requests.", 1)[1].split("\n\n", 1)[0]
    assert "never reads ahead, retries, or starts RPC calls" not in guide
    assert "eth_blockNumber" in setup
    assert f"{Xray().probe_interval_seconds} seconds" in setup
    assert "probe_interval_seconds=0" in setup


def test_scheduled_probe_refresh_and_shutdown():
    assert Xray().probe_interval_seconds == 15
    assert Xray(probe_interval_seconds=120).probe_interval_seconds == 60
    calls = []

    def respond(request):
        calls.append(
            (json.loads(request.content)["method"], request.headers["authorization"])
        )
        return httpx.Response(200, content=OK)

    xray = Xray(probe_interval_seconds=1)
    transport = Transport(
        xray, chain="ethereum", transport=httpx.MockTransport(respond)
    )
    with httpx.Client(transport=transport) as client:
        for token in ("old", "new"):
            client.post(
                "https://rpc.example",
                content=REQUEST.replace(b"eth_blockNumber", b"eth_call"),
                headers={"authorization": token},
            )
        limit = time.monotonic() + 4
        while "rpc_xray_head_block{" not in xray.metrics() and time.monotonic() < limit:
            time.sleep(0.02)
        assert 'result="ok"} 1' in xray.metrics()
    time.sleep(1.1)
    assert calls == [
        ("eth_call", "old"),
        ("eth_call", "new"),
        ("eth_blockNumber", "new"),
    ]


@pytest.mark.asyncio
async def test_async_probe_rejects_mismatched_reply():
    async def respond(request):
        return httpx.Response(200, content=OK.replace(b'"id":1', b'"id":2'))

    xray = Xray(probe_interval_seconds=1)
    transport = AsyncTransport(
        xray, chain="ethereum", transport=httpx.MockTransport(respond)
    )
    async with httpx.AsyncClient(transport=transport) as client:
        await client.post("https://rpc.example", content=REQUEST)
        for _ in range(200):
            if 'result="error"} 1' in xray.metrics():
                break
            await asyncio.sleep(0.02)
        assert 'result="error"} 1' in xray.metrics()
        assert "rpc_xray_head_block{" not in xray.metrics()
        xray.close()


@pytest.mark.asyncio
async def test_recent_head_skips_only_its_endpoint_then_resumes():
    seen = []

    async def respond(request):
        assert request.headers["x-vendor-key"] == "secret"
        if request.headers.get("traceparent"):
            assert request.headers["x-request-id"] == "id"
        else:
            assert "x-request-id" not in request.headers
            seen.append(request.url.path)
        return httpx.Response(200, content=OK)

    xray = Xray(probe_interval_seconds=1)
    transport = AsyncTransport(
        xray, chain="ethereum", transport=httpx.MockTransport(respond)
    )
    async with httpx.AsyncClient(transport=transport) as client:
        for path in ("/active", "/other"):
            await client.post(
                "https://rpc.example" + path,
                content=REQUEST
                if path == "/active"
                else REQUEST.replace(b"eth_blockNumber", b"eth_call"),
                headers={
                    "Traceparent": "trace",
                    "X-Request-ID": "id",
                    "X-Vendor-Key": "secret",
                },
            )
        for _ in range(80):
            xray.start("https://rpc.example/active", "ethereum", REQUEST).finish(
                200, OK
            )
            if seen:
                break
            await asyncio.sleep(0.05)
        assert seen == ["/other"]
        for _ in range(80):
            if "/active" in seen:
                break
            await asyncio.sleep(0.05)
        assert "/active" in seen


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_shared_clients_preserve_probe_schedule(asynchronous):
    xray = Xray(probe_interval_seconds=1)
    url = "https://rpc.example"
    calls = []

    def reply(request):
        calls.append(json.loads(request.content)["method"])
        return httpx.Response(200, content=OK)

    if asynchronous:
        clients = [
            httpx.AsyncClient(
                transport=AsyncTransport(xray, transport=httpx.MockTransport(reply))
            )
            for _ in range(2)
        ]
    else:
        clients = [
            httpx.Client(
                transport=Transport(xray, transport=httpx.MockTransport(reply))
            )
            for _ in range(2)
        ]
    try:
        index = 0
        deadline = time.monotonic() + 4
        while "eth_blockNumber" not in calls and time.monotonic() < deadline:
            response = clients[index % 2].post(url, json={"id": 1, "method": "eth_call"})
            if asynchronous:
                response = await response
            response.raise_for_status()
            index += 1
            await asyncio.sleep(0.05)
        assert calls.count("eth_blockNumber") == 1
        assert 'result="ok"} 1' in xray.metrics()
    finally:
        xray.close()
        for client in clients:
            if asynchronous:
                await client.aclose()
            else:
                client.close()


@pytest.mark.parametrize("mode", ["recovering", "alternating", "frozen"])
def test_progress_after_sustained_rollback(monkeypatch, mode):
    xray = Xray()
    url = "https://rpc.example"
    now = 1000
    monkeypatch.setattr(time, "time", lambda: now)
    xray.record_probe(url, "base", 1000)
    for i in range(80):
        now += 5
        head = {"recovering": 900 + i, "alternating": 999 + i % 2, "frozen": 900}[mode]
        xray.record_probe(url, "base", head)
        expected = now if mode == "recovering" and i >= 24 else 1000
        assert gauge(xray, "rpc_xray_head_last_advance_timestamp_seconds") == expected
        assert gauge(xray, "rpc_xray_head_age_seconds") == now - expected
        assert gauge(xray, "rpc_xray_head_block") == head


@pytest.mark.parametrize(
    "interval,first,recovery_step", [(15, 999, 10), (15, 990, 10), (59.99, 900, 3)]
)
def test_rolling_high_expires_during_recovery(monkeypatch, interval, first, recovery_step):
    xray = Xray()
    url = "https://rpc.example"
    now = 1000
    monkeypatch.setattr(time, "time", lambda: now)
    for step, height in enumerate([1000, first, *range(900, 914)]):
        now = 1000 + step * interval
        xray.record_probe(url, "base", height)
        expected = 1000 if step < recovery_step else now
        assert gauge(xray, "rpc_xray_head_last_advance_timestamp_seconds") == expected
