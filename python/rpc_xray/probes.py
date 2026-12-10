import asyncio
import threading
import time

from .core import head_from, parse_request

BODY = b'{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}'
REQUEST = parse_request(BODY)


def headers_for(headers):
    result = dict(headers)
    for name in list(result):
        if name.lower().startswith(("x-b3-", "x-datadog-")) or name.lower() in (
            "traceparent",
            "tracestate",
            "baggage",
            "x-request-id",
            "request-id",
            "x-correlation-id",
            "correlation-id",
            "b3",
            "x-amzn-trace-id",
            "x-cloud-trace-context",
            "uber-trace-id",
            "sentry-trace",
            "grpc-trace-bin",
            "x-ot-span-context",
            "idempotency-key",
            "x-trace-id",
            "x-span-id",
            "content-length",
            "content-encoding",
            "transfer-encoding",
            "accept-encoding",
            "content-type",
        ):
            del result[name]
    result.update({"Content-Type": "application/json", "Accept-Encoding": "identity"})
    return result


class Poller:
    def __init__(self, xray, key, owner, send, asynchronous):
        self.xray, self.key, self.owner, self.send = xray, key, owner, send
        self.stop = threading.Event()
        self.task = None
        if asynchronous:
            self.task = asyncio.get_running_loop().create_task(self.run_async())
        else:
            threading.Thread(target=self.run, daemon=True).start()

    def cancel(self):
        self.stop.set()
        if self.task and not self.task.done() and not self.task.get_loop().is_closed():
            self.task.get_loop().call_soon_threadsafe(self.task.cancel)

    def record(self, body):
        try:
            head = head_from(REQUEST, body) if body else None
        except Exception:
            head = None
        if not self.stop.is_set():
            self.xray.record_probe(*self.key, head)

    def recent(self):
        with self.xray._lock:
            last = self.xray._passive.get(self.key)
            return (
                last is not None
                and time.monotonic() - last < self.xray.probe_interval_seconds
            )

    def run(self):
        delay = self.xray.probe_interval_seconds
        while not self.stop.wait(delay):
            if self.recent():
                delay = self.xray.probe_interval_seconds
                continue
            started = time.monotonic()
            try:
                body = self.send()
            except Exception:
                body = None
            self.record(body)
            delay = max(
                0, self.xray.probe_interval_seconds - (time.monotonic() - started)
            )

    async def run_async(self):
        delay = self.xray.probe_interval_seconds
        while not self.stop.is_set():
            await asyncio.sleep(delay)
            if self.recent():
                delay = self.xray.probe_interval_seconds
                continue
            started = time.monotonic()
            try:
                body = await asyncio.wait_for(self.send(), 5)
            except Exception:
                body = None
            self.record(body)
            delay = max(
                0, self.xray.probe_interval_seconds - (time.monotonic() - started)
            )


def track(owner, url, send, asynchronous=False):
    xray = owner.xray
    key = (str(url), owner.chain)
    with xray._lock:
        if (
            not xray.probe_interval_seconds
            or xray._closed
            or key not in xray._endpoints
        ):
            return
        old = xray._pollers.get(key)
        if old and old.owner is owner and (not old.task or not old.task.done()):
            old.send = send
            return
        if old:
            old.cancel()
        xray._pollers[key] = Poller(xray, key, owner, send, asynchronous)


def stop(xray, owner=None):
    with xray._lock:
        if owner is None:
            xray._closed = True
        for key, poller in list(xray._pollers.items()):
            if owner is None or poller.owner is owner:
                poller.cancel()
                del xray._pollers[key]
