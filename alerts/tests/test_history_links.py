import json
import re
import subprocess
import tempfile
from itertools import product
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parents[2]
dashboard = json.loads((root / "dashboards/rpc-xray-errors.json").read_text())
history = next(p for p in dashboard["panels"] if p["title"] == "Incident history")


def title_link(config):
    return re.search(r"(?m)^ +title_link: '(.+)'$", config.read_text())[1]


stack = (root / "stack/alertmanager.yml").read_text()
standalone = (root / "alerts/alertmanager.yml").read_text()

def incident_fields(config):
    receiver = config.split("  - name: rpc-xray-slack", 1)[1].split("  - name:", 1)[0]
    fields = [re.search(rf"(?m)^ +{name}: '(.+)'$", receiver)[1] for name in ("color", "title")]
    fields.append(" ".join(receiver.split("text: >-", 1)[1].split("footer:", 1)[0].split()))
    return fields


fields = incident_fields(stack)
base_template = '{{ template "xray.grafana" . }}'
assert incident_fields(stack.replace(base_template, "http://localhost:3000")) == incident_fields(standalone)
link = title_link(root / "stack/alertmanager.yml")
assert link.replace(base_template, "http://localhost:3000") == title_link(root / "alerts/alertmanager.yml")

with tempfile.TemporaryDirectory() as directory:
    folder = Path(directory)
    (folder / "base.tmpl").write_text(
        '{{ define "xray.grafana" }}https://monitor.example/grafana{{ end }}'
    )
    cases = [
        ("RpcXrayHttpErrors", "Failing requests", "request failure rate"),
        ("RpcXrayRpcErrors", "JSON-RPC errors", "JSON-RPC error rate"),
        ("RpcXrayStale", "Stale head", "head age"),
        ("RpcXrayLagging", "Lagging head", "head lag"),
        ("RpcXraySlow", "Slow answers", "p95 latency"),
    ]
    states = [("firing", "now"), ("resolved", "1735690800371")]
    for (alert, incident, signal), (status, end) in product(cases, states):
        labels = {"alertname": alert, "job": "rpc-xray-api/prod", "chain": "base", "provider": "rpc.example:8545"}
        data = {
            "status": status,
            "commonLabels": labels,
            "commonAnnotations": {"summary": incident, "description": "Check traffic", "incident": incident},
            "alerts": [
                {
                    "startsAt": "2025-01-01T00:10:00.371Z",
                    "endsAt": "2025-01-01T00:20:00.371Z",
                }
            ],
        }
        (folder / "data.json").write_text(json.dumps(data))
        rendered = subprocess.check_output(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--user=0:0",
                "-v",
                f"{folder}:/test:ro",
                "--entrypoint=amtool",
                "prom/alertmanager:v0.28.1",
                "template",
                "render",
                "--template.glob=/test/base.tmpl",
                "--template.data=/test/data.json",
                "--template.text=" + "\n".join([link, *fields]),
            ],
            text=True,
        ).strip()
        target, color, title, text = rendered.splitlines()
        if status == "resolved":
            assert color == "#808080"
            assert title == f"Alert cleared · {incident} on base, rpc.example:8545 · rpc-xray-api/prod"
            assert "Fired for 10m0s" in text and "Missing traffic or metrics" in text
            recent = re.search(r"<([^|]+)\|Check successful calls in the last 5 minutes>", text)
            assert recent, text
            current = urlsplit(recent[1])
            assert current.scheme == "https" and current.netloc == "monitor.example"
            assert current.path == "/grafana/d/rpc-xray/rpc-performance"
            assert parse_qs(current.query) == {
                "var-job": [labels["job"]],
                "var-network": [labels["chain"]],
                "var-provider": [labels["provider"]],
                "from": ["now-5m"],
                "to": ["now"],
            }
            assert "Cleared at 00:20:00 UTC" in text
            assert "History and charts end at clearance" in text
            chart_start = str(int(end) - 15 * 60 * 1000)
        else:
            assert color == "danger" and title == f"RPC incident: {incident} · rpc-xray-api/prod"
            assert text.startswith("Check traffic ")
            chart_start = "now-15m"
        links = re.findall(r"<([^|]+)\|([^>]+)>", text)
        expected = [("Check " + signal, {
            "request failure rate": "HTTP errors, rate limits and connection failures",
            "JSON-RPC error rate": "JSON-RPC errors",
        }.get(signal, signal))]
        if alert == "RpcXrayHttpErrors":
            expected.append(("HTTP error codes", "HTTP errors by code"))
        assert len(links) == len(expected) + (status == "resolved"), text
        if status == "resolved":
            assert links[-1][0] == recent[1]
        for (href, caption), (label, prefix) in zip(links, expected):
            assert caption == label
            panel = next(
                p for p in dashboard["panels"]
                if p["type"] in ("timeseries", "piechart") and p["title"].split(" · ")[0].lower() == prefix.lower()
            )
            chart = urlsplit(href)
            assert chart.scheme == "https" and chart.netloc == "monitor.example"
            assert chart.path == f"/grafana/d/{dashboard['uid']}/errors-and-incidents"
            assert parse_qs(chart.query) == {
                "viewPanel": [str(panel["id"])],
                "var-job": [labels["job"]],
                "var-network": [labels["chain"]],
                "var-provider": [labels["provider"]],
                "from": [chart_start],
                "to": [end],
            }
        url = urlsplit(target)
        assert url.scheme == "https" and url.netloc == "monitor.example", rendered
        assert (
            url.path == f"/grafana/d/{dashboard['uid']}/errors-and-incidents"
        ), rendered
        assert parse_qs(url.query) == {
            "viewPanel": [str(history["id"])],
            "var-job": [labels["job"]],
            "var-network": [labels["chain"]],
            "var-provider": [labels["provider"]],
            "from": ["1735689600371"],
            "to": [end],
        }, rendered
