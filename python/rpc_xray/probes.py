import asyncio
import threading
import time

from ._contract import PROBE_DROPPED_HEADERS, PROBE_DROPPED_HEADER_PREFIXES
from .core import head_from, parse_request

BODY = b'{"jsonrpc":"2.0","id":1,"method":"eth_blockNumber","params":[]}'
REQUEST = parse_request(BODY)
DROP_HEADERS = frozenset(PROBE_DROPPED_HEADERS).union(
    (
        "content-length",
        "content-encoding",
        "transfer-encoding",
        "accept-encoding",
        "content-type",
    )
)
DROP_PREFIXES = tuple(PROBE_DROPPED_HEADER_PREFIXES)


def headers_for(headers):
    result = dict(headers)
    for name in list(result):
        lower = name.lower()
        if lower in DROP_HEADERS or lower.startswith(DROP_PREFIXES):
            del result[name]
    result.update({"Content-Type": "application/json", "Accept-Encoding": "identity"})
    return result


class Poller:
    def __init__(self, xray, key, owner, send, loop, due):
        self.xray, self.key, self.owner, self.send = xray, key, owner, send
        self.stop = threading.Event()
        self.task = None
        self.loop = loop
        self.due = due
        if loop is not None:
            self.task = loop.create_task(self.run_async())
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

    def next_send(self):
        with self.xray._lock:
            now = time.monotonic()
            self.due = now + self.xray.probe_interval_seconds
            last = self.xray._passive.get(self.key)
            if self.stop.is_set() or (
                last is not None and now - last < self.xray.probe_interval_seconds
            ):
                return None
            return self.send

    def run(self):
        while not self.stop.wait(max(0, self.due - time.monotonic())):
            send = self.next_send()
            if send is not None:
                try:
                    body = send()
                except Exception:
                    body = None
                self.record(body)

    async def run_async(self):
        while not self.stop.is_set():
            await asyncio.sleep(max(0, self.due - time.monotonic()))
            send = self.next_send()
            if send is not None:
                try:
                    body = await asyncio.wait_for(send(), 5)
                except Exception:
                    body = None
                self.record(body)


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
        loop = asyncio.get_running_loop() if asynchronous else None
        if old and old.loop is loop and (not old.task or not old.task.done()):
            old.owner, old.send = owner, send
            return
        due = old.due if old else time.monotonic() + xray.probe_interval_seconds
        if old:
            old.cancel()
        xray._pollers[key] = Poller(xray, key, owner, send, loop, due)


def stop(xray, owner=None):
    with xray._lock:
        if owner is None:
            xray._closed = True
        for key, poller in list(xray._pollers.items()):
            if owner is None or poller.owner is owner:
                poller.cancel()
                del xray._pollers[key]
