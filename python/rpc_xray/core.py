import json
import logging
import math
import re
import threading
import time
from decimal import Decimal, InvalidOperation
from typing import NamedTuple
from urllib.parse import urlsplit

from ._contract import (
    BUCKETS,
    CALLER_CODES,
    CALLER_PATTERNS,
    CHAINS,
    METHODS,
    RATE_PATTERNS,
)

VERSION = "0.3.0"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
STALE_SECONDS = 180
HEAD_FRESH_SECONDS = 120
OFFER_MONTHLY_REQUESTS = 100_000_000
OFFER_MIN_UPTIME_SECONDS = 24 * 3600
OFFER_FAILURE_RATIO = 0.01
FAILURES = {"http_error", "rate_limited", "rpc_error", "timeout", "network"}
_HEX = re.compile(r"0x[0-9a-fA-F]{1,16}")
_LOG = logging.getLogger("rpc_xray")


class HeadState(NamedTuple):
    block: int
    highest: int
    advanced: float
    seen: float
    rollback_since: float | None = None
    rollback_highest: int = 0


def chain_label(chain_id):
    return CHAINS.get(str(chain_id), f"eip155:{chain_id}")


def _invalid_constant(_):
    raise ValueError("Invalid JSON constant")


_DUPLICATE = object()


def _object(pairs):
    obj = dict(pairs)
    identifier = obj.get("id")
    if isinstance(identifier, str) and any(
        "\ud800" <= c <= "\udfff" for c in identifier
    ):
        obj["id"] = False
    if len(obj) != len(pairs):
        obj[_DUPLICATE] = True
        obj["id"] = False
    for field in ("result", "error"):
        value = obj.get(field)
        if isinstance(value, dict) and _DUPLICATE in value:
            obj["id"] = False
    return obj


def _decode(body):
    try:
        return json.loads(
            body,
            parse_constant=_invalid_constant,
            parse_float=Decimal,
            object_pairs_hook=_object,
        )
    except InvalidOperation as exc:
        raise ValueError("Invalid decimal") from exc


def _id_key(value):
    if type(value) in (int, Decimal):
        return ("number", value)
    if isinstance(value, str):
        return ("string", value)
    return None


def parse_request(body):
    try:
        payload = _decode(body)
        calls = payload if isinstance(payload, list) else [payload]
        if not calls or any(
            not isinstance(c, dict) or not isinstance(c.get("method"), str)
            for c in calls
        ):
            return None
        return isinstance(payload, list), [
            (
                _id_key(c.get("id")),
                c["method"] if c["method"] in METHODS else "other",
                c["method"] == "eth_getBlockByNumber"
                and isinstance(c.get("params"), list)
                and c["params"][:1] == ["latest"],
            )
            for c in calls
        ]
    except (ValueError, TypeError, RecursionError):
        return None


def rpc_error(error):
    error = error if isinstance(error, dict) else {}
    code = error.get("code")
    message = error.get("message", "")
    message = message.lower() if isinstance(message, str) else ""
    if code == 429 or any(p in message for p in RATE_PATTERNS):
        return "rate_limited"
    if (isinstance(code, (int, float, Decimal)) and code in CALLER_CODES) or any(
        p in message for p in CALLER_PATTERNS
    ):
        return "caller_error"
    return "rpc_error"


def classify(request, status=200, body=None, failure=None):
    if request is None:
        return []

    def all_calls(outcome):
        return [{"method": method, "outcome": outcome} for _, method, _ in request[1]]

    if failure:
        return all_calls(failure)
    if status == 429:
        return all_calls("rate_limited")
    if status >= 400:
        return all_calls("http_error")
    if body is None:
        return all_calls("unverified")
    try:
        payload = _decode(body)
    except (ValueError, TypeError, RecursionError):
        return all_calls("rpc_error")

    if (
        isinstance(payload, dict)
        and payload.get("id") is None
        and payload.get("error") is not None
    ):
        return all_calls(_outcome(payload))
    by_id = _replies(request, payload)
    return [
        {"method": method, "outcome": _outcome(by_id.get(key))}
        for key, method, _ in request[1]
    ]


def _outcome(item):
    if not item or item.get("jsonrpc", "2.0") != "2.0":
        return "rpc_error"
    if "result" in item:
        return (
            "ok"
            if item.get("jsonrpc") == "2.0" and "error" not in item
            else "rpc_error"
        )
    return rpc_error(item.get("error"))


def _replies(request, payload):
    indexed = {}
    if isinstance(payload, list) != request[0]:
        return indexed
    for item in payload if request[0] else [payload]:
        if not isinstance(item, dict) or type(item.get("id")) not in (
            str,
            int,
            Decimal,
        ):
            continue
        key = _id_key(item["id"])
        indexed[key] = None if key in indexed else item
    if request[0]:
        seen = set()
        for key, _, _ in request[1]:
            if key in seen:
                indexed.pop(key, None)
            seen.add(key)
    return indexed


def head_from(request, body):
    if request is None or body is None:
        return None
    ids = {
        key: latest
        for key, method, latest in request[1]
        if method == "eth_blockNumber" or latest
    }
    if not ids:
        return None
    try:
        payload = _decode(body)
    except (ValueError, TypeError, RecursionError):
        return None
    best = None
    for key, item in _replies(request, payload).items():
        if key not in ids or _outcome(item) != "ok":
            continue
        result = item.get("result")
        if ids[key]:
            result = result.get("number") if isinstance(result, dict) else None
        if isinstance(result, str) and _HEX.fullmatch(result):
            value = int(result, 16)
            best = value if best is None else max(best, value)
    return best


def _labels(labels):
    def escape(value):
        return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    return (
        "{" + ",".join(f'{key}="{escape(value)}"' for key, value in labels) + "}"
        if labels
        else ""
    )


class Observation:
    def __init__(self, xray, base, request, key):
        self.key = key
        self.xray, self.base, self.request = xray, base, request
        self.started = time.monotonic()
        self.done = False

    def finish(self, status=None, body=None, failure=None, *, measured_body=True):
        offer = None
        try:
            with self.xray._lock:
                if self.done:
                    return
                self.done = True
                if isinstance(body, str):
                    body = body.encode("utf-8")
                if body is not None and len(body) > self.xray.max_body_bytes:
                    body = None
                size = len(body) if body is not None and measured_body else None
                if status is not None and status >= 400:
                    failure = None
                entries = classify(
                    self.request, 200 if status is None else status, body, failure
                )
                seconds = max(0, time.monotonic() - self.started)
                for entry in entries:
                    self.xray._inc(
                        "rpc_xray_requests_total",
                        self.base
                        + (("method", entry["method"]), ("outcome", entry["outcome"])),
                    )
                if not entries:
                    return
                if isinstance(status, int) and 100 <= status <= 599:
                    if size is not None:
                        self.xray._inc("rpc_xray_response_bytes_total", self.base, size)
                        self.xray._inc("rpc_xray_sized_responses_total", self.base)
                    self.xray._inc(
                        "rpc_xray_http_responses_total",
                        self.base + (("status_code", str(status)),),
                    )
                if failure is None and (status is None or status < 400):
                    head = head_from(self.request, body)
                    if head is not None:
                        self.xray._observe_head(self.base, head)
                        if self.key in self.xray._endpoints:
                            self.xray._passive[self.key] = time.monotonic()
                self.xray._total += len(entries)
                self.xray._failed += sum(e["outcome"] in FAILURES for e in entries)
                if self.xray._total % 10_000 < len(entries):
                    offer = self.xray._offer_line()
                labels = self.base + (
                    ("method", "batch" if self.request[0] else entries[0]["method"]),
                )
                key = ("rpc_xray_request_duration_seconds", labels)
                if key in self.xray._histograms or self.xray._size() < 5000:
                    h = self.xray._histograms.setdefault(
                        key, [0, 0.0, [0] * len(BUCKETS)]
                    )
                    h[0] += 1
                    h[1] += seconds
                    for i, bucket in enumerate(BUCKETS):
                        h[2][i] += seconds <= bucket
                if seconds > 1:
                    self.xray._inc(
                        "rpc_xray_slow_seconds_total", self.base, seconds - 1
                    )
        except Exception:
            pass
        if offer:
            self.xray._emit(offer)


class Xray:
    def __init__(
        self,
        *,
        max_body_bytes=1024 * 1024,
        probe_interval_seconds=15,
        value_per_request=None,
        revenue_per_hour=None,
        offers=True,
        logger=None,
    ):
        if not isinstance(max_body_bytes, int) or max_body_bytes < 1:
            raise ValueError("max_body_bytes must be a positive integer")
        for value in (value_per_request, revenue_per_hour):
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError("monetary values must be finite and nonnegative")
        self.max_body_bytes = max_body_bytes
        self.value_per_request, self.revenue_per_hour = (
            value_per_request,
            revenue_per_hour,
        )
        self.offers = bool(offers)
        self._logger = logger
        if not isinstance(probe_interval_seconds, int) or probe_interval_seconds < 0:
            raise ValueError("probe_interval_seconds must be a nonnegative integer")
        self.probe_interval_seconds = min(60, probe_interval_seconds)
        self._pollers = {}
        self._closed = False
        self._lock = threading.RLock()
        self._passive = {}
        self._endpoints, self._counters, self._histograms, self._heads = {}, {}, {}, {}
        self._started = time.monotonic()
        self._total = self._failed = 0
        self._stale_seen = self._offered = False

    def close(self):
        from .probes import stop

        stop(self)

    def _observe_head(self, base, head):
        if dict(base)["provider"] == "other":
            return
        now = time.time()
        previous = self._heads.get(base)
        if (
            previous is None
            or now - previous.seen > HEAD_FRESH_SECONDS
            or head > previous.highest
        ):
            self._heads[base] = HeadState(head, head, now, now)
            return
        if head == previous.highest:
            previous = previous._replace(rollback_since=None)
        elif previous.rollback_since is None:
            previous = previous._replace(rollback_since=now, rollback_highest=head)
        elif now - previous.rollback_since >= HEAD_FRESH_SECONDS:
            previous = previous._replace(
                highest=max(head, previous.rollback_highest),
                advanced=now if head > previous.rollback_highest else previous.advanced,
                rollback_since=None,
            )
        elif head > previous.rollback_highest:
            previous = previous._replace(rollback_highest=head)
        if now - previous.advanced > STALE_SECONDS:
            self._stale_seen = True
        self._heads[base] = previous._replace(block=head, seen=now)

    def _offer_line(self):
        if self._offered or not self.offers:
            return None
        uptime = time.monotonic() - self._started
        if uptime < OFFER_MIN_UPTIME_SECONDS or not self._total:
            return None
        monthly = self._total / uptime * 30 * 24 * 3600
        if monthly < OFFER_MONTHLY_REQUESTS:
            return None
        if self._failed / self._total < OFFER_FAILURE_RATIO and not self._stale_seen:
            return None
        self._offered = True
        return (
            f"rpc-xray: this process sends about {round(monthly / 1_000_000)}M RPC "
            f"requests a month and {self._failed} of {self._total} failed. SolidRPC "
            "offers a 14-day free trial or $100 credit. Email hello@solidrpc.io. "
            "Set offers=False to hide this message."
        )

    def _emit(self, line):
        try:
            (self._logger or _LOG.warning)(line)
        except Exception:
            pass

    def _size(self):
        return len(self._counters) + len(self._histograms)

    def _inc(self, name, labels, value=1):
        key = (name, labels)
        if key in self._counters or self._size() < 5000:
            self._counters[key] = self._counters.get(key, 0) + value

    def _endpoint(self, url, chain):
        key = (url, chain)
        if key not in self._endpoints:
            if len(self._endpoints) >= 32:
                return (("chain", "unknown"), ("provider", "other"))
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError("HTTP URL required")
            host = parsed.hostname.lower()
            if ":" in host:
                host = f"[{host}]"
            if parsed.port and parsed.port != (443 if parsed.scheme == "https" else 80):
                host += f":{parsed.port}"
            self._endpoints[key] = (("chain", chain or "unknown"), ("provider", host))
        return self._endpoints[key]

    def start(self, url, chain, body):
        try:
            if len(body) > self.max_body_bytes:
                return None
            request = parse_request(body)
            if request is None:
                return None
            with self._lock:
                return Observation(
                    self, self._endpoint(str(url), chain), request, (str(url), chain)
                )
        except Exception:
            return None

    def record_probe(self, url, chain, head=None):
        try:
            with self._lock:
                base = self._endpoint(str(url), chain)
                valid = (
                    isinstance(head, int) and not isinstance(head, bool) and head >= 0
                )
                self._inc(
                    "rpc_xray_probe_requests_total",
                    base + (("result", "ok" if valid else "error"),),
                )
                if valid:
                    self._observe_head(base, head)
        except Exception:
            pass

    def metrics(self):
        with self._lock:
            lines, seen = [], set()

            def sample(name, kind, labels, value):
                if name not in seen:
                    seen.add(name)
                    lines.extend(
                        [
                            f"# HELP {name} rpc-xray {name.removeprefix('rpc_xray_')}.",
                            f"# TYPE {name} {kind}",
                        ]
                    )
                lines.append(f"{name}{_labels(labels)} {value}")

            for (name, labels), value in sorted(self._counters.items()):
                sample(name, "counter", labels, value)
            for (name, labels), (count, total, buckets) in sorted(
                self._histograms.items()
            ):
                if name not in seen:
                    seen.add(name)
                    lines.extend(
                        [
                            f"# HELP {name} Duration of JSON-RPC HTTP requests.",
                            f"# TYPE {name} histogram",
                        ]
                    )
                for bound, count_at_bound in zip(BUCKETS + ["+Inf"], buckets + [count]):
                    lines.append(
                        f"{name}_bucket{_labels(labels + (('le', str(bound)),))} {count_at_bound}"
                    )
                lines.extend(
                    [
                        f"{name}_sum{_labels(labels)} {total}",
                        f"{name}_count{_labels(labels)} {count}",
                    ]
                )
            now = time.time()
            fresh = {
                base: state
                for base, state in self._heads.items()
                if now - state.seen <= HEAD_FRESH_SECONDS
            }
            best = {}
            for base, state in fresh.items():
                chain = dict(base)["chain"]
                best[chain] = max(best.get(chain, 0), state.block)
            for base, state in sorted(fresh.items()):
                head, advanced = state.block, state.advanced
                for name, value in (
                    ("head_block", head),
                    ("head_last_advance_timestamp_seconds", advanced),
                    ("head_age_seconds", max(0, now - advanced)),
                    ("head_lag_blocks", best[dict(base)["chain"]] - head),
                ):
                    sample("rpc_xray_" + name, "gauge", base, value)
            for name, value in (
                ("value_per_request_usd", self.value_per_request),
                ("revenue_per_hour_usd", self.revenue_per_hour),
            ):
                if value is not None:
                    sample("rpc_xray_" + name, "gauge", (), value)
            sample("rpc_xray_offers_enabled", "gauge", (), 1 if self.offers else 0)
            sample(
                "rpc_xray_info",
                "gauge",
                (
                    ("version", VERSION),
                    ("lang", "python"),
                    ("classification", "verified"),
                ),
                1,
            )
            return "\n".join(lines) + "\n"
