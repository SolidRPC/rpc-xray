from itertools import groupby
import json
from pathlib import Path

dashboard = json.loads(Path(__file__).with_name("rpc-xray.json").read_text())
panels = {panel["title"]: panel for panel in dashboard["panels"]}


sections = [
    list(group)
    for is_row, group in groupby(dashboard["panels"], key=lambda p: p["type"] == "row")
    if not is_row
]
assert len(sections) == 4
for section in sections:
    first_y = section[0]["gridPos"]["y"]
    strip = [p for p in section if p["gridPos"]["y"] == first_y]
    assert all(p["type"] in {"stat", "gauge"} for p in strip)
    assert all(
        "valueSize" not in p["options"].get("text", {})
        for p in strip if p["type"] == "stat"
    )
    assert len({p["gridPos"]["h"] for p in strip}) == 1
    covered = [
        x
        for p in strip
        for x in range(p["gridPos"]["x"], p["gridPos"]["x"] + p["gridPos"]["w"])
    ]
    assert sorted(covered) == list(range(24))
    below = section[len(strip) :]
    assert below and all(
        p["gridPos"]["y"] >= first_y + strip[0]["gridPos"]["h"]
        and p["type"] not in {"stat", "gauge"}
        for p in below
    )


def check(title, values, *, ref=0, chain=".*", provider=".*"):
    expr = panels[title]["targets"][ref]["expr"]
    for name, value in {
        "$__range": "5m",
        "$__rate_interval": "1m",
        "$app_job": "rpc-xray.*",
        "$chain": chain,
        "$provider": provider,
        "$target_success": "0.9999",
        "$target_p95": "0.3",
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


def test(name, inputs, checks):
    return {
        "name": name,
        "interval": "30s",
        "input_series": inputs,
        "promql_expr_test": checks,
    }


ok = count("ok", "12x20")
first = "_x18 1 1"
outcomes = ["http_error", "timeout", "rpc_error"]
tests = [
    test(
        "first failures count even if each counter was first scraped at one",
        [ok]
        + [count(outcome, first) for outcome in outcomes]
        + [count("ok", "100x20", "north.test")],
        [
            check("Requests observed", scalar(15), provider="west.test"),
            check("Provider failures", scalar(3), provider="west.test"),
            check("Provider success", [], provider="west.test"),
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
        [check("Provider success", scalar(1)), check("Caller errors", scalar(20))],
    ),
    test(
        "a healthy observed provider has zero failures and no measured peer lag",
        [ok, {"series": "rpc_xray:incident_any", "values": "0x20"}],
        [
            check("Provider failures", scalar(0)),
            check("Firing incidents", scalar(0)),
            check("Incident status", scalar(0)),
            check("Head lag (blocks)", []),
            check("Head age", []),
            check("Estimated loss", []),
            check("Incident history", [('{incident="Quiet"}', 0)]),
        ],
    ),
    test(
        "data without the incident rule group cannot establish alert health",
        [ok],
        [
            check("Firing incidents", []),
            check("Pending incidents", []),
            check("Incident status", scalar(3)),
            check("Incident history", [('{incident="Awaiting rules"}', 2)]),
        ],
    ),
    test(
        "an empty selection stays unmeasured",
        [],
        [
            check(t, [])
            for t in [
                "Requests observed",
                "Provider success",
                "Provider failures",
                "Firing incidents",
                "Head age",
                "Projected failures · all providers",
                "Chain block rate",
            ]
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
                [('rpc_xray:chain_blocks_per_second{chain="ethereum"}', 0.08)],
                chain="ethereum",
                provider="west.test",
            ),
            check("Chain block rate", [], chain="polygon"),
        ],
    ),
    test(
        "restart reflects active process totals",
        [count("ok", "100x18 0 2"), count("http_error", "10x18 0 1")],
        [
            check("Requests observed", scalar(3)),
            check("Provider failures", scalar(1)),
            check("Provider success", scalar(1 - 1 / 3)),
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
            check("Firing incidents", scalar(2)),
            check("Incident status", scalar(2)),
            check(
                "Incident history",
                [
                    ('{alertname="ArchiveReadErrors",incident="ArchiveReadErrors"}', 1),
                    ('{alertname="RpcXraySlow",incident="Slow"}', 1),
                ],
            ),
            check("Firing incidents", [], provider="north.test"),
        ],
    ),
]


def head(provider, instance, value):
    return {
        "series": f'rpc_xray_head_block{{chain="ethereum",provider="{provider}",instance="{instance}"}}',
        "values": f"{value}x20",
    }


lag = {
    "series": 'rpc_xray_head_lag_blocks{chain="ethereum",provider="west.test",instance="one"}',
    "values": "3x20",
}
tests.extend(
    [
        test(
            "two heads in one exporter permit a peer comparison",
            [head("west.test", "one", 10), head("north.test", "one", 13), lag],
            [check("Head lag (blocks)", scalar(3), provider="west.test")],
        ),
        test(
            "heads in independent registries do not imply a measured peer lag",
            [head("west.test", "one", 10), head("north.test", "two", 13), lag],
            [check("Head lag (blocks)", [])],
        ),
        test(
            "time series distinguish measured zero from missing data",
            [count("ok", "0+30x20")],
            [
                check("Provider failures over time", [('{outcome="No failures"}', 0)]),
                check("Excess wait", [("{}", 0)]),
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
            "percentages are traffic weighted, with share retained under provider filtering",
            [
                count("ok", "0+90x20"),
                count("http_error", "0+10x20"),
                count("ok", "0+100x20", "north.test"),
            ],
            [
                check("Error rate · 5m", scalar(0.05)),
                check("Over error budget", scalar(1)),
                check("Provider success", scalar(0.95)),
                check(
                    "Provider traffic now",
                    [('{provider="west.test"}', 0.5)],
                    ref=1,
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
                    ref=3,
                ),
            ],
        ),
        test(
            "idle windows do not report a measured success percentage",
            [count("ok", "100x20")],
            [
                check("Error rate · 5m", []),
                check("Provider success", []),
                check("Over error budget", []),
            ],
        ),
        test(
            "scrape health includes unreachable configured targets and excludes other jobs",
            [
                {"series": 'up{job="rpc-xray",instance="a"}', "values": "1x20"},
                {"series": 'up{job="rpc-xray",instance="b"}', "values": "0x20"},
                {"series": 'up{job="prometheus",instance="c"}', "values": "1x20"},
            ],
            [check("App metrics", [('{reachable="1",total="2"}', 0.5)])],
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
        [check("Incident status", scalar(1))],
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
        [check("Incident status", scalar(2))],
    )
)
for label, values, expected in [
    ("more", "0x2016 1x2015", scalar(1)),
    ("fewer", "1x2016 0x2015", scalar(-1)),
    ("unchanged", "0x4032", scalar(0)),
    ("incomplete", "_x2016 1x2015", []),
]:
    query = check("Weekly failure trend", expected)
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
        "all panel expressions accept an empty datasource",
        [],
        [
            check(
                title,
                [('{incident="No samples"}', 3)] if title == "Incident history" else [],
                ref=i,
            )
            for title, panel in panels.items()
            for i, _ in enumerate(panel.get("targets", []))
        ],
    )
)
print(json.dumps({"tests": tests}))
