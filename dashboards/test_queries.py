import re
import json
from pathlib import Path


def load(uid):
    dashboard = json.loads(Path(__file__).with_name(uid + ".json").read_text())
    assert dashboard["uid"] == uid
    return dashboard


performance = load("rpc-xray")
errors = load("rpc-xray-errors")
rows = []
for dashboard, other, expected in [
    (
        performance,
        errors,
        ["Overview", "Performance by network", "Performance by provider"],
    ),
    (errors, performance, ["Error analytics", "Incidents", "Fleet history"]),
]:
    ids = [panel["id"] for panel in dashboard["panels"]]
    assert len(ids) == len(set(ids)), dashboard["uid"]
    assert [p["title"] for p in dashboard["panels"] if p["type"] == "row"] == expected
    assert [v["name"] for v in dashboard["templating"]["list"]] == [
        "job",
        "network",
        "provider",
    ]
    link = dashboard["links"][0]
    assert link["title"] == other["title"]
    assert link["url"].startswith(f"d/{other['uid']}/")
    assert link["includeVars"] and link["keepTime"]
    assert dashboard["panels"][0]["gridPos"]["y"] == 0
    assert all(not p["collapsed"] for p in dashboard["panels"] if p["type"] == "row")
    for panel in dashboard["panels"]:
        if panel["type"] == "row":
            rows.append((panel["title"], list(panel.get("panels", []))))
        else:
            rows[-1][1].append(panel)
panels = {p["title"]: p for _, section in rows for p in section}
assert len(panels) == sum(len(section) for _, section in rows)
for title, section in rows:
    occupied = set()
    for panel in section:
        grid = panel["gridPos"]
        cells = {
            (x, y)
            for x in range(grid["x"], grid["x"] + grid["w"])
            for y in range(grid["y"], grid["y"] + grid["h"])
        }
        assert grid["x"] >= 0 and grid["x"] + grid["w"] <= 24
        assert cells and not cells & occupied, panel["title"]
        occupied.update(cells)
    if title in {"Incidents", "Error analytics", "Fleet history"}:
        strip = [p for p in section if p["gridPos"]["y"] == section[0]["gridPos"]["y"]]
        assert all(p["type"] in {"stat", "gauge"} for p in strip)
        assert sum(p["gridPos"]["w"] for p in strip) == 24


for panel in panels.values():
    if panel["type"] == "piechart":
        labels = []
        assert panel["options"]["displayLabels"] == labels, panel["title"]


network_table = panels["Network performance · 5m"]
assert network_table["gridPos"]["w"] >= 19
assert network_table["fieldConfig"]["defaults"]["custom"]["minWidth"] >= 120
assert panels["Latest head and probes"]["gridPos"]["w"] == 24
assert panels["Latest head and probes"]["gridPos"]["h"] >= 9
for title in ("Providers by traffic", "Networks by traffic"):
    ranking = panels[title]
    assert ranking["type"] == "table" and ranking["gridPos"]["h"] >= 9
    assert ranking["options"]["sortBy"] == [{"displayName": "Calls", "desc": True}]
    assert ranking["targets"][0]["format"] == "table"
load_pie = panels["Provider Load Distribution"]
assert load_pie["gridPos"]["w"] >= 12 and load_pie["gridPos"]["h"] >= 15
assert load_pie["options"]["legend"]["placement"] == "bottom"
assert load_pie["options"]["legend"]["values"] == ["value"]

for title, legend in [
    ("Status Code Distribution per Network", "{{chain}} · {{status_code}}"),
    ("HTTP errors by provider", "{{provider}} · {{status_class}}"),
]:
    bars = panels[title]
    assert bars["type"] == "bargauge" and bars["gridPos"]["w"] >= 12
    assert bars["options"]["orientation"] == "horizontal"
    assert bars["gridPos"]["h"] >= (10 if bars["id"] == 69 else 15)
    assert bars["options"]["sizing"] == "manual"
    assert bars["options"]["namePlacement"] == "left"
    assert bars["options"]["valueMode"] == "text"
    assert bars["targets"][0]["legendFormat"] == legend
    labels = re.findall(r"{{(\w+)}}", legend)
    assert bars["fieldConfig"]["defaults"]["displayName"] == " · ".join(
        "${__field.labels." + label + "}" for label in labels
    )
    assert bars["targets"][0]["instant"] and bars["targets"][0]["expr"].startswith("sort_desc(")

by_id = {panel["id"]: panel for panel in panels.values()}
for panel_id, limit in [(38, 0.05), (39, 0.05), (77, 180), (78, 120), (79, 1)]:
    panel = by_id[panel_id]
    label = f"{limit:.0%}" if limit < 1 else f"{limit} s"
    assert panel["gridPos"]["h"] >= (9 if limit < 1 else 13)
    assert panel["title"].endswith(f" · {label} limit")
    assert panel["targets"][0]["expr"].startswith(f"vector({limit}) ")
    assert panel["targets"][0]["legendFormat"] == f"Threshold · {label}"


def check(
    title, values, *, ref=0, job=".*", chain=".*", provider=".*", window="5m", rate_seconds=60, step_ms=15000
):
    expr = panels[title]["targets"][ref]["expr"]
    for name, value in {
        "$__interval_ms": str(step_ms),
        "${__to:date:seconds}": "600",
        "$__range_s": str(int(window[:-1]) * 60),
        "$__range": window,
        "$__rate_interval_ms": str(rate_seconds * 1000),
        "$__rate_interval": f"{rate_seconds}s",
        "$job": job,
        "$network": chain,
        "$provider": provider,
    }.items():
        expr = expr.replace(name, value)
    return {
        "expr": expr,
        "eval_time": "10m",
        "exp_samples": [{"labels": labels, "value": value} for labels, value in values],
    }


def count(outcome, values, provider="west.test"):
    labels = (
        f'chain="ethereum",provider="{provider}",method="eth_call",outcome="{outcome}"'
    )
    return {"series": f"rpc_xray_requests_total{{{labels}}}", "values": values}


def scalar(value):
    return [("{}", value)]


def test(name, inputs, checks, *, interval="30s"):
    return {
        "name": name,
        "interval": interval,
        "input_series": inputs,
        "promql_expr_test": checks,
    }


ok = count("ok", "12x20")
first = "_x18 1 1"
outcomes = ["http_error", "timeout", "rpc_error"]
verified_info = {"series": 'rpc_xray_info{classification="verified"}', "values": "1x20"}
tests = [
    test(
        "passive observations restore coverage only for their own provider",
        [
            ok, count("ok", "12x20", "east.test"),
            {"series": "rpc_xray:incident_any", "values": "0x20"},
            {"series": 'rpc_xray_head_block{chain="ethereum",provider="west.test"}', "values": "100x20"},
        ],
        [
            check("Status", scalar(4)),
            check("Status", scalar(0), provider="west.test"),
            check("Incident history", [('{incident="Quiet"}', 0)], provider="west.test"),
            check("Latest head and probes", [
                ('{chain="ethereum",provider="west.test"}', 1),
                ('{chain="ethereum",provider="east.test"}', 0),
            ]),
        ],
    ),
    test(
        "a flat unverified counter without a baseline cannot imply full coverage",
        [
            dict(verified_info, values="_x12 1x7"),
            count("ok", "_x12 0+10x7"),
            count("unverified", "_x12 1x7"),
        ],
        [check("Classification coverage", [])],
    ),
    test(
        "legacy exporters cannot claim coverage",
        [
            count("ok", "0+2x20"),
            verified_info,
            {"series": 'rpc_xray_info{version="0.2.1"}', "values": "1x20"},
        ],
        [check("Classification coverage", []), check("Unverified", [])],
    ),
    test(
        "mixed coverage",
        [
            verified_info,
            count("ok", "0+8x20"),
            count("http_error", "0+2x20"),
            count("unverified", "0+10x20"),
        ],
        [
            check("Classification coverage", scalar(0.5)),
            check("Unverified", scalar(100)),
            check("Est. requests", scalar(200)),
            check("Est. errors", scalar(20)),
            check("Success rate", scalar(0.8)),
            check("Provider error rate", scalar(0.2)),
            check("Last chart sample", scalar(600000)),
        ],
    ),
    test(
        "caller cancellations count as traffic but cannot dilute failures",
        [verified_info, count("ok", "0+9x20"), count("timeout", "0+1x20"), count("cancelled", "0+10x20")],
        [
            check("Est. requests", scalar(200)),
            check("Classified calls", scalar(100)),
            check("Classified requests", scalar(100)),
            check("Classification coverage", scalar(1)),
            check("Est. errors", scalar(10)),
            check("Errors/s", scalar(1 / 30)),
            check("Success rate over time", scalar(0.9)),
            check("Provider error rate", scalar(0.1)),
        ],
    ),
    test(
        "cancellations alone imply neither failures nor success",
        [verified_info, count("cancelled", "0+10x20")],
        [
            check("Est. requests", scalar(100)),
            check("Est. errors", scalar(0)),
            check("Classified calls", scalar(0)),
            check("Unverified", scalar(0)),
            check("Success rate", []),
            check("Provider error rate", []),
        ],
    ),
    test(
        "unknown only",
        [verified_info, count("unverified", "0+10x20")],
        [
            check("Classification coverage", scalar(0)),
            check("Unverified", scalar(100)),
            check("Est. errors", scalar(0)),
            check("Success rate", []),
            check("Success rate over time", []),
            check("Provider error rate", []),
        ],
    ),
    test(
        "errors per second includes rejected calls and uses the selected duration",
        [
            count("ok", "0+75x20"),
            count("caller_error", "0+2x20"),
            count("timeout", "0+3x20"),
            count("ok", "0+20x20", "north.test"),
        ],
        [
            check("Errors/s", scalar(5 / 30)),
            check("Errors/s", scalar(5 / 30), window="2m"),
            check("Errors/s", [], chain="base"),
            check("Provider error rate", scalar(0.03)),
            check("Errors/s", scalar(0), provider="north.test"),
            check("HTTP errors by code", []),
        ],
    ),
    test(
        "a healthy scrape before the first errors establishes a zero baseline",
        [
            {"series": 'rpc_xray_info{lang="js",version="0.2.0"}', "values": "1x20"},
            count("ok", "0+3x20"),
            count("http_error", "_x19 10"),
            count("caller_error", "_x19 2"),
        ],
        [
            check("Est. errors", scalar(12)),
            check("Provider failures", scalar(10)),
            check("Est. requests", scalar(42)),
            check("Success rate", scalar(1 - 12 / 42)),
            check("Errors/s", scalar(12 / 300)),
            check("Est. errors", scalar(12), window="1m"),
        ],
    ),
    test(
        "a pre-existing counter is never counted in full after a missed sample",
        [
            {"series": 'rpc_xray_info{lang="js",version="0.2.0"}', "values": "1x20"},
            count("ok", "100x15 _ 100x3"),
        ],
        [check("Est. requests", scalar(0))],
    ),
    test(
        "isolated first failures remain visible when the counter stays flat",
        [ok, {"series": 'rpc_xray_info{lang="js",version="0.2.0"}', "values": "1x20"}]
        + [count(outcome, first) for outcome in outcomes]
        + [count("ok", "100x20", "north.test")],
        [
            check("Est. requests", scalar(3), provider="west.test"),
            check("Provider failures", scalar(3), provider="west.test"),
            check(
                "Observed errors by outcome",
                [(f'{{outcome="{s}"}}', 1) for s in outcomes],
            ),
            check("Provider failures", scalar(0), provider="north.test"),
        ],
    ),
    test(
        "caller rejections are visible separately from provider faults",
        [count("caller_error", "0+1x20")],
        [
            check("Errors/s", scalar(1 / 30)),
            check("Provider error rate", scalar(0)),
            check("Caller errors", scalar(10)),
        ],
    ),
    test(
        "request success without a head cannot establish head health",
        [ok, {"series": "rpc_xray:incident_any", "values": "0x20"}],
        [
            check("Provider failures", scalar(0)),
            check("Firing", scalar(0)),
            check("Status", scalar(4)),
            check("Block lag", []),
            check("Head age", []),
            check("Incident history", [('{incident="Missing heads"}', 4)]),
        ],
    ),
    test(
        "data without the incident rule group cannot establish alert health",
        [ok],
        [
            check("Firing", []),
            check("Pending", []),
            check("Status", scalar(3)),
            check("Incident history", [('{incident="Awaiting rules"}', 2)]),
        ],
    ),
    test(
        "an empty selection stays unmeasured",
        [],
        [
            check(t, [])
            for t in [
                "Est. requests",
                "Provider failures",
                "Firing",
                "Head age",
                "Fleet forecast",
                "Chain block rate",
            ]
        ],
    ),
    test(
        "head age uses the oldest host after taking each host's latest report",
        [
            {
                "series": f'rpc_xray_head_last_advance_timestamp_seconds{{job="prod",chain="base",provider="mycompany.com",rpc_xray_host="{host}",instance="{instance}"}}',
                "values": values,
            }
            for host, instance, values in [
                ("node-a.mycompany.com", "1", "0+30x20"),
                ("node-a.mycompany.com", "2", "0x20"),
                ("node-b.mycompany.com", "1", "0 30x19"),
            ]
        ],
        [
            check("Head age", scalar(570)),
            check("Head age · 180 s limit", [('{job="prod",chain="base",provider="mycompany.com"}', 570)], ref=1),
            check("Latest head and probes", [('{chain="base",provider="mycompany.com"}', 570)], ref=2),
        ],
    ),
    test(
        "head age stays nonnegative when the exporter clock is ahead",
        [
            {
                "series": 'rpc_xray_head_last_advance_timestamp_seconds{chain="ethereum",provider="west.test"}',
                "values": "601x20",
            }
        ],
        [check("Head age", scalar(0))],
    ),
    test(
        "block rate follows chain selection across all providers",
        [
            {
                "series": 'rpc_xray:chain_blocks_per_second{chain="ethereum"}',
                "values": "0.08x20",
            },
            {
                "series": 'rpc_xray:chain_blocks_per_second{chain="base"}',
                "values": "0.5x20",
            },
        ],
        [
            check(
                "Chain block rate",
                [('{chain="ethereum"}', 0.08)],
                chain="ethereum",
                provider="west.test",
            ),
            check("Chain block rate", [], chain="polygon"),
        ],
    ),
    test(
        "one call per HTTP 200 stays aligned across an outcome change and a missing final scrape",
        [
            dict(verified_info, values="_x11 1x8"),
            count("ok", "_x11 12 27 32x6"),
            count("rpc_error", "_x13 10+15x6"),
            {
                "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="200"}',
                "values": "_x11 12+15x8",
            },
        ],
        [
            check("Est. requests", scalar(120)),
            check("Successful calls", scalar(20)),
            check("Providers by traffic", [('{provider="west.test"}', 120)]),
            check("Networks by traffic", [('{chain="ethereum"}', 120)]),
            check("Est. errors", scalar(100)),
            check("HTTP classes · est.", [('{status_class="2xx"}', 120)]),
            check("Est. requests", scalar(45), window="2m"),
            check("HTTP classes · est.", [('{status_class="2xx"}', 45)], window="2m"),
        ],
    ),
    test(
        "batches and calls without headers keep different HTTP and RPC totals",
        [
            verified_info,
            count("ok", "0+3x20"),
            count("timeout", "0+1x20"),
            {
                "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="200"}',
                "values": "0+1x20",
            },
        ],
        [
            check("Est. requests", scalar(40)),
            check("Est. errors", scalar(10)),
            check("HTTP classes · est.", [('{status_class="2xx"}', 10)]),
        ],
    ),
    test(
        "range increases survive a process restart",
        [count("ok", "100x18 0 2"), count("http_error", "10x18 0 1")],
        [
            check("Est. requests", scalar(3)),
            check("Provider failures", scalar(1)),
            check("Provider error rate", scalar(1 / 3)),
        ],
    ),
    test(
        "only incident alerts contribute to counts and history",
        [
            ok,
            {
                "series": 'ALERTS{alertname="RpcXraySlow",alertstate="firing",rpc_xray="incident",chain="ethereum",provider="west.test"}',
                "values": "1x20",
            },
            {
                "series": 'ALERTS{alertname="ArchiveReadErrors",alertstate="firing",rpc_xray="incident",chain="ethereum",provider="west.test"}',
                "values": "1x20",
            },
            {
                "series": 'ALERTS{alertname="RpcXrayTrialOffer",alertstate="firing"}',
                "values": "1x20",
            },
        ],
        [
            check("Firing", scalar(2)),
            check("Status", scalar(2)),
            check(
                "Incident history",
                [
                    ('{alertname="ArchiveReadErrors",incident="ArchiveReadErrors"}', 1),
                    ('{alertname="RpcXraySlow",incident="Slow"}', 1),
                ],
            ),
            check("Firing", [], provider="north.test"),
        ],
    ),
]


def steady_traffic(scrape, gap_start=0, gap_end=0):
    times = range(0, 601, scrape)
    values = ["_" if gap_start < t <= gap_end else str(t) for t in times]
    info = " ".join("_" if v == "_" else "1" for v in values)
    return [
        dict(verified_info, values=info),
        count("ok", " ".join(values)),
        {
            "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="200"}',
            "values": " ".join(values),
        },
    ]


for gap in (60, 120, 240):
    tests.append(
        test(
            f"one call per second after {gap}s of missed scrapes",
            steady_traffic(15, 540 - gap, 540),
            [
                check("Request rate over time", scalar(1)),
                check("Traffic by method", [('{method="eth_call"}', 1)]),
            ],
            interval="15s",
        )
    )

for scrape, at in [(60, "10m"), (10, "10m5s")]:
    query = check("Request rate over time", scalar(1), rate_seconds=75)
    query["eval_time"] = at
    tests.append(
        test(
            f"75s rate window with a {scrape}s scrape interval",
            steady_traffic(scrape),
            [query],
            interval=f"{scrape}s",
        )
    )

tests.extend(
    [
        test(
            "a stale baseline before the selected range cannot inflate totals or rates",
            steady_traffic(15, 60, 300),
            [
                check("Est. requests", scalar(285)),
                check("HTTP classes · est.", [('{status_class="2xx"}', 285)]),
                check("Request rate", scalar(285 / 300)),
                check("Network performance · 5m", [('{chain="ethereum"}', 1)]),
                check(
                    "Provider failures · 5m",
                    [('{chain="ethereum",provider="west.test"}', 300)],
                ),
            ],
            interval="15s",
        ),
        test(
            "an old exporter observation alone cannot establish a zero baseline",
            [
                dict(verified_info, values="1x2 _x8 1x9"),
                count("ok", "_x11 100+2x9"),
            ],
            [check("Est. requests", scalar(18))],
        ),
        test(
            "a stale marker invalidates the previous counter and exporter baseline",
            [
                dict(verified_info, values="1x9 stale 1x9"),
                count("ok", "0+2x9 stale 100+2x9"),
            ],
            [check("Est. requests", scalar(18))],
        ),
        test(
            "a recent pre-range scrape still counts the first interval",
            [count("ok", "0+2x9 _ 100+2x9")],
            [check("Est. requests", scalar(100))],
        ),
        test(
            "a baseline a full minute before the range is too old",
            [count("ok", "0+2x8 _x2 100+2x9")],
            [check("Est. requests", scalar(18))],
        ),
        test(
            "ignore the gap but keep counter resets inside the range",
            [count("ok", "0 30 60 _x8 100 120 0 2x6")],
            [check("Est. requests", scalar(22))],
        ),
        test(
            "a counter reset during a gap starts the range at its first new reading",
            [count("ok", "0 30 60 _x8 10 12x8")],
            [check("Est. requests", scalar(2))],
        ),
        test(
            "a single observation with a prior baseline is measurable",
            [count("ok", "_x10 100 _x9 107")],
            [check("Est. requests", scalar(7))],
        ),
        test(
            "a single observation after an old baseline is unmeasured",
            [count("ok", "0 30 60 _x17 100")],
            [check("Est. requests", [])],
        ),
        test(
            "a new counter after a healthy scrape includes its first calls",
            [verified_info, count("ok", "_x20 7")],
            [check("Est. requests", scalar(7)), check("Successful calls", scalar(7))],
        ),
    ]
)


def head(provider, instance, value):
    return {
        "series": f'rpc_xray_head_block{{chain="ethereum",provider="{provider}",instance="{instance}"}}',
        "values": f"{value}x20",
    }


lag = {
    "series": 'rpc_xray_head_lag_blocks{chain="ethereum",provider="west.test",instance="one"}',
    "values": "3x20",
}
lag_time = {
    "series": 'rpc_xray:head_lag_seconds{chain="ethereum",provider="west.test"}',
    "values": "150x20",
}
tests.append(
    test(
        "provider summaries identify the busiest and slowest hosts over the selected range",
        [count("ok", "0+4x20"), count("ok", "0+30x20", "north.test")]
        + [
            {
                "series": f'rpc_xray_request_duration_seconds_bucket{{chain="ethereum",provider="{host}",le="{bound}"}}',
                "values": f"0+{rate}x20",
            }
            for host, fast, slow in [("west.test", 0, 10), ("north.test", 10, 10)]
            for bound, rate in [("0.1", fast), ("1", slow), ("+Inf", slow)]
        ],
        [
            check("Busiest provider", [('{provider="north.test"}', 1)], window="2m"),
            check("Slowest provider p95", [('{provider="west.test"}', 0.955)]),
            check(
                "Slowest provider p95",
                [('{provider="north.test"}', 0.095)],
                provider="north.test",
            ),
            check("With faults", [], chain="base"),
        ],
    )
)


tests.extend(
    [
        test(
            "two heads in one exporter permit a peer comparison",
            [
                head("west.test", "one", 10),
                head("north.test", "one", 13),
                lag,
                lag_time,
            ],
            [
                check("Block lag", scalar(3), provider="west.test"),
                check("Head lag", scalar(150), provider="west.test"),
            ],
        ),
        test(
            "heads in independent registries do not imply a measured peer lag",
            [
                head("west.test", "one", 10),
                head("north.test", "two", 13),
                lag,
                lag_time,
            ],
            [check("Block lag", []), check("Head lag", [])],
        ),
        test(
            "time series distinguish measured zero from missing data",
            [count("ok", "0+30x20")],
            [
                check(
                    "Provider failures over time", [('{outcome="Zero baseline"}', 0)]
                ),
                check("Extra wait", [("{}", 0)]),
            ],
        ),
        test(
            "failures stay visible in the time series",
            [count("ok", "0+30x20"), count("http_error", "0+30x20")],
            [check("Provider failures over time", [('{outcome="http_error"}', 1)])],
        ),
    ]
)
tests.extend(
    [
        test(
            "rank providers by failure proportion, including healthy and idle selections",
            [
                count("ok", "0+98x20"),
                count("http_error", "0+2x20"),
                count("caller_error", "0+3x20", "north.test"),
                count("timeout", "0+1x20", "north.test"),
                count("ok", "0+2x20", "healthy.test"),
                count("ok", "1x20", "idle.test"),
            ],
            [
                check(
                    "Highest error rate",
                    [('{provider="north.test"}', 0.25)],
                ),
                check(
                    "Highest error rate",
                    [('{provider="west.test"}', 0.02)],
                    provider="west.test",
                    window="2m",
                ),
                check(
                    "Highest error rate",
                    [('{provider="No provider faults"}', 0)],
                    provider="healthy.test",
                ),
                check("Highest error rate", [], provider="idle.test"),
                check("Highest error rate", [], chain="base"),
            ],
        ),
        test(
            "provider metrics use call volume and follow provider selection",
            [
                count("ok", "0+90x20"),
                count("http_error", "0+10x20"),
                count("ok", "0+100x20", "north.test"),
            ],
            [
                check("Provider error rate", scalar(0.05)),
                check("With faults", scalar(1)),
                check("With faults", scalar(0), provider="north.test"),
                check(
                    "Busiest provider",
                    [('{provider="west.test"}', 100 / 30)],
                    provider="west.test",
                ),
                check(
                    "Error rate by provider · 5m",
                    [('{provider="west.test"}', 0.1), ('{provider="north.test"}', 0)],
                ),
                check(
                    "Provider failures · 5m",
                    [
                        (
                            '{chain="ethereum",outcome="http_error",provider="west.test"}',
                            100,
                        )
                    ],
                    ref=4,
                ),
            ],
        ),
        test(
            "idle windows do not report a measured success percentage",
            [count("ok", "100x20")],
            [
                check("Errors/s", scalar(0)),
                check("Provider error rate", []),
                check("With faults", []),
                check("Busiest provider", []),
                check("Slowest provider p95", []),
            ],
        ),
        test(
            "HTTP status codes retain one series per observed code",
            [
                {
                    "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="418"}',
                    "values": "0+30x20",
                }
            ],
            [check("HTTP responses by status code", [('{status_code="418"}', 1)])],
        ),
    ]
)
pending_alert = {
    "series": 'ALERTS{alertname="RpcXraySlow",alertstate="pending",rpc_xray="incident",chain="ethereum",provider="west.test"}',
    "values": "1x20",
}
tests.append(
    test(
        "pending incident is visible before it fires",
        [ok, pending_alert],
        [check("Status", scalar(1))],
    )
)
tests.append(
    test(
        "firing takes precedence over another pending rule",
        [
            ok,
            pending_alert,
            {
                "series": 'ALERTS{alertname="RpcXrayStale",alertstate="firing",rpc_xray="incident",chain="ethereum",provider="west.test"}',
                "values": "1x20",
            },
        ],
        [check("Status", scalar(2))],
    )
)
for interval, values in [("5m", "1x2016"), ("1m", "1x5004 _ 1x5074")]:
    checks = [
        check("Coverage · 7d", scalar(1)),
        check("Fleet failures · 7d", scalar(604800)),
        check("Fleet forecast", scalar(2592000)),
    ]
    for query in checks:
        query["eval_time"] = "7d"
    tests.append(
        {
            "name": "one observation per five minutes at " + interval,
            "interval": interval,
            "input_series": [
                {"series": "rpc_xray:failed_requests:rate5m_total", "values": values}
            ],
            "promql_expr_test": checks,
        }
    )

for label, values, expected in [
    ("more", "0x2016 1x2015", scalar(1)),
    ("fewer", "1x2016 0x2015", scalar(-1)),
    ("unchanged", "0x4032", scalar(0)),
    ("incomplete", "_x2016 1x2015", []),
    ("one missing interval", "0x3000 _ 1x1030", []),
]:
    query = check("Weekly trend", expected)
    query["eval_time"] = "14d"
    tests.append(
        {
            "name": "weekly trend: " + label,
            "interval": "5m",
            "input_series": [
                {"series": "rpc_xray:failed_requests:rate5m_total", "values": values}
            ],
            "promql_expr_test": [query],
        }
    )

tests.append(
    test(
        "overview totals and weighted rates follow the time picker",
        [
            count("ok", "0+27x20"),
            count("rpc_error", "0+3x20"),
            {
                "series": 'rpc_xray_response_bytes_total{chain="ethereum",provider="west.test"}',
                "values": "0+3000x20",
            },
            {
                "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="200"}',
                "values": "0+30x20",
            },
        ],
        [
            check("Est. requests", scalar(300)),
            check("Est. requests", scalar(120), window="2m"),
            check("Est. errors", scalar(30)),
            check("Est. errors", scalar(12), window="2m"),
            check("Decoded bytes", scalar(30000)),
            check("Decoded bytes", scalar(12000), window="2m"),
            check("Success rate", scalar(0.9)),
            check("Request rate", scalar(1)),
            check("HTTP classes · est.", [('{status_class="2xx"}', 300)]),
        ],
    )
)

tests.append(
    test(
        "range distributions respect both filters and exclude zero traffic",
        [
            count("ok", "0+5x20"),
            count("rpc_error", "0+2x20"),
            count("ok", "0+12x20", "north.test"),
            *[
                {
                    "series": f'rpc_xray_http_responses_total{{chain="{chain}",provider="{provider}",status_code="{code}"}}',
                    "values": f"0+{rate}x20",
                }
                for chain, provider, code, rate in [
                    ("ethereum", "west.test", "200", 4),
                    ("ethereum", "west.test", "404", 1),
                    ("ethereum", "west.test", "429", 2),
                    ("base", "west.test", "503", 3),
                    ("base", "north.test", "200", 4),
                    ("polygon", "east.test", "200", 4),
                    ("polygon", "east.test", "503", 3),
                    ("ethereum", "north.test", "502", 1),
                    ("ethereum", "west.test", "500", 0),
                ]
            ],
        ],
        [
            check(
                "Status Code Distribution per Network",
                [
                    ('{chain="base",status_code="200"}', 40),
                    ('{chain="base",status_code="503"}', 30),
                    ('{chain="ethereum",status_code="200"}', 40),
                    ('{chain="ethereum",status_code="404"}', 10),
                    ('{chain="ethereum",status_code="429"}', 20),
                    ('{chain="ethereum",status_code="502"}', 10),
                    ('{chain="polygon",status_code="200"}', 40),
                    ('{chain="polygon",status_code="503"}', 30),
                ],
            ),
            check(
                "HTTP errors by provider",
                [
                    ('{provider="west.test",status_class="4xx"}', 30),
                    ('{provider="west.test",status_class="5xx"}', 30),
                    ('{provider="east.test",status_class="5xx"}', 30),
                    ('{provider="north.test",status_class="5xx"}', 10),
                ],
            ),
            check(
                "HTTP errors by code",
                [('{status_code="404"}', 10), ('{status_code="429"}', 20)],
                chain="ethereum",
                provider="west.test",
            ),
            check(
                "HTTP errors by code",
                [('{status_code="503"}', 12)],
                chain="base",
                window="2m",
            ),
            check(
                "Status Code Distribution per Network",
                [
                    (f'{{chain="ethereum",status_code="{code}"}}', n)
                    for code, n in [("200", 40), ("404", 10), ("429", 20)]
                ],
                chain="ethereum",
                provider="west.test",
            ),
            check(
                "Provider Load Distribution",
                [('{provider="west.test"}', 70)],
                provider="west.test",
            ),
            check(
                "HTTP errors by provider",
                [
                    ('{provider="west.test",status_class="4xx"}', 30),
                    ('{provider="north.test",status_class="5xx"}', 10),
                ],
                chain="ethereum",
            ),
        ],
    )
)
tests.append(
    test(
        "incident charts show raw values across thresholds and apply the slow alert traffic gate",
        [
            {
                "series": f'rpc_xray_head_last_advance_timestamp_seconds{{chain="base",provider="a",instance="{instance}"}}',
                "values": f"{ts}x20",
            }
            for instance, ts in [("one", 300), ("two", 390)]
        ]
        + [
            {
                "series": f'{metric}{{chain="{chain}",provider="{provider}"}}',
                "values": f"{v}x20",
            }
            for chain, provider, lag, p95 in [
                ("base", "a", 150, 1.5),
                ("base", "b", 3, 0.5),
                ("base", "quiet", 0, 2),
                ("ethereum", "a", 7, 3),
            ]
            for metric, v in [
                ("rpc_xray:head_lag_seconds", lag),
                ("rpc_xray:latency_seconds:p95_1m", p95),
            ]
        ]
        + [
            {
                "series": f'rpc_xray:outcomes:rate3m{{chain="{chain}",provider="{provider}",outcome="{outcome}"}}',
                "values": f"{rate}x20",
            }
            for chain, provider, outcome, rate in [
                ("base", "a", "ok", 0.2),
                ("base", "b", "unverified", 0.3),
                ("base", "quiet", "ok", 0.1),
                ("base", "quiet", "cancelled", 1),
                ("ethereum", "a", "ok", 1),
            ]
        ]
        + [
            {
                "series": 'rpc_xray_head_last_advance_timestamp_seconds{chain="base",provider="b",instance="two"}',
                "values": "590x20",
            }
        ],
        [
            check(
                "Head age · 180 s limit",
                [
                    ('{chain="base",provider="a"}', 210),
                    ('{chain="base",provider="b"}', 10),
                ],
                ref=1,
                chain="base",
            ),
            check(
                "Head lag · 120 s limit",
                [('rpc_xray:head_lag_seconds{chain="base",provider="a"}', 150)],
                ref=1,
                chain="base",
                provider="a",
            ),
            check("p95 latency · 1 s limit", [], ref=1, chain="base", provider="quiet"),
            check(
                "p95 latency · 1 s limit",
                [
                    ('rpc_xray:latency_seconds:p95_1m{chain="base",provider="a"}', 1.5),
                    ('rpc_xray:latency_seconds:p95_1m{chain="base",provider="b"}', 0.5),
                ],
                ref=1,
                chain="base",
            ),
            *[
                check(
                    f"{title} · {limit} s limit",
                    scalar(limit),
                    ref=0,
                    chain="base",
                    provider="a",
                )
                for title, limit in [
                    ("Head age", 180),
                    ("Head lag", 120),
                    ("p95 latency", 1),
                ]
            ],
        ],
    )
)
tests.append(
    test(
        "all panel expressions accept an empty datasource",
        [],
        [
            check(
                title,
                {
                    "Incident history": [('{incident="No samples"}', 3)],
                    "History end": scalar(600000),
                }.get(title, []),
                ref=i,
            )
            for title, panel in panels.items()
            for i, _ in enumerate(panel.get("targets", []))
        ],
    )
)
uncertain = check("Est. errors", scalar(1))
expr = uncertain["expr"]
uncertain["expr"] = f"count(({expr}) != ({expr}))"
tests.append(
    test(
        "a flat first error without an earlier scrape is unknown",
        [ok, count("http_error", first)],
        [uncertain],
    )
)

link = json.dumps(panels["Network performance · 5m"])
assert "rpc-performance?${__url_time_range}&var-network=" in link
for panel in panels.values():
    defaults = panel.get("fieldConfig", {}).get("defaults", {})
    if panel["type"] == "timeseries" and defaults.get("unit") == "percentunit":
        assert defaults["min"] == 0 and defaults["max"] == 1
tests.append(
    test(
        "the first provider error retains the same legend labels as the zero fallback",
        [
            {
                "series": 'rpc_xray:requests:rate3m{chain="base",provider="west"}',
                "values": "1x20",
            },
            {
                "series": 'rpc_xray:rpc_error_ratio:rate3m{chain="base",provider="west"}',
                "values": "_x19 0.25",
            },
        ],
        [
            check(
                "JSON-RPC errors · 5% limit",
                [('{chain="base",provider="west"}', 0.25)],
                ref=1,
            )
        ],
    )
)
info = {"series": "rpc_xray_info", "values": "1x20"}
for name, samples, expected in [
    (
        "exporter stopped",
        [dict(info, values="1x19 stale"), count("http_error", "_x17 12 12 stale")],
        12,
    ),
    ("exporter restarted", [info, count("http_error", "_x17 12 12 1")], 13),
    (
        "unrelated uncertain counter",
        [
            dict(info, values="_x11 1x8"),
            count("network", "_x11 1x8", "other.test"),
            count("http_error", "_x17 12 12 12"),
        ],
        12,
    ),
]:
    tests.append(
        test(
            name,
            samples,
            [
                check(title, scalar(expected))
                for title in ("Est. errors", "Provider failures")
            ],
        )
    )
tests.append(
    test(
        "old firing and pending samples expire without stale markers",
        [
            ok,
            {"series": "rpc_xray:incident_any", "values": "0x20"},
            *[
                {
                    "series": f'ALERTS{{alertstate="{state}",rpc_xray="incident",chain="ethereum",provider="west.test"}}',
                    "values": "1x16 _x3",
                }
                for state in ("pending", "firing")
            ],
        ],
        [check("Status", scalar(4))],
    )
)
labels = 'chain="ethereum",provider="west.test"'
size = {
    "series": f"rpc_xray_response_bytes_total{{{labels}}}",
    "values": "_x17 40 40 stale",
}
buckets = [
    {
        "series": f'rpc_xray_request_duration_seconds_bucket{{{labels},le="{le}"}}',
        "values": f"_x17 {n} {n} stale",
    }
    for le, n in [("0.05", 0), ("0.25", 1), ("+Inf", 1)]
]
tests.append(
    test(
        "first measurement survives shutdown",
        [dict(info, values="1x19 stale"), size, *buckets],
        [
            check("Decoded bytes", scalar(40)),
            check("Range p95 latency", scalar(0.24)),
            check("Slowest provider p95", [('{provider="west.test"}', 0.24)]),
            check("Network performance · 5m", [('{chain="ethereum"}', 0.24)], ref=3),
        ],
    )
)
unknown_bytes = check("Decoded bytes", scalar(1))
expr = unknown_bytes["expr"]
unknown_bytes["expr"] = f"count(({expr}) != ({expr}))"
tests.append(
    test(
        "cold measurement has no baseline",
        [dict(info, values="_x17 1 1 stale"), size, *buckets],
        [
            unknown_bytes,
            check("Range p95 latency", []),
        ],
    )
)
for title, prefix in [
    ("Status Code Distribution per Network", "ethereum · "),
    ("HTTP errors by code", "HTTP "),
]:
    for code, color in [("429", "orange"), ("502", "red"), ("599", "red")]:
        matches = [
            rule["properties"][0]["value"]["fixedColor"]
            for rule in panels[title]["fieldConfig"]["overrides"]
            if re.search(rule["matcher"]["options"].strip("/"), prefix + code)
        ]
        assert matches == [color]
tests.append(
    test(
        "cold counters cannot hide measured errors in the same group",
        [
            info,
            count("http_error", "_x17 44 44 stale"),
            {"series": 'rpc_xray_info{instance="cold"}', "values": "_x17 1 1 stale"},
            {
                "series": 'rpc_xray_requests_total{instance="cold",chain="ethereum",provider="west.test",outcome="http_error"}',
                "values": "_x17 1 1 stale",
            },
            {
                "series": 'rpc_xray_http_responses_total{chain="ethereum",provider="west.test",status_code="503"}',
                "values": "_x17 44 44 stale",
            },
            {
                "series": 'rpc_xray_http_responses_total{instance="cold",chain="ethereum",provider="west.test",status_code="502"}',
                "values": "_x17 1 1 stale",
            },
        ],
        [
            check("Observed errors by outcome", [('{outcome="http_error"}', 44)]),
            check("HTTP classes · est.", [('{status_class="5xx"}', 44)]),
            check(
                "HTTP errors by provider",
                [('{provider="west.test",status_class="5xx"}', 44)],
            ),
        ],
    )
)
for title in ("Range p95 latency", "Slowest provider p95"):
    config = panels[title]["fieldConfig"]["defaults"]
    assert [step["color"] for step in config["thresholds"]["steps"]] == [
        "text",
        "green",
        "orange",
        "red",
    ]
    assert any(
        m["options"].get("match") == "null"
        and m["options"]["result"]["color"] == "text"
        for m in config["mappings"]
    )
assert load_pie["fieldConfig"]["defaults"]["color"]["mode"] == "palette-classic"
assert not load_pie.get("transformations")
assert panels["Request rate"]["fieldConfig"]["defaults"]["decimals"] >= 3
for name in (
    "Successful calls",
    "Classified calls",
    "Success rate",
    "Classification coverage",
):
    assert panels[name]["gridPos"]["w"] >= 6
success = panels["Success rate"]["fieldConfig"]
assert success["defaults"]["color"] == {"mode": "fixed", "fixedColor": "text"}
assert success["overrides"][0]["matcher"]["options"] == "Complete"
assert panels["Success rate"]["targets"][0]["legendFormat"] == "{{coverage}}"
for name in ("Success rate", "Provider error rate", "With faults"):
    assert panels[name]["fieldConfig"]["defaults"]["noValue"] == "Unmeasured"
pair = '{chain="ethereum",provider="west.test"}'
tests.extend(
    [
        test(
            "one success and three unread replies stay neutral",
            [
                verified_info,
                count("ok", "0x19 1"),
                count("unverified", "0x19 3"),
            ],
            [
                check("Success rate", scalar(1)),
                check("Classification coverage", scalar(0.25)),
                check("Successful calls", scalar(1)),
                check("Classified calls", scalar(1)),
            ],
        ),
        test(
            "only verified complete coverage enables success colors",
            [
                verified_info,
                count("ok", "0x19 1"),
            ],
            [check("Success rate", [('{coverage="Complete"}', 1)])],
        ),
        test(
            "a cold first scrape cannot imply zero calls",
            [
                dict(verified_info, values="_x19 1"),
                count("ok", "_x19 100"),
            ],
            [
                check(title, [])
                for title in (
                    "Est. requests",
                    "Successful calls",
                    "Est. errors",
                    "Request rate",
                    "Request rate over time",
                    "Success rate",
                    "Provider error rate",
                )
            ],
        ),
        test(
            "failure tables expose the denominator",
            [
                verified_info,
                count("ok", "0x19 2"),
                count("http_error", "0x19 1"),
                count("unverified", "0x19 1"),
            ],
            [
                check("Provider failures · 5m", [(pair, 4)]),
                check("Provider failures · 5m", [(pair, 1)], ref=1),
                check("Provider failures · 5m", [(pair, 3)], ref=2),
                check("Provider failures · 5m", [(pair, 1 / 3)], ref=3),
                check(
                    "Methods with most failures · 5m",
                    [('{method="eth_call"}', 3)],
                    ref=2,
                ),
            ],
        ),
    ]
)
for name in (
    "Provider error rate",
    "Classified requests",
    "Unverified",
    "Last chart sample",
):
    assert panels[name]["gridPos"]["w"] >= 6
near_full = panels["Classification coverage"]["fieldConfig"]["defaults"]["mappings"][
    -1
]["options"]
assert near_full["from"] <= 25000 / 25001 <= near_full["to"] < 1
assert near_full["result"]["text"] == "<100%"
almost_success = success["defaults"]["mappings"][-1]["options"]
assert almost_success["from"] <= 20999 / 21000 <= almost_success["to"] < 1
assert almost_success["result"] == {"text": "<100%"}
assert any(
    prop["id"] == "mappings" and prop["value"][-1]["options"] == near_full
    for override in panels["Network performance · 5m"]["fieldConfig"]["overrides"]
    if override["matcher"]["options"] == "Sized"
    for prop in override["properties"]
)
tests.append(
    test(
        "partial coverage cannot turn a low provider error rate green",
        [verified_info, count("ok", "0x19 25000"), count("unverified", "0x19 1")],
        [
            check("Provider error rate", scalar(0)),
            check("Provider error rate", [], ref=1),
            check("Classified requests", scalar(25000)),
        ],
    )
)
body_labels = 'chain="ethereum",provider="west.test"'
http = {
    "series": "rpc_xray_http_responses_total{" + body_labels + ',status_code="200"}',
    "values": "0x19 4",
}
sized = {
    "series": "rpc_xray_sized_responses_total{" + body_labels + "}",
    "values": "0x19 1",
}
tests.extend(
    [
        test(
            "one measured body among four HTTP responses",
            [verified_info, count("ok", "0x19 5"), http, sized],
            [check("Bodies sized", scalar(0.25))],
        ),
        test(
            "no measured bodies",
            [verified_info, count("unverified", "0x19 4"), http],
            [check("Bodies sized", scalar(0))],
        ),
        test(
            "no HTTP responses",
            [verified_info, count("network", "0x19 4")],
            [check("Bodies sized", [])],
        ),
    ]
)
late_alert = {
    "series": 'ALERTS{alertname="RpcXrayLagging",alertstate="firing",rpc_xray="incident",chain="ethereum",provider="west.test"}',
    "values": "_x20 1",
}
at_end = check("Incident history", [('{alertname="RpcXrayLagging",incident="Lagging"}', 1)])
last_tick = check("Incident history", [('{alertname="RpcXrayLagging",incident="Firing at range end · Lagging"}', 1)])
last_tick["eval_time"] = "9m55s"
earlier_tick = check("Incident history", [('{incident="No samples"}', 3)])
earlier_tick["eval_time"] = "9m30s"
tests.append(
    test(
        "a new alert appears at the right edge without changing earlier history",
        [late_alert],
        [earlier_tick, last_tick, at_end],
    )
)
head_formats = {
    override["matcher"]["options"]: {
        prop["id"]: prop["value"] for prop in override["properties"]
    }
    for override in panels["Latest head and probes"]["fieldConfig"]["overrides"]
}
assert head_formats["Head data"]["mappings"][0]["options"]["1"]["color"] == "text"
assert head_formats["Head age"]["thresholds"]["steps"][-1] == {"value": 180.000001, "color": "red"}
assert head_formats["Probes/s"]["noValue"] == "No samples"
assert panels["Provider failures over time"]["options"]["legend"]["calcs"] == ["lastNotNull"]
for description, samples, expected in [
    ("regular", "0+30x20", scalar(0)),
    ("startup", "_x18 540 570 600", scalar(0)),
    ("insufficient history", "_x20 600", []),
    ("next check still evaluating", "0+30x19 _", scalar(0)),
    ("open gap after a completed gap", "0+30x15 _ 510 540 _ _", scalar(1)),
    ("one skipped evaluation", "0+30x17 _ 570 600", scalar(1)),
    ("multiple gaps", "0+30x12 _ _ 450 480 _ 540 570 600", scalar(3)),
]:
    tests.append(test(
        f"incident checks in range: {description}",
        [{"series": "rpc_xray:incident_evaluation_timestamp_seconds", "values": samples}],
        [check("Missed checks", expected)],
    ))
tests.append(test("history end is independent of the last available sample", [], [
    check("History end", scalar(600000)),
]))
assert panels["History end"]["fieldConfig"]["defaults"]["unit"] == "time:HH:mm:ss Z"

heartbeat = "rpc_xray:incident_evaluation_timestamp_seconds"
for age in [30, 31, 44, 45, 59, 60, 301]:
    fresh = age < 45
    last = 600 - age
    for state in ["firing", "pending", "quiet"]:
        samples = [
            count("ok", "12x600"),
            {"series": heartbeat, "values": f"_x{last} {last}"},
            {"series": "rpc_xray:incident_any", "values": f"_x{last} {int(state == 'firing')}"},
            {"series": f"rpc_xray_head_block{{{labels}}}", "values": "100x600"},
        ]
        if state != "quiet":
            samples.append({
                "series": pending_alert["series"].replace("pending", state),
                "values": f"_x{last} 1",
            })
        status = {"quiet": 0, "pending": 1, "firing": 2}[state] if fresh else 5
        history = [('{incident="Rule gap"}', 5)]
        if fresh:
            history = (
                [('{alertname="RpcXraySlow",incident="Slow"}', 1)]
                if state == "firing" else [('{incident="Quiet"}', 0)]
            )
        tests.append(test(
            f"{state} with the last evaluation {age} seconds ago",
            samples,
            [
                check("Status", scalar(status)),
                check("Firing", scalar(int(state == "firing")) if fresh else []),
                check("Pending", scalar(int(state == "pending")) if fresh else []),
                check("Incident history", history),
            ],
            interval="1s",
        ))

for state in ["firing", "pending"]:
    tests.append(test(
        f"completed check expires a previous {state} sample even without stale markers",
        [
            ok,
            {"series": heartbeat, "values": "0+30x20"},
            {"series": f"rpc_xray_head_block{{{labels}}}", "values": "100x20"},
            {
                "series": pending_alert["series"].replace("pending", state),
                "values": "1x19 _",
            },
        ],
        [
            check("Status", scalar(0)),
            check("Firing", scalar(0)),
            check("Pending", scalar(0)),
            check("Incident history", [('{incident="Quiet"}', 0)]),
        ],
    ))

for age in [44, 45]:
    marker = check("Incident history", [
        ('{alertname="RpcXrayLagging",incident="Firing at range end · Lagging"}', 1)
    ] if age < 45 else [('{incident="No samples"}', 3)], step_ms=60000)
    marker["eval_time"] = "9m10s"
    tests.append(test(
        f"right-edge alert is {age} seconds old",
        [dict(late_alert, values=f"_x{600 - age} 1")],
        [marker, check("Firing", scalar(1) if age < 45 else [])],
        interval="1s",
    ))

for age, status, label, value in [(59, 5, "Rule gap", 5), (60, 3, "Awaiting rules", 2)]:
    checks = [
        check("Status", scalar(status)),
        check("Incident history", [(f'{{incident="{label}"}}', value)]),
    ]
    for query in checks:
        query["eval_time"] = "1h"
    tests.append(test(
        f"last rule check {age} minutes ago",
        [count("ok", "12x60"), {"series": heartbeat, "values": "0" if age == 60 else "_ 60"}],
        checks,
        interval="1m",
    ))
for dashboard in [performance, errors]:
    assert dashboard["__inputs"][0]["name"] == "DS_PROMETHEUS"
    for item in dashboard["templating"]["list"] + dashboard["panels"]:
        for node in [item, *item.get("targets", [])]:
            if "datasource" in node:
                assert node["datasource"]["uid"] == "${DS_PROMETHEUS}"
            if "expr" in node:
                for selector in re.finditer(r'\b(?:rpc_xray_\w+|ALERTS)\{([^}]*)\}', node["expr"]):
                    assert 'job=~"$job"' in selector[1], selector[0]

tests.append(test(
    "the selected job scopes traffic, incidents and fleet history",
    [
        {"series": 'rpc_xray_requests_total{job="prod",chain="base",provider="west",outcome="ok"}', "values": "0+3x20"},
        {"series": 'rpc_xray_requests_total{job="test",chain="base",provider="west",outcome="http_error"}', "values": "0+30x20"},
        {"series": 'ALERTS{job="test",alertname="RpcXrayHttpErrors",alertstate="firing",rpc_xray="incident",chain="base",provider="west"}', "values": "1x20"},
        {"series": 'rpc_xray:failed_requests:rate5m_total{job="prod"}', "values": "0x20"},
        {"series": 'rpc_xray:failed_requests:rate5m_total{job="test"}', "values": "1x20"},
        {"series": 'rpc_xray:incident_any_by_job:max5m{job="prod"}', "values": "0x20"},
        {"series": 'rpc_xray:incident_any_by_job:max5m{job="test"}', "values": "1x20"},
        {"series": 'rpc_xray:incident_any_by_job:max5m{job="dev"}', "values": "1x20"},
        {"series": heartbeat, "values": "0+30x20"},
    ],
    [
        check("Est. requests", scalar(30), job="prod"),
        check("Est. requests", scalar(300), job="test"),
        check("Firing", scalar(0), job="prod"),
        check("Firing", scalar(1), job="test"),
        check("Fleet failures · 7d", scalar(0), job="prod"),
        check("Fleet failures · 7d", scalar(900), job="test"),
        check("Firing · 7d", scalar(0), job="prod"),
        check("Firing · 7d", scalar(15), job="test"),
        check("Firing · 7d", scalar(15)),
    ],
))
print(json.dumps({"tests": tests}))
