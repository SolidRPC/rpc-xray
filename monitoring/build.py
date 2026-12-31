from pathlib import Path
from textwrap import indent

folder = Path(__file__).resolve().parent
root = folder.parent
labels = (folder / "provider-labels.yml").read_text()
operator = (
    labels.replace("metric_relabel_configs:", "metricRelabelings:")
    .replace("source_labels:", "sourceLabels:")
    .replace("target_label:", "targetLabel:")
)


def render(config, rules):
    source = config.read_text()
    start = rules.splitlines()[0] + "\n"
    if start in source:
        before, after = source.split(start, 1)
        indentation = len(start) - len(start.lstrip())
        if any(line.strip() and not line.startswith(" " * (indentation + 1))
               for line in after.splitlines()):
            raise ValueError(f"{config} has additional scrape options after the generated rules")
        source = before
    config.write_text(source + rules)


for config in [
    folder / "prometheus.yml",
    root / "stack/prometheus.yml",
    *sorted(root.glob("examples/*/prometheus.yml")),
]:
    render(config, indent(labels, "    "))

for kind in ["pod", "service"]:
    render(folder / f"{kind}monitor.yaml", indent(operator, "      "))
