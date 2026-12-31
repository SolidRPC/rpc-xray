#!/usr/bin/env python3
import json
import pathlib

DS = {"type": "prometheus", "uid": "${DS_PROMETHEUS}"}
FAILED = 'outcome=~"http_error|rate_limited|rpc_error|timeout|network"'
SEL = 'job=~"$job", chain=~"$network", provider=~"$provider"'
RED = "red"
GREEN = "green"
AMBER = "orange"
NEUTRAL = "text"

panels = []
section_offset = 0


def target(expr, legend, ref, instant=False):
    return {
        "datasource": DS,
        "expr": expr,
        "legendFormat": legend,
        "refId": ref,
        "instant": instant,
        "range": not instant,
    }


def add(panel_id, panel, x, y, w, h):
    panel["id"] = panel_id
    panel["gridPos"] = {"x": x, "y": y + section_offset, "w": w, "h": h}
    panel.setdefault("datasource", DS)
    panels.append(panel)


def row(panel_id, title, y):
    global section_offset
    section_offset = (
        max((p["gridPos"]["y"] + p["gridPos"]["h"] for p in panels), default=0) - y
    )
    add(
        panel_id,
        {"type": "row", "title": title, "collapsed": False, "panels": []},
        0,
        y,
        24,
        1,
    )


def override(name, color, extra=None):
    properties = [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]
    properties.extend(extra or [])
    return {"matcher": {"id": "byName", "options": name}, "properties": properties}


def stat(
    title,
    description,
    targets,
    unit,
    overrides=None,
    decimals=None,
    mappings=None,
    no_value=None,
    base_color=RED,
):
    defaults = {
        "unit": unit,
        "color": {"mode": "fixed", "fixedColor": base_color},
        "mappings": [],
    }
    if base_color is None:
        thresholds = {
            "mode": "absolute",
            "steps": [{"value": None, "color": NEUTRAL}, {"value": 0, "color": GREEN}],
        }
        defaults.update(color={"mode": "thresholds"}, thresholds=thresholds)
    if decimals is not None:
        defaults["decimals"] = decimals
    if no_value is not None:
        defaults["noValue"] = no_value
        defaults["mappings"].append(
            {
                "type": "special",
                "options": {
                    "match": "null",
                    "result": {"text": no_value, "color": NEUTRAL},
                },
            }
        )
        defaults["mappings"].append(
            {
                "type": "special",
                "options": {
                    "match": "nan",
                    "result": {"text": "Unmeasured", "color": NEUTRAL},
                },
            }
        )
    return {
        "type": "stat",
        "title": title,
        "description": description,
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": "value",
            "graphMode": "none",
            "textMode": "value",
            "justifyMode": "auto",
            "orientation": "vertical",
            "wideLayout": True,
        },
    }


def status_tile(panel, states):
    panel["fieldConfig"]["defaults"]["mappings"] = [
        {
            "type": "value",
            "options": {
                str(value): {"text": label, "color": color}
                for value, (label, color) in states.items()
            },
        }
    ]
    panel["options"]["colorMode"] = "background"


def series(
    title,
    description,
    targets,
    unit,
    overrides=None,
    transformations=None,
    fill=10,
    stack=False,
    minimum=None,
    maximum=None,
):
    custom = {
        "drawStyle": "line",
        "lineWidth": 2,
        "fillOpacity": fill,
        "showPoints": "never",
        "spanNulls": False,
        "stacking": {"mode": "normal" if stack else "none"},
    }
    defaults = {
        "unit": unit,
        "custom": custom,
        "color": {"mode": "palette-classic-by-name"},
    }
    if minimum is not None:
        defaults["min"] = minimum
    if unit == "percentunit":
        defaults.update(min=0, max=1)
    if maximum is not None:
        defaults["max"] = maximum
    return {
        "type": "timeseries",
        "title": title,
        "description": description,
        "targets": targets,
        "transformations": transformations or [],
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {
            "legend": {
                "displayMode": "list",
                "placement": "bottom",
                "showLegend": True,
            },
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }


def threshold_override(name, steps):
    return {
        "matcher": {"id": "byName", "options": name},
        "properties": [
            {"id": "color", "value": {"mode": "thresholds"}},
            {
                "id": "thresholds",
                "value": {
                    "mode": "absolute",
                    "steps": [{"color": c, "value": v} for c, v in steps],
                },
            },
        ],
    }


TARGET_LINE = [
    {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [8, 6]}},
    {"id": "custom.fillOpacity", "value": 0},
]


INFO = 'rpc_xray_info{job=~"$job"}'
TRAFFIC = f"rpc_xray_requests_total{{{SEL}}}"
PROMETHEUS_LOOKBACK = "5m"
BASELINE_WINDOW = "1m"


def recent_baseline(metric, window):
    return (
        f"({metric} offset {window} and "
        f"present_over_time({metric}[{BASELINE_WINDOW}] offset {window}))"
    )


def selected_delta(metric, samples, first, last):
    previous = f"last_over_time({metric}[{PROMETHEUS_LOOKBACK}] offset $__range)"
    recent = recent_baseline(metric, "$__range")
    stale = f"({previous} unless {recent})"
    change_across_gap = f"(({first} - {previous}) >= 0 or {first})"
    excluded = f"(({change_across_gap} and {stale}) or 0 * {last})"
    measured = f"(count_over_time({samples}) >= 2 or {recent})"
    return (
        f"((increase({samples} anchored) - {excluded}) "
        f"and {measured})"
    )


def observed(metric, window="$__range"):
    samples = f"{metric}[{window}]"
    first = f"first_over_time({samples})"
    last = f"last_over_time({samples})"
    prior_samples = f"present_over_time({metric}[{PROMETHEUS_LOOKBACK}] offset {window})"
    earlier_scrape = (
        f"count_over_time({samples}) < on(job,instance) group_left "
        f"max by(job,instance)(count_over_time({INFO}[{window}]))"
        f" or ({last} and on(job,instance) ({recent_baseline(INFO, window)} == 1))"
    )
    new = (
        f"(({first} + increase({samples} anchored)) "
        f"and ({earlier_scrape}) unless {prior_samples})"
    )
    delta = (
        selected_delta(metric, samples, first, last)
        if window == "$__range"
        else f"increase({samples})"
    )
    unknown = ""
    if metric.startswith("rpc_xray_requests_total"):
        faults = metric[:-1] + ',outcome!="ok"}'
        unknown = (
            f" or (((changes({samples}) == 0) and (last_over_time({faults}[{window}]) > 0) "
            f"unless {prior_samples}) * NaN)"
        )
    elif metric.startswith(
        (
            "rpc_xray_response_bytes_total",
            "rpc_xray_http_responses_total",
            "rpc_xray_sized_responses_total",
        )
    ):
        unknown = (
            f" or (((changes({samples}) == 0) and ({last} > 0) "
            f"unless {prior_samples}) * NaN)"
        )
    return f"({new}{unknown} or {delta})"


def summed(metric, group="", window="$__range"):
    values = observed(metric, window)
    aggregate = f"sum{group}({values})"
    if metric.startswith(
        (
            "rpc_xray_requests_total",
            "rpc_xray_response_bytes_total",
            "rpc_xray_http_responses_total",
            "rpc_xray_sized_responses_total",
        )
    ):
        return f"(sum{group}({values} > 0) or {aggregate})"
    return aggregate


total = summed(TRAFFIC)


def range_outcomes(matcher):
    metric = f"rpc_xray_requests_total{{{SEL},{matcher}}}"
    return f"({summed(metric)} or (0 * {total}))"


failed = range_outcomes(FAILED)
caller = range_outcomes('outcome="caller_error"')
errors = range_outcomes('outcome!~"ok|unverified|cancelled"')
classified_metric = f'rpc_xray_requests_total{{{SEL},outcome!~"unverified|cancelled"}}'
classified = range_outcomes('outcome!~"unverified|cancelled"')
unverified = range_outcomes('outcome="unverified"')
error_fraction = f"{errors} / ({classified} > 0)"
selected_sources = f"present_over_time({TRAFFIC}[$__range])"
capable = 'present_over_time(rpc_xray_info{job=~"$job",classification="verified"}[$__range])'
legacy = 'present_over_time(rpc_xray_info{job=~"$job",classification!="verified"}[$__range])'
missing_coverage = f"({selected_sources} unless on(job,instance) ({capable} unless on(job,instance) {legacy}))"
coverage_help = "Calls with a known outcome divided by observed calls. A caller cancellation is known but excluded from success and error rates. Even 100% cannot confirm that Prometheus captured the whole range. Activity before the first baseline or after the last scrape may be missing. An unread, oversized or unsupported response can leave the outcome unverified. HTTP errors and transport failures still count as classified. Coverage is unavailable when a selected target lacks the new SDK metadata or the range includes a release through 0.2.1."
response_bytes = f"rpc_xray_response_bytes_total{{{SEL}}}"
http_responses = f"rpc_xray_http_responses_total{{{SEL}}}"
rate_window = "$__rate_interval"


def p95(labels="", window="$__range"):
    group = f" by ({labels},le)" if labels else " by (le)"
    buckets = summed(
        f"rpc_xray_request_duration_seconds_bucket{{{SEL}}}", group, window
    )
    return f"(histogram_quantile(0.95, {buckets}) >= 0)"


latency_range = p95()
incident_freshness = 45
evaluation_timestamp = "rpc_xray:incident_evaluation_timestamp_seconds"


def current_alerts(state, at=None):
    suffix = f" @ {at}" if at else ""
    alerts = f'ALERTS{{alertstate="{state}", rpc_xray="incident", {SEL}}}{suffix}'
    observed = f"timestamp({alerts})"
    completed = f"scalar(min(timestamp({evaluation_timestamp}{suffix})))"
    return (
        f"({alerts} and ({at or 'time()'} - {observed} < {incident_freshness}) "
        f"unless ({observed} < {completed}))"
    )


live_alerts = current_alerts("firing")
pending = current_alerts("pending")
signal = f"count({TRAFFIC})"
last_check = f"(last_over_time({evaluation_timestamp}[1h]) or timestamp(rpc_xray:incident_any))"
rule_age = f"(time() - {last_check})"
monitored = f"({signal} and on () ({rule_age} < {incident_freshness}))"
rule_gap = f"({signal} and on () ({rule_age} >= {incident_freshness}))"


def kpi(
    panel_id,
    title,
    expr,
    unit,
    x,
    y,
    w,
    color,
    help_text,
    digits=None,
    empty="Unmeasured",
    *,
    height=3,
):
    add(
        panel_id,
        stat(
            title,
            help_text,
            [target(expr, title, "A", True)],
            unit,
            decimals=digits,
            base_color=color,
            no_value=empty,
        ),
        x,
        y,
        w,
        height,
    )


def plot(panel_id, title, expr, legend, unit, x, y, w, h, help_text, color=None):
    panel = series(
        title,
        help_text,
        [target(expr, legend, "A")],
        unit,
        [override(legend, color)] if color else [],
        minimum=0,
        fill=13,
    )
    add(panel_id, panel, x, y, w, h)


def grouped(metric, labels, fn="rate", window="5m"):
    group = f" by ({labels})" if labels else ""
    if fn == "increase":
        return summed(metric, group, window)
    if fn == "rate" and metric.startswith(
        (
            "rpc_xray_requests_total",
            "rpc_xray_http_responses_total",
            "rpc_xray_response_bytes_total",
        )
    ):
        seconds = {"5m": "300", rate_window: "($__rate_interval_ms / 1000)"}[window]
        return f"({summed(metric, group, window)} / {seconds})"
    return f"sum{group}({fn}({metric}[{window}]))"


def failures(labels="", fn="rate", window="5m"):
    numerator = grouped(
        f"rpc_xray_requests_total{{{SEL}, {FAILED}}}", labels, fn, window
    )
    denominator = grouped(TRAFFIC, labels, fn, window)
    return f"({numerator} or (0 * {denominator}))"


def classified_count(labels):
    return f"({grouped(classified_metric, labels, 'increase')} or (0 * {grouped(TRAFFIC, labels, 'increase')}))"


def error_ratio(labels=""):
    return f"{failures(labels, 'increase')} / ({grouped(classified_metric, labels, 'increase')} > 0)"


def target_bands(panel, bands, *, measured=None):
    if measured is None:
        measured = f"({grouped(TRAFFIC, '')} > 0)"
    config = "vector(1)"
    mappings = []
    for index, (name, formula, color) in enumerate(bands):
        field = f"band_{index}_{name}"
        config += (
            f' * on () group_left({field}) count_values("{field}", vector({formula}))'
        )
        mappings.append(
            {
                "fieldName": field,
                "handlerKey": "threshold1",
                "handlerArguments": {"threshold": {"color": color}},
            }
        )
    panel["fieldConfig"]["defaults"]["thresholds"] = {
        "mode": "absolute",
        "steps": [{"color": NEUTRAL, "value": None}],
    }
    panel["targets"].append(
        {
            **target(f"({config}) and on () {measured}", "", "B", True),
            "format": "table",
        }
    )
    panel["transformations"] = [
        {"id": "configFromData", "options": {"configRefId": "B", "mappings": mappings}}
    ]
    panel["fieldConfig"]["defaults"]["color"] = {"mode": "thresholds"}


def table(
    panel_id,
    title,
    description,
    keys,
    columns,
    x,
    y,
    w,
    h,
    sort,
    *,
    extra_fields=None,
    drill_chain=False,
):
    queries, formats = [], []
    names = dict(keys)
    order = ["Time", *keys]
    hidden = {"Time": True, "__name__": True}
    for index, (name, expr, unit, digits) in enumerate(columns):
        ref = chr(65 + index)
        queries.append({**target(expr, "", ref, True), "format": "table"})
        field = f"Value #{ref}" if len(columns) > 1 else "Value"
        order.append(field)
        if not name:
            hidden[field] = True
            continue
        names[field] = name
        formats.append(
            {
                "matcher": {"id": "byName", "options": name},
                "properties": [
                    {"id": "unit", "value": unit},
                    {"id": "decimals", "value": digits},
                ],
            }
        )
    if extra_fields:
        names.update(extra_fields)
        order.extend(extra_fields)
    if "chain" in keys and len(columns) > 1:
        formats.append(
            {
                "matcher": {"id": "byName", "options": "Network"},
                "properties": [{"id": "custom.width", "value": 176}],
            }
        )
    if drill_chain:
        formats.append(
            {
                "matcher": {"id": "byName", "options": "Network"},
                "properties": [
                    {
                        "id": "links",
                        "value": [
                            {
                                "title": "Filter to this network",
                                "url": "d/${__dashboard.uid}/rpc-performance?${__url_time_range}&var-network=${__value.raw:percentencode}&${provider:queryparam}&${job:queryparam}",
                            }
                        ],
                    }
                ],
            }
        )
    transforms = [{"id": "merge", "options": {}}] if len(columns) > 1 else []
    transforms.append(
        {
            "id": "organize",
            "options": {
                "excludeByName": hidden,
                "indexByName": {n: i for i, n in enumerate(order)},
                "renameByName": names,
            },
        }
    )
    add(
        panel_id,
        {
            "type": "table",
            "title": title,
            "description": description,
            "targets": queries,
            "transformations": transforms,
            "fieldConfig": {
                "defaults": {
                    "custom": {"minWidth": 136},
                    "noValue": "Unmeasured",
                    "mappings": [
                        {
                            "type": "special",
                            "options": {
                                "match": kind,
                                "result": {"text": "Unmeasured", "color": NEUTRAL},
                            },
                        }
                        for kind in ("nan", "null")
                    ],
                },
                "overrides": formats,
            },
            "options": {
                "showHeader": True,
                "cellHeight": "sm",
                "sortBy": [{"displayName": sort, "desc": True}],
            },
        },
        x,
        y,
        w,
        h,
    )


def ratio_colors(panel, steps):
    if steps[0][1] != NEUTRAL:
        steps = [(None, NEUTRAL), (0, steps[0][1]), *steps[1:]]
    panel["fieldConfig"]["defaults"].update(
        {
            "color": {"mode": "thresholds"},
            "thresholds": {
                "mode": "absolute",
                "steps": [{"value": value, "color": color} for value, color in steps],
            },
        }
    )


def ranking(panel_id, title, labels, expr, legend, x, y, w):
    add(
        panel_id,
        {
            "type": "bargauge",
            "title": title,
            "description": "Highest counts in the selected time range.",
            "targets": [target(f"sort_desc(topk(10, {expr}))", legend, "A", True)],
            "fieldConfig": {
                "defaults": {
                    "min": 0,
                    "decimals": 0,
                    "unit": "locale",
                    "displayName": "${__field.labels." + labels + "}",
                    "color": {"mode": "fixed", "fixedColor": "blue"},
                },
                "overrides": [],
            },
            "options": {
                "orientation": "horizontal",
                "displayMode": "basic",
                "showUnfilled": False,
                "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
            },
        },
        x,
        y,
        w,
        7,
    )


row(8, "Overview", 0)
kpi(
    2,
    "Est. requests",
    total,
    "locale",
    0,
    1,
    5,
    None,
    "Estimated RPC calls including failures. Client retries can add attempts or hide intermediate failures. Cache hits may skip the adapter. Uses a baseline less than one minute before the range or the first reading inside it. Without a baseline, one reading is unmeasured. An earlier successful scrape can establish zero for a new counter. A batch of five counts as five calls. Background probes are excluded.",
    0,
    height=3,
)
kpi(
    46,
    "Decoded bytes",
    grouped(response_bytes, "", "increase", "$__range"),
    "bytes",
    10,
    1,
    5,
    NEUTRAL,
    "Estimated total of complete decoded response bodies within the capture limit. Excludes headers, probes and incomplete bodies. Each batch counts once. Check Sized in Network performance for five-minute coverage. SDKs through 0.2.1 could include declared or compressed lengths.",
    2,
    height=3,
)
kpi(
    47,
    "Est. errors",
    errors,
    "locale",
    20,
    1,
    4,
    NEUTRAL,
    "Estimated unsuccessful application calls, including caller errors. Calls before the first successful scrape may be missing.",
    0,
    height=3,
)
ratio_colors(panels[-1], [(None, NEUTRAL), (1, AMBER)])
complete = (
    f"(({unverified} == 0) and on() ({classified} > 0)) unless on() {missing_coverage}"
)
coverage_flag = f'(label_replace(vector(1), "coverage", "Complete", "", "") and on() ({complete})) or on() vector(1)'
kpi(
    48,
    "Success rate",
    f"(1 - ({error_fraction})) * on() group_left(coverage) ({coverage_flag})",
    "percentunit",
    12,
    4,
    6,
    GREEN,
    "Successful calls divided by classified calls. The percentage stays neutral unless every call has a known outcome and coverage can be verified.",
    2,
    "Unmeasured",
    height=3,
)
ratio_colors(panels[-1], [(None, RED), (0.999, AMBER), (0.9999, GREEN)])
success = panels[-1]
success["targets"][0]["legendFormat"] = "{{coverage}}"
success["fieldConfig"]["defaults"].update(
    min=0, max=1, color={"mode": "fixed", "fixedColor": NEUTRAL}
)
success["fieldConfig"]["overrides"] = [
    {
        "matcher": {"id": "byName", "options": "Complete"},
        "properties": [{"id": "color", "value": {"mode": "thresholds"}}],
    }
]
kpi(
    101,
    "Successful calls",
    range_outcomes('outcome="ok"'),
    "locale",
    0,
    4,
    6,
    NEUTRAL,
    "Calls with a successful RPC reply. Divide by Classified calls to get Success rate.",
    0,
    height=3,
)
kpi(
    102,
    "Classified calls",
    classified,
    "locale",
    6,
    4,
    6,
    NEUTRAL,
    "Calls used to calculate success and error rates. Excludes caller cancellations and unverified calls.",
    0,
    height=3,
)
kpi(
    40,
    "Request rate",
    f"{total} / $__range_s",
    "reqps",
    5,
    1,
    5,
    None,
    "Total calls divided by the entire selected duration, including time before the app started.",
    3,
    height=3,
)
kpi(
    90,
    "Classification coverage",
    f"((1 - {unverified} / ({total} > 0)) >= 0) unless on() {missing_coverage}",
    "percentunit",
    18,
    4,
    6,
    NEUTRAL,
    coverage_help,
    2,
    "Unavailable",
    height=3,
)
ratio_colors(panels[-1], [(None, RED), (0.95, AMBER), (1, GREEN)])
classification_coverage = panels[-1]
sized = f"rpc_xray_sized_responses_total{{{SEL}}}"
range_responses = summed(http_responses)
range_sized = summed(sized)
kpi(
    104,
    "Bodies sized",
    f"clamp_max(({range_sized} or (0 * {range_responses})) / ({range_responses} > 0), 1) unless on() {missing_coverage}",
    "percentunit",
    15,
    1,
    5,
    NEUTRAL,
    "Share of HTTP responses included in Decoded bytes. A batch counts once. Unread, oversized or still-compressed bodies can be missing. No HTTP response means no denominator.",
    2,
    "Unavailable",
    height=3,
)


def below_full(color=None):
    result = {"text": "<100%"}
    if color:
        result["color"] = color
    return {
        "type": "range",
        "options": {"from": 0.99995, "to": 0.9999999999999999, "result": result},
    }


success["fieldConfig"]["defaults"]["mappings"].append(below_full())
near_full = below_full(AMBER)
for coverage_panel in (classification_coverage, panels[-1]):
    coverage_panel["fieldConfig"]["defaults"]["mappings"].append(near_full)
status_classes = f'sum by (status_class) (label_replace({grouped(http_responses, "status_code", "increase", "$__range")} > 0, "status_class", "${{1}}xx", "status_code", "([1-5])[0-9][0-9]")) > 0'
add(
    50,
    {
        "type": "piechart",
        "title": "HTTP classes · est.",
        "description": "Estimated responses between scrapes. A batch has one HTTP status even when it contains multiple calls. A JSON-RPC error inside HTTP 200 belongs to 2xx. Calls failing before headers have no HTTP class.",
        "targets": [target(status_classes, "{{status_class}}", "A", True)],
        "fieldConfig": {
            "defaults": {"unit": "locale", "decimals": 0},
            "overrides": [
                override("2xx", GREEN),
                override("3xx", "blue"),
                override("4xx", AMBER),
                override("5xx", RED),
            ],
        },
        "options": {
            "pieType": "donut",
            "displayLabels": [],
            "legend": {
                "showLegend": True,
                "displayMode": "table",
                "placement": "right",
                "values": ["value"],
            },
            "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
            "tooltip": {"mode": "single"},
        },
    },
    18,
    7,
    6,
    6,
)
for panel_id, label, title, x in [
    (51, "provider", "Providers by traffic", 0),
    (52, "chain", "Networks by traffic", 8),
]:
    counts = grouped(TRAFFIC, label, "increase", "$__range")
    table(
        panel_id,
        title,
        "Up to ten entries ranked by estimated calls over the selected range. A batch counts once per call.",
        {label: "Provider" if label == "provider" else "Network"},
        [("Calls", f"topk(10, {counts})", "locale", 0)],
        x,
        13,
        8,
        9,
        "Calls",
    )
    panels[-1]["fieldConfig"]["overrides"][0]["properties"].append(
        {"id": "custom.width", "value": 96}
    )

rolling_requests = grouped(TRAFFIC, "", "rate", rate_window)
rolling_errors = grouped(
    f'rpc_xray_requests_total{{{SEL},outcome!~"ok|unverified|cancelled"}}',
    "",
    "rate",
    rate_window,
)
rolling_classified = grouped(classified_metric, "", "rate", rate_window)
rolling_error_ratio = (
    f"({rolling_errors} or (0 * {rolling_requests})) / ({rolling_classified} > 0)"
)
plot(
    66,
    "Success rate over time",
    f"1 - ({rolling_error_ratio})",
    "Success",
    "percentunit",
    0,
    7,
    6,
    6,
    "Estimated share of successful RPC calls among classified calls in each interval.",
    GREEN,
)
plot(
    67,
    "Request rate over time",
    rolling_requests,
    "Calls/s",
    "reqps",
    6,
    7,
    6,
    6,
    "Application calls per second.",
)
plot(
    68,
    "Error rate over time",
    rolling_error_ratio,
    "Errors",
    "percentunit",
    12,
    7,
    6,
    6,
    "Share of unsuccessful RPC calls among classified calls in each interval.",
    RED,
)


def performance_trends(label, name, rate_id, success_id, rate_box, success_box):
    denominator = grouped(TRAFFIC, label, "rate", rate_window)
    known = grouped(classified_metric, label, "rate", rate_window)
    failed_rate = grouped(
        f'rpc_xray_requests_total{{{SEL},outcome!~"ok|unverified|cancelled"}}',
        label,
        "rate",
        rate_window,
    )
    legend = "{{" + label + "}}"
    plot(
        rate_id,
        "Request rate by " + name,
        denominator,
        legend,
        "reqps",
        *rate_box,
        "Application calls per second.",
    )
    plot(
        success_id,
        "Success rate by " + name,
        f"1 - (({failed_rate} or (0 * {denominator})) / ({known} > 0))",
        legend,
        "percentunit",
        *success_box,
        "Successful application calls divided by classified calls for each series.",
    )
    panels[-1]["fieldConfig"]["defaults"]["max"] = 1


plot(
    6,
    "Traffic by method",
    grouped(TRAFFIC, "method", "rate", rate_window),
    "{{method}}",
    "reqps",
    16,
    13,
    8,
    9,
    "Application requests per second by JSON-RPC method.",
)

for panel in panels:
    if panel["id"] in (66, 67, 68):
        panel["options"]["legend"]["showLegend"] = False

row(53, "Performance by network", 0)
kpi(
    54,
    "Active networks",
    f'count({grouped(TRAFFIC, "chain", "increase", "$__range")} > 0) or (0 * {total})',
    "short",
    0,
    1,
    5,
    None,
    "Networks with observed calls in the selected range.",
    0,
    height=4,
)
kpi(
    20,
    "Range p95 latency",
    latency_range,
    "s",
    0,
    5,
    5,
    None,
    "95th percentile across selected HTTP exchanges during the dashboard time range. Amber above 300 ms and red above 1 s. The Slow incident uses a separate rolling window and minimum traffic.",
    2,
    "Unmeasured",
    height=4,
)

latency_colors = [(None, GREEN), (0.300000000001, AMBER), (1.000000000001, RED)]
ratio_colors(panels[-1], latency_colors)

performance_trends("chain", "network", 55, 56, (0, 19, 12, 7), (12, 19, 12, 7))
plot(
    57,
    "Response bytes by network",
    grouped(response_bytes, "chain", "rate", rate_window),
    "{{chain}}",
    "Bps",
    0,
    26,
    24,
    7,
    "Measured response body bytes per second.",
)
plot(
    26,
    "Chain block rate",
    'max by (chain) (rpc_xray:chain_blocks_per_second{job=~"$job",chain=~"$network"})',
    "{{chain}}",
    "suffix: blocks/s",
    12,
    9,
    12,
    10,
    "Fastest observed head growth per selected chain over ten minutes, across all providers. Requires a positive measured rate.",
)

responses = grouped(http_responses, "chain", "increase")
measured = grouped(sized, "chain", "increase")

table(
    33,
    "Network performance · 5m",
    "Five-minute application traffic, errors and HTTP latency by chain. Error % divides provider failures by classified calls. Sized is the share of HTTP responses with a complete decoded body counted in response bytes. Click a chain to filter the dashboard. Blocks/s is chain-wide.",
    {"chain": "Network"},
    [
        ("Calls/s", grouped(TRAFFIC, "chain"), "reqps", 3),
        ("Error %", error_ratio("chain"), "percentunit", 3),
        (
            "Sized",
            f"clamp_max(({measured} or (0 * {responses})) / ({responses} > 0), 1)",
            "percentunit",
            2,
        ),
        (
            "p95",
            p95("chain", "5m"),
            "s",
            2,
        ),
        (
            "Blocks/s",
            'max by (chain) (rpc_xray:chain_blocks_per_second{job=~"$job",chain=~"$network"}) and on(chain) '
            + grouped(TRAFFIC, "chain"),
            "short",
            3,
        ),
    ],
    5,
    1,
    19,
    8,
    "Calls/s",
    drill_chain=True,
)
panels[-1]["fieldConfig"]["defaults"]["custom"]["minWidth"] = 124
network_fields = panels[-1]["fieldConfig"]
network_fields["overrides"].append(
    {
        "matcher": {"id": "byName", "options": "Sized"},
        "properties": [
            {
                "id": "mappings",
                "value": [*network_fields["defaults"]["mappings"], near_full],
            }
        ],
    }
)


def distribution(
    panel_id, title, description, expr, legend, unit, x, y, w, h, provider_pie
):
    options = {
        "pieType": "pie",
        "displayLabels": [],
        "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
        "legend": {
            "showLegend": True,
            "displayMode": "table",
            "placement": "bottom" if provider_pie else "right",
            "values": ["value"],
        },
        "tooltip": {
            "mode": "multi" if provider_pie else "single",
            "sort": "desc",
            "hideZeros": True,
        },
    }
    add(
        panel_id,
        {
            "type": "piechart",
            "title": title,
            "description": description,
            "targets": [target(f"({expr}) > 0", legend, "A", True)],
            "fieldConfig": {
                "defaults": {
                    "unit": unit,
                    "decimals": 1 if unit == "bytes" else 0,
                    "color": {"mode": "palette-classic"},
                },
                "overrides": [],
            },
            "options": options,
        },
        x,
        y,
        w,
        h,
    )


def status_bars(panel_id, title, description, expr, labels, x, y, h):
    legend = " · ".join("{{" + label + "}}" for label in labels)
    display_name = " · ".join("${__field.labels." + label + "}" for label in labels)
    add(
        panel_id,
        {
            "type": "bargauge",
            "title": title,
            "description": description,
            "targets": [target(f"sort_desc(({expr}) > 0)", legend, "A", True)],
            "fieldConfig": {
                "defaults": {
                    "displayName": display_name,
                    "min": 0,
                    "decimals": 0,
                    "unit": "locale",
                    "color": {"mode": "palette-classic"},
                },
                "overrides": [],
            },
            "options": {
                "orientation": "horizontal",
                "displayMode": "basic",
                "namePlacement": "left",
                "valueMode": "text",
                "showUnfilled": False,
                "sizing": "manual",
                "minVizHeight": 30,
                "maxVizHeight": 42,
                "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
                "text": {"valueSize": 16, "titleSize": 12},
            },
        },
        x,
        y,
        12,
        h,
    )


status_bars(
    69,
    "Status Code Distribution per Network",
    "HTTP exchanges grouped by network and exact response code for the selected range. A batch produces one response.",
    grouped(http_responses, "chain,status_code", "increase", "$__range"),
    ("chain", "status_code"),
    0,
    9,
    10,
)


def status_colors(prefix):
    rules = []
    for digit, color in [(1, "blue"), (2, GREEN), (3, "blue"), (4, AMBER), (5, RED)]:
        rule = override("", color)
        rule["matcher"] = {"id": "byRegexp", "options": f"/{prefix}{digit}[0-9]{{2}}$/"}
        rules.append(rule)
    return rules


panels[-1]["fieldConfig"]["overrides"] = status_colors(" · ")

row(58, "Performance by provider", 0)
kpi(
    59,
    "Providers",
    f'count({grouped(TRAFFIC, "provider", "increase", "$__range")} > 0) or (0 * {total})',
    "short",
    0,
    1,
    4,
    None,
    "Provider hosts with observed calls in the selected range.",
    0,
    height=5,
)
performance_trends("provider", "provider", 62, 16, (0, 6, 12, 7), (0, 13, 12, 7))
plot(
    63,
    "Response bytes by provider",
    grouped(response_bytes, "provider", "rate", rate_window),
    "{{provider}}",
    "Bps",
    12,
    13,
    12,
    7,
    "Measured response body bytes per second.",
)
add(
    7,
    series(
        "Response latency · p95",
        "Client-observed HTTP duration per provider. A batch has one duration. The dashed line is the 300 ms reference.",
        [
            target(
                p95("provider", rate_window),
                "{{provider}}",
                "A",
            ),
            target(f"vector(0.3) and on () {signal}", "Target", "B"),
        ],
        "s",
        [override("Target", NEUTRAL, TARGET_LINE)],
        minimum=0,
        fill=9,
    ),
    12,
    6,
    12,
    7,
)

heads = f"rpc_xray_head_block{{{SEL}}}"
missing_heads = f"({TRAFFIC} unless on(job,instance,chain,provider,rpc_xray_host) {heads})"
partial = f"({monitored} and on() count({missing_heads}))"
head_keys = {"chain": "Network", "provider": "Provider"}
table(
    32,
    "Latest head and probes",
    "Missing means at least one reporting endpoint has no recent head for this provider. Enable probes or read the latest block. Other apps can still supply the displayed height and age. Probes/s counts explicit probes separately from application calls. No samples means no measurable probe rate. Reading the latest block can suppress scheduled probes. Measured describes data availability. Age turns red after 180 seconds without an advance.",
    head_keys,
    [
        (
            "Head data",
            f"(0 * count by(chain,provider)({missing_heads})) or (1 + 0 * count by(chain,provider)({heads}))",
            "short",
            0,
        ),
        (
            "Latest block",
            f"max by (chain,provider)(rpc_xray_head_block{{{SEL}}})",
            "locale",
            0,
        ),
        (
            "Head age",
            f"clamp_min(max by (chain,provider)(time() - max by(job,chain,provider)(rpc_xray_head_last_advance_timestamp_seconds{{{SEL}}})), 0)",
            "s",
            0,
        ),
        (
            "Probes/s",
            grouped(f"rpc_xray_probe_requests_total{{{SEL}}}", "chain,provider"),
            "reqps",
            2,
        ),
    ],
    0,
    20,
    24,
    9,
    "Head age",
)
head_columns = {
    override["matcher"]["options"]: override["properties"]
    for override in panels[-1]["fieldConfig"]["overrides"]
}
head_format = head_columns["Head data"]
head_format.append({"id": "custom.cellOptions", "value": {"type": "color-text"}})
head_format.append({
    "id": "mappings",
    "value": [{"type": "value", "options": {
        "0": {"text": "Missing", "color": AMBER},
        "1": {"text": "Measured", "color": NEUTRAL},
    }}],
})


head_columns["Head age"].extend(
    threshold_override("Head age", [(NEUTRAL, None), (RED, 180.000001)])["properties"]
)
head_columns["Head age"].append({"id": "custom.cellOptions", "value": {"type": "color-text"}})
head_columns["Probes/s"].extend([
    {"id": "noValue", "value": "No samples"},
    {"id": "mappings", "value": [
        {"type": "special", "options": {
            "match": kind, "result": {"text": "No samples", "color": NEUTRAL}
        }} for kind in ("null", "nan")
    ]},
])


distribution(
    70,
    "Provider Load Distribution",
    "Share of RPC calls per provider over the selected range. Each batch member counts as a call.",
    grouped(TRAFFIC, "provider", "increase", "$__range"),
    "{{provider}}",
    "locale",
    0,
    29,
    12,
    15,
    True,
)
http_errors = f'rpc_xray_http_responses_total{{{SEL},status_code=~"[45].."}}'
errors_by_code = grouped(http_errors, "provider,status_code", "increase", "$__range")
status_bars(
    72,
    "HTTP errors by provider",
    "HTTP error responses grouped by provider and status class (4xx or 5xx) in the selected range. JSON-RPC errors returned with HTTP 200 appear in Error analytics.",
    f'sum by (provider,status_class) (label_replace({errors_by_code} > 0, "status_class", "${{1}}xx", "status_code", "([45])[0-9][0-9]"))',
    ("provider", "status_class"),
    12,
    29,
    15,
)

for error_class, color in [("4xx", AMBER), ("5xx", RED)]:
    error_color = override("", color)
    error_color["matcher"] = {"id": "byRegexp", "options": f"/ · {error_class}$/"}
    panels[-1]["fieldConfig"]["overrides"].append(error_color)

provider_calls = grouped(TRAFFIC, "provider", "increase", "$__range")
provider_faults = failures("provider", "increase", "$__range")
kpi(
    73,
    "With faults",
    f"sum({provider_faults} > bool 0) and on () ({classified} > 0)",
    "short",
    4,
    1,
    4,
    GREEN,
    "Providers with at least one provider-side failure over the selected range. Request and contract errors are excluded.",
    0,
    "Unmeasured",
    height=5,
)
ratio_colors(panels[-1], [(None, GREEN), (1, AMBER)])

provider_p95 = p95("provider")
provider_classified = grouped(classified_metric, "provider", "increase", "$__range")
active_provider_error_ratio = f"{provider_faults} / ({provider_classified} > 0)"
highest_error_rate = f'topk(1, ({active_provider_error_ratio}) > 0) or on () label_replace(0 * ({classified} > 0), "provider", "No provider faults", "", "")'
for panel_id, title, expr, unit, x, width, help_text in [
    (
        74,
        "Busiest provider",
        f"topk(1, ({provider_calls} > 0) / $__range_s)",
        "reqps",
        8,
        5,
        "Provider with the highest average application calls per second over the selected range.",
    ),
    (
        75,
        "Slowest provider p95",
        f"topk(1, {provider_p95} >= 0)",
        "s",
        13,
        5,
        "Highest per-provider 95th percentile of measured HTTP exchange duration over the selected range. Amber above 300 ms and red above 1 s. The Slow incident uses a separate rolling window and minimum traffic.",
    ),
    (
        76,
        "Highest error rate",
        highest_error_rate,
        "percentunit",
        18,
        6,
        "Highest share of classified calls ending in provider-side failures over the selected range. Request and contract errors are excluded from failures. Ties show one provider.",
    ),
]:
    kpi(
        panel_id,
        title,
        expr,
        unit,
        x,
        1,
        width,
        None,
        help_text,
        3 if unit == "reqps" else 2,
        "No samples",
        height=5,
    )
    panels[-1]["targets"][0]["legendFormat"] = "{{provider}}"
    panels[-1]["options"]["textMode"] = "value_and_name"

    if panel_id == 75:
        ratio_colors(panels[-1], latency_colors)
    if panel_id == 76:
        panels[-1]["options"]["wideLayout"] = False
        ratio_colors(
            panels[-1], [(None, GREEN), (0.0001 + 1e-12, AMBER), (0.001 + 1e-12, RED)]
        )

performance = panels
panels = []

row(15, "Error analytics", 31)
budget = "(1 - 0.9999)"

kpi(
    80,
    "Errors/s",
    f"{errors} / $__range_s",
    "short",
    0,
    32,
    6,
    NEUTRAL,
    "Average failed RPC calls per second over the selected time range. Retries visible to the adapter count separately, even when the operation eventually succeeds. Includes provider failures and request or contract errors. For example, 30 failed calls in 5 minutes average 0.1 errors per second.",
    3,
    "No samples",
)
ratio_colors(panels[-1], [(None, NEUTRAL), (1e-12, AMBER)])

kpi(
    28,
    "Provider error rate",
    f"{failed} / ({classified} > 0)",
    "percentunit",
    6,
    32,
    6,
    NEUTRAL,
    "Percentage of classified RPC calls counted as provider failures. For example, 5 provider failures in 100 calls give 5%. Caller errors count only in the denominator. Caller cancellations and unverified calls are excluded. With incomplete or unknown coverage, a low rate stays neutral. Warnings and critical rates keep their colors.",
    3,
    "Unmeasured",
)
target_bands(
    panels[-1],
    [
        ("base", "0", GREEN),
        ("warning", f"{budget} + 1e-12", AMBER),
        ("critical", f"10 * {budget} + 1e-12", RED),
    ],
    measured=f"(({complete}) or on() (({failed} / ({classified} > 0)) > ({budget} + 1e-12)))",
)

panels[-1]["fieldConfig"]["defaults"].update({"min": 0, "max": 1})

kpi(
    4,
    "Provider failures",
    failed,
    "locale",
    12,
    32,
    6,
    "text",
    "Calls that hit an HTTP error, a rate limit, a timeout, a network failure or a provider JSON-RPC error. An invalid response also counts. Check the breakdown below to see which happened.",
    0,
)

kpi(
    5,
    "Caller errors",
    caller,
    "locale",
    18,
    32,
    6,
    None,
    "The endpoint replied, but the RPC call was rejected. Examples include invalid parameters, an unknown method, a contract revert or insufficient funds. rpc-xray counts these separately from provider failures.",
    0,
)

ratio_colors(panels[-1], [(None, NEUTRAL), (1, AMBER)])

kpi(
    18,
    "Extra wait",
    f"sum({observed(f'rpc_xray_slow_seconds_total{{{SEL}}}')}) or (0 * {total})",
    "s",
    12,
    35,
    6,
    None,
    "Adds up the time each HTTP request took beyond its first second. A 3.5-second request adds 2.5 seconds. A 0.8-second request adds zero. Parallel requests add up, and a batch counts once.",
    1,
)

ratio_colors(panels[-1], [(None, NEUTRAL), (0.000001, AMBER)])

kpi(
    91,
    "Unverified",
    f"{unverified} unless on() {missing_coverage}",
    "locale",
    6,
    35,
    6,
    NEUTRAL,
    coverage_help,
    0,
)
ratio_colors(panels[-1], [(None, NEUTRAL), (1, AMBER)])

kpi(
    103,
    "Classified requests",
    classified,
    "locale",
    0,
    35,
    6,
    NEUTRAL,
    "Calls used to calculate provider error rate. Excludes caller cancellations and unverified calls.",
    0,
)

http_error_colors = status_colors("HTTP ")
http_error_counts = grouped(http_errors, "status_code", "increase", "$__range")
distribution(
    81,
    "HTTP errors by code",
    "Each slice shows one status code’s share of HTTP 4xx and 5xx responses in the selected period. A batch counts once. Errors inside HTTP 200 and calls without an HTTP response are excluded.",
    http_error_counts,
    "HTTP {{status_code}}",
    "locale",
    0,
    38,
    8,
    7,
    False,
)
panels[-1]["options"]["legend"].update(displayMode="list", values=["value"])
panels[-1]["fieldConfig"]["overrides"] = http_error_colors

non_ok = f'rpc_xray_requests_total{{{SEL},outcome!~"ok|unverified|cancelled"}}'
mix = f'{summed(non_ok, " by (outcome)")} or on () label_replace(0 * {total}, "outcome", "Zero baseline", "__name__", ".*")'

add(
    14,
    {
        "type": "bargauge",
        "title": "Observed errors by outcome",
        "description": "Each failed RPC call appears once. HTTP errors include 4xx and 5xx responses. Rate limits include HTTP 429 and RPC throttling. A timeout means the deadline expired. A network failure means the connection failed. RPC errors include invalid responses. Caller errors include rejected requests and contract reverts.",
        "targets": [target(mix, "{{outcome}}", "A", True)],
        "fieldConfig": {
            "defaults": {
                "min": 0,
                "displayName": "${__field.labels.outcome}",
                "noValue": "Unmeasured",
                "mappings": [
                    {
                        "type": "special",
                        "options": {
                            "match": "nan",
                            "result": {"text": "Unmeasured", "color": NEUTRAL},
                        },
                    }
                ],
                "color": {"mode": "fixed", "fixedColor": "blue"},
                "decimals": 0,
            },
            "overrides": [
                override("caller_error", "blue"),
                override("Zero baseline", NEUTRAL),
            ],
        },
        "options": {
            "displayMode": "basic",
            "namePlacement": "left",
            "orientation": "horizontal",
            "showUnfilled": False,
            "reduceOptions": {"calcs": ["lastNotNull"], "values": False},
            "text": {"valueSize": 18, "titleSize": 13},
            "valueMode": "text",
        },
    },
    8,
    38,
    7,
    7,
)

rolling_faults = grouped(
    f"rpc_xray_requests_total{{{SEL},{FAILED}}}", "outcome", "rate", rate_window
)
plot(
    17,
    "Provider failures over time",
    f'{rolling_faults} or on () label_replace(0 * sum(rate({TRAFFIC}[{rate_window}])), "outcome", "Zero baseline", "__name__", ".*")',
    "{{outcome}}",
    "reqps",
    15,
    38,
    9,
    7,
    "Hover over the last point for its sample time. Last chart sample shows the last plotted time. The chart follows aligned intervals, so a fresh failure can appear in the totals before the next point. Zero is a reference line. Failed calls per second by cause. Check HTTP status codes for responses such as 403 or 503. Rate limits include 429 and RPC throttling. Timeouts and connection failures can occur before any HTTP response arrives.",
)

failure_plot = panels[-1]
failure_plot["maxDataPoints"] = 600
failure_plot["options"]["legend"].update(calcs=["lastNotNull"])
failure_plot["fieldConfig"]["overrides"].append(
    override("Zero baseline", NEUTRAL, [
        {"id": "custom.hideFrom", "value": {"legend": True, "tooltip": False, "viz": False}}
    ])
)
last_point = f'max(timestamp({failure_plot["targets"][0]["expr"]})) * 1000'
add(
    92,
    stat(
        "Last chart sample",
        "Last point on Provider failures over time, including points with zero failures. This is a sample time, not the time of the last error. Totals can include a newer scrape.",
        [target(last_point, "Last point", "A")],
        "time:HH:mm:ss",
        base_color=NEUTRAL,
        no_value="No samples",
    ),
    18,
    35,
    6,
    3,
)
panels[-1]["maxDataPoints"] = failure_plot["maxDataPoints"]

plot(
    34,
    "Error rate by provider · 5m",
    error_ratio("provider"),
    "{{provider}}",
    "percentunit",
    0,
    45,
    12,
    7,
    "Provider failures divided by classified calls for each provider over five minutes.",
)
plot(
    35,
    "HTTP responses by status code",
    grouped(
        f"rpc_xray_http_responses_total{{{SEL}}}", "status_code", "rate", rate_window
    ),
    "HTTP {{status_code}}",
    "reqps",
    12,
    45,
    12,
    7,
    "Actual HTTP responses per second. One response per observed exchange, including batches. Errors inside HTTP 200 retain status 200. Requires an SDK with HTTP status instrumentation.",
)

panels[-1]["fieldConfig"]["defaults"]["custom"].update(
    {"axisPlacement": "left", "axisLabel": "Other codes"}
)
panels[-1]["fieldConfig"]["overrides"] = [
    override(
        "HTTP 200",
        "green",
        [
            {"id": "custom.axisPlacement", "value": "right"},
            {"id": "custom.axisLabel", "value": "HTTP 200"},
            {"id": "custom.fillOpacity", "value": 0},
        ],
    ),
    *http_error_colors,
]

outcome_counts = grouped(
    f"rpc_xray_requests_total{{{SEL},{FAILED}}}", "provider,chain,outcome", "increase"
)
leading = f"topk by (provider,chain)(1,{outcome_counts} > 0)"
table(
    36,
    "Provider failures · 5m",
    "Estimated five-minute counts. Error % divides failed calls by classified calls before rounding the displayed counts. Each row compares a provider on one chain. Leading failure is its most frequent provider-side outcome.",
    head_keys,
    [
        ("Calls", grouped(TRAFFIC, "chain,provider", "increase"), "locale", 0),
        ("Failed calls", failures("chain,provider", "increase"), "locale", 0),
        ("Classified", classified_count("chain,provider"), "locale", 0),
        ("Error %", error_ratio("chain,provider"), "percentunit", 3),
        (None, leading, "short", 0),
    ],
    0,
    52,
    24,
    7,
    "Failed calls",
    extra_fields={"outcome": "Leading failure"},
)
table(
    37,
    "Methods with most failures · 5m",
    "Methods ranked by estimated failed calls. Error % divides failed calls by classified calls before rounding the displayed counts.",
    {"method": "Method"},
    [
        ("Failed calls", failures("method", "increase"), "locale", 0),
        ("Calls", grouped(TRAFFIC, "method", "increase"), "locale", 0),
        ("Classified", classified_count("method"), "locale", 0),
        ("Error %", error_ratio("method"), "percentunit", 3),
    ],
    0,
    59,
    24,
    7,
    "Failed calls",
)

ranking(
    64,
    "Networks by errors",
    "chain",
    grouped(
        f'rpc_xray_requests_total{{{SEL},outcome!~"ok|unverified|cancelled"}}',
        "chain",
        "increase",
        "$__range",
    ),
    "{{chain}}",
    0,
    66,
    12,
)
ranking(
    65,
    "HTTP error codes",
    "status_code",
    http_error_counts,
    "{{status_code}}",
    12,
    66,
    12,
)

row(27, "Incidents", 56)

incident_status = f"(2 + 0 * count({live_alerts})) or (1 + 0 * count({pending})) or (5 + 0 * {rule_gap}) or (4 + 0 * {partial}) or (0 * {monitored}) or (3 + 0 * {signal})"
kpi(
    42,
    "Status",
    incident_status,
    "short",
    0,
    57,
    4,
    NEUTRAL,
    "Firing takes precedence over pending. Rule gap means the latest check in the past hour is at least 45 seconds old. This allows 15 seconds for the next check to finish. Check Prometheus before assuming recovery. Missing heads means some reporting apps lack recent block data. Enable probes or read the latest head. Quiet means no open incidents among measured signals. Lag also needs two providers on the same network.",
    0,
    "No samples",
)
status_tile(
    panels[-1],
    {
        0: ("Quiet", GREEN),
        1: ("Pending", AMBER),
        2: ("Firing", RED),
        3: ("Awaiting rules", NEUTRAL),
        4: ("Missing heads", AMBER),
        5: ("Rule gap", AMBER),
    },
)

kpi(
    9,
    "Firing",
    f"count({live_alerts}) or (0 * {monitored})",
    "short",
    4,
    57,
    4,
    NEUTRAL,
    "Firing incident rules matching the selected job, network and provider.",
    0,
)
panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Firing", [(NEUTRAL, None), (GREEN, 0), (RED, 1)])
]

kpi(
    10,
    "Pending",
    f"count({pending}) or (0 * {monitored})",
    "short",
    8,
    57,
    4,
    "text",
    "Rules waiting for their configured hold time.",
    0,
)

panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Pending", [(NEUTRAL, None), (GREEN, 0), (AMBER, 1)])
]

kpi(
    11,
    "Head age",
    f"clamp_min(max(time() - max by(job,chain,provider)(rpc_xray_head_last_advance_timestamp_seconds{{{SEL}}})), 0)",
    "s",
    12,
    57,
    4,
    NEUTRAL,
    "Age of the oldest last advance among measured providers. Requires a recent head observation.",
    0,
    "Head unmeasured",
)

panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Head age", [(NEUTRAL, None), (GREEN, 0), (RED, 180.000001)])
]

peer_heads = 'rpc_xray_head_block{job=~"$job"}'
peer_lag = (
    f"min by(job,instance,chain,provider)(rpc_xray_head_lag_blocks{{{SEL}}} "
    f"and on(job,instance,chain,provider,rpc_xray_host) {heads}) and on(job,instance,chain) "
    f"(count by(job,instance,chain)(max by(job,instance,chain,provider)({peer_heads})) > 1)"
)

kpi(
    90,
    "Head lag",
    f"max(rpc_xray:head_lag_seconds{{{SEL}}} and on(job,chain,provider) ({peer_lag}))",
    "s",
    16,
    57,
    4,
    NEUTRAL,
    "Largest estimated delay behind a peer. Lagging fires above two minutes for five continuous minutes. Requires two measured heads and an advancing network.",
    1,
    "Unmeasured",
)
panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Head lag", [(NEUTRAL, None), (GREEN, 0), (RED, 120.000001)])
]

kpi(
    12,
    "Block lag",
    f"max({peer_lag})",
    "short",
    20,
    57,
    4,
    NEUTRAL,
    "Blocks behind a peer on the same chain, using the best head per provider in each registry. Two measured providers on one chain in the same registry are required.",
    0,
    "Needs two heads",
)


evaluation_samples = f"{evaluation_timestamp}[$__range]"
evaluation_count = f"count_over_time({evaluation_samples})"
evaluation_span = f"last_over_time({evaluation_samples}) - first_over_time({evaluation_samples})"
kpi(
    120,
    "Missed checks",
    f"max(clamp_min(floor(({evaluation_span}) / 30) + 1 - ({evaluation_count} >= 2), 0))",
    "short",
    20,
    60,
    4,
    NEUTRAL,
    "Missing 30-second incident checks between the first and last recorded evaluations in the selected range. Counts a missed check once across all providers, even if several alerts were firing. Requires two samples. Current gaps appear in Status.",
    0,
    "Need samples",
)
ratio_colors(panels[-1], [(None, NEUTRAL), (1, AMBER)])


kpi(
    121,
    "History end",
    "vector(time() * 1000)",
    "time:HH:mm:ss Z",
    20,
    63,
    4,
    NEUTRAL,
    "End of the selected history in dashboard time with its UTC offset. Slack shows UTC. A cleared Slack notification links to history ending at clearance.",
)


def history_state(expr, label):
    return f'label_replace({expr}, "incident", "{label}", "__name__", ".*")'


history_firing = f'label_replace(max by (alertname) ({live_alerts}), "incident", "$1", "alertname", "(?:RpcXray)?(.+)")'
range_end = "${__to:date:seconds}"
end_alerts = current_alerts("firing", range_end)
last_interval = "scalar(clamp_min(vector($__interval_ms / 1000), 15))"
new_at_end = (
    f'({end_alerts} unless {live_alerts}) '
    f'and on () (vector(time()) > {range_end} - {last_interval})'
)
end_marker = f'label_replace(max by (alertname) ({new_at_end}), "incident", "Firing at range end · $1", "alertname", "(?:RpcXray)?(.+)")'
timeline = " or on () ".join(
    [
        f"({history_firing} or {end_marker})",
        history_state(f"5 + 0 * {rule_gap}", "Rule gap"),
        history_state(f"4 + 0 * {partial}", "Missing heads"),
        history_state(f"0 * {monitored}", "Quiet"),
        history_state(f"2 + 0 * {signal}", "Awaiting rules"),
        history_state("vector(3)", "No samples"),
    ]
)

add(
    13,
    {
        "type": "state-timeline",
        "title": "Incident history",
        "description": "Each row groups one incident type across the selected jobs, networks and providers. Rule gap marks missing evaluations. A gap does not establish recovery. Zoom in for short gaps. Cleared notification links end at clearance, so the final bar can reach the right edge. Firing at range end marks an alert that was firing at the selected end time but was missing from the last chart sample. Its marker covers the final chart interval. Select a job, network and provider to isolate its history. Missing heads means at least one reporting app lacked a recent head. Quiet requires request samples, head observations and a rule evaluation. Awaiting rules means there is traffic but no incident check in the past hour. No samples means no matching request telemetry.",
        "targets": [target(timeline, "{{incident}}", "A")],
        "fieldConfig": {
            "defaults": {
                "custom": {"fillOpacity": 75, "lineWidth": 0, "spanNulls": False},
                "mappings": [
                    {
                        "type": "value",
                        "options": {
                            "0": {"text": "Quiet", "color": "dark-green"},
                            "4": {"text": "Missing heads", "color": AMBER},
                            "5": {"text": "Rule gap", "color": AMBER},
                            "1": {"text": "Firing", "color": RED},
                            "2": {"text": "Awaiting rules", "color": AMBER},
                            "3": {"text": "No samples", "color": "panel-bg"},
                        },
                    }
                ],
            },
            "overrides": [],
        },
        "options": {
            "showValue": "never",
            "rowHeight": 0.75,
            "mergeValues": True,
            "legend": {"showLegend": False},
            "tooltip": {"mode": "single"},
        },
    },
    0,
    60,
    20,
    6,
)

for panel_id, name, metric, explanation, x in [
    (
        38,
        "HTTP errors, rate limits and connection failures · 5% limit",
        "rpc_xray:transport_error_ratio:rate3m",
        "Share of calls that returned HTTP 4xx or 5xx, hit a rate limit, timed out or had a network failure. Rate limits include throttling reported inside HTTP 200. Check Error analytics for the cause.",
        0,
    ),
    (
        39,
        "JSON-RPC errors · 5% limit",
        "rpc_xray:rpc_error_ratio:rate3m",
        "Share of calls with a provider error or an invalid JSON-RPC response, even when HTTP reports success. The adjacent chart counts rate limits. Request and contract errors are excluded.",
        12,
    ),
]:
    add(
        panel_id,
        series(
            name,
            explanation
            + " Only classified calls enter the fraction. The alert fires when the three-minute share stays above 5% for one minute with more than 0.1 classified calls/s on that network and provider.",
            [
                target(f"vector(0.05) and on () {signal}", "Threshold · 5%", "B"),
                target(
                    f"({metric}{{{SEL}}} * 1) or (0 * (rpc_xray:classified:rate3m{{{SEL}}} > 0))",
                    "{{job}} · {{chain}} · {{provider}}",
                    "A",
                ),
            ],
            "percentunit",
            [override("Threshold · 5%", AMBER, TARGET_LINE)],
            minimum=0,
        ),
        x,
        66,
        12,
        9,
    )

for panel_id, title, signal_query, threshold, x, description in [
    (
        77,
        "Head age",
        f"time() - max by (job, chain, provider) (rpc_xray_head_last_advance_timestamp_seconds{{{SEL}}})",
        180,
        0,
        "Seconds since the last observed head advance. Stale fires at the first evaluation above 180 seconds.",
    ),
    (
        78,
        "Head lag",
        f"rpc_xray:head_lag_seconds{{{SEL}}}",
        120,
        8,
        "Time behind the best observed head, using the network’s measured block rate. Lagging fires after five continuous minutes above 120 seconds (2 minutes).",
    ),
    (
        79,
        "p95 latency",
        f'rpc_xray:latency_seconds:p95_1m{{{SEL}}} and (sum by (job, chain, provider) (rpc_xray:outcomes:rate3m{{{SEL},outcome!="cancelled"}}) > 0.1)',
        1,
        16,
        "One-minute p95 HTTP latency. Slow fires after three continuous minutes above 1 second while the three-minute request rate exceeds 0.1 calls/s excluding cancellations. Gaps indicate missing or ineligible samples.",
    ),
]:
    threshold_label = f"Threshold · {threshold} s"
    add(
        panel_id,
        series(
            f"{title} · {threshold} s limit",
            description,
            [
                target(
                    f"vector({threshold}) and on () count({signal_query})",
                    threshold_label,
                    "B",
                ),
                target(signal_query, "{{job}} · {{chain}} · {{provider}}", "A"),
            ],
            "s",
            [override(threshold_label, AMBER, TARGET_LINE)],
            minimum=0,
        ),
        x,
        75,
        8,
        13,
    )

row(21, "Fleet history", 73)

buckets = 'sum(last_over_time(rpc_xray:failed_requests:rate5m_total{job=~"$job"}[5m]))[7d:5m]'
incident_minutes = 'sum_over_time(max(last_over_time(rpc_xray:incident_any_by_job:max5m{job=~"$job"}[5m]))[7d:5m]) * 5'
weekly = f"sum_over_time({buckets}) * 300"
complete_week = f"({weekly}) and (count_over_time({buckets}) >= 2016)"

previous_week = complete_week.replace("[7d:5m]", "[7d:5m] offset 7d")
kpi(
    43,
    "Weekly trend",
    f"sgn(round({complete_week}) - round({previous_week}))",
    "short",
    0,
    74,
    4,
    NEUTRAL,
    "Compares estimated failure counts in the last seven days with the preceding seven. Both weeks require all 2,016 five-minute samples.",
    0,
    "Need two weeks",
)
status_tile(
    panels[-1],
    {
        -1: ("Fewer failures", GREEN),
        0: ("Unchanged", NEUTRAL),
        1: ("More failures", AMBER),
    },
)

add(
    22,
    stat(
        "Fleet failures · 7d",
        "Fleet estimates from five-minute samples. This week includes available samples. Showing the previous week or forecasting requires all 2,016 five-minute samples.",
        [
            target(weekly, "This week", "A", True),
            target(
                previous_week,
                "Previous week",
                "B",
                True,
            ),
        ],
        "locale",
        decimals=0,
        base_color="text",
        no_value="Collecting history",
    ),
    12,
    74,
    6,
    3,
)
panels[-1]["options"].update(
    {"textMode": "value_and_name", "wideLayout": False, "text": {"titleSize": 13}}
)

add(
    23,
    stat(
        "Fleet forecast",
        "Estimated failures in 30 and 90 days at the observed weekly rate.",
        [
            target(f"({complete_week}) * 30 / 7", "30 days", "A", True),
            target(f"({complete_week}) * 90 / 7", "90 days", "B", True),
        ],
        "locale",
        decimals=0,
        base_color="text",
        no_value="Collecting history",
    ),
    18,
    74,
    6,
    3,
)
panels[-1]["options"].update(
    {"textMode": "value_and_name", "wideLayout": False, "text": {"titleSize": 13}}
)

kpi(
    24,
    "Firing · 7d",
    incident_minutes,
    "suffix: min",
    4,
    74,
    4,
    "text",
    "Minutes with at least one firing incident across selected jobs in the last seven days. The value updates in five-minute steps.",
    0,
    "Collecting history",
)


panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Firing · 7d", [(NEUTRAL, None), (AMBER, 1)])
]

kpi(
    144,
    "Coverage · 7d",
    f"count_over_time({buckets}) / 2016",
    "percentunit",
    8,
    74,
    4,
    "text",
    "Forecasts need all 2,016 five-minute samples. During the first week this fills gradually. For unexpected gaps check Prometheus Rules and prometheus_rule_evaluation_failures_total.",
    3,
    "Collecting history",
)
panels[-1]["fieldConfig"]["overrides"] = [
    threshold_override("Coverage · 7d", [(AMBER, None), (GREEN, 1)])
]

add(
    44,
    series(
        "Weekly failure comparison",
        "Rolling seven-day failure estimates across selected jobs at each point in the selected time range. Both lines require a complete week of samples.",
        [
            target(complete_week, "Trailing week", "A"),
            target(previous_week, "Previous week", "B"),
        ],
        "locale",
        [
            override("Trailing week", "blue"),
            override("Previous week", NEUTRAL, TARGET_LINE),
        ],
        fill=4,
    ),
    0,
    77,
    12,
    7,
)

plot(
    45,
    "Incident minutes over time",
    incident_minutes,
    "Trailing seven days",
    "m",
    12,
    77,
    12,
    7,
    "Rolling minutes across selected jobs with at least one firing incident over the trailing seven days. Simultaneous incidents count once.",
    "orange",
)


def query_variable(name, label, query):
    return {
        "type": "query",
        "name": name,
        "label": label,
        "datasource": DS,
        "query": {"query": query, "refId": "A"},
        "definition": query,
        "includeAll": True,
        "multi": True,
        "allValue": ".*",
        "current": {"text": "All", "value": "$__all"},
        "refresh": 2,
        "sort": 1,
    }


defaults = {
    "__inputs": [
        {
            "name": "DS_PROMETHEUS",
            "label": "Prometheus",
            "description": "Choose the datasource with rpc-xray metrics and rules.",
            "type": "datasource",
            "pluginId": "prometheus",
            "pluginName": "Prometheus",
        },
    ],
    "tags": ["rpc-xray"],
    "schemaVersion": 39,
    "version": 15,
    "editable": True,
    "graphTooltip": 1,
    "time": {"from": "now-30m", "to": "now"},
    "refresh": "30s",
    "timezone": "browser",
    "templating": {
        "list": [
            query_variable(
                "job", "Job", "label_values(rpc_xray_info, job)"
            ),
            query_variable(
                "network", "Network", 'label_values(rpc_xray_requests_total{job=~"$job"}, chain)'
            ),
            query_variable(
                "provider",
                "Provider",
                'label_values(rpc_xray_requests_total{job=~"$job",chain=~"$network"}, provider)',
            ),
        ]
    },
}


def write_dashboard(uid, title, description, sections, other_uid, other_title):
    dashboard = {
        **defaults,
        "uid": uid,
        "title": title,
        "description": description,
        "links": [
            {
                "type": "link",
                "title": other_title,
                "url": f"d/{other_uid}/{other_title.lower().replace(' ', '-')}",
                "includeVars": True,
                "keepTime": True,
                "targetBlank": False,
            }
        ],
        "panels": sorted(
            sections, key=lambda p: (p["gridPos"]["y"], p["gridPos"]["x"])
        ),
    }
    path = pathlib.Path(__file__).with_name(uid + ".json")
    path.write_text(json.dumps(dashboard, indent=2) + "\n")
    print(f"wrote {path.name}")


write_dashboard(
    "rpc-xray",
    "RPC Performance",
    "Compare RPC traffic, success rates, response bytes and latency by network and provider.",
    performance,
    "rpc-xray-errors",
    "Errors and Incidents",
)
write_dashboard(
    "rpc-xray-errors",
    "Errors and Incidents",
    "Investigate failed calls, check incident thresholds and compare weekly fleet history.",
    panels,
    "rpc-xray",
    "RPC Performance",
)
