import json
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parents[2]
dashboard = json.loads((root / "dashboards/rpc-xray-errors.json").read_text())
history = next(p for p in dashboard["panels"] if p["title"] == "Incident history")


def title_link(config):
    return re.search(r"(?m)^ +title_link: '(.+)'$", config.read_text())[1]


link = title_link(root / "stack/alertmanager.yml")
assert link.replace(
    '{{ template "xray.grafana" . }}', "http://localhost:3000"
) == title_link(root / "alerts/alertmanager.yml")

with tempfile.TemporaryDirectory() as directory:
    folder = Path(directory)
    (folder / "base.tmpl").write_text(
        '{{ define "xray.grafana" }}https://monitor.example/grafana{{ end }}'
    )
    for status, end in [("firing", "now"), ("resolved", "1735690920000")]:
        labels = {"chain": "base", "provider": "rpc.example:8545"}
        data = {
            "status": status,
            "commonLabels": labels,
            "alerts": [
                {
                    "startsAt": "2025-01-01T00:10:00Z",
                    "endsAt": "2025-01-01T00:20:00Z",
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
                "--template.text=" + link,
            ],
            text=True,
        ).strip()
        url = urlsplit(rendered)
        assert url.scheme == "https" and url.netloc == "monitor.example", rendered
        assert (
            url.path == f"/grafana/d/{dashboard['uid']}/errors-and-incidents"
        ), rendered
        assert parse_qs(url.query) == {
            "viewPanel": [str(history["id"])],
            "var-network": [labels["chain"]],
            "var-provider": [labels["provider"]],
            "from": ["1735689600000"],
            "to": [end],
        }, rendered
