# Contributing to rpc-xray

Run these commands from the repository root. Use Node.js 20 or later, Python 3.10 or later, Go 1.23 or later, stable Rust with rustfmt and Clippy, and Prometheus 3.16.0 tools. The Slack link test uses Docker. Keep credentials out of fixtures and use local RPC servers for failure tests.

## Shared contract

Edit `spec/contract.json` and `spec/vectors.json` as needed. Add a shared case for any classification change and run all four suites. Commit the generated copies with their sources.

```sh
python3 scripts/generate-contract.py
```

## SDK tests

```sh
(cd js && npm ci && npm run check)

python3 -m venv .venv
. .venv/bin/activate
python -m pip install './python[test]'
python -m pytest python/tests -q

(cd go && go test -race ./... && go vet ./...)

(cd rust && cargo fmt --check &&
  cargo test --locked --all-features &&
  cargo test --locked --no-default-features &&
  cargo test --locked --no-default-features --features alloy &&
  cargo clippy --locked --all-targets --all-features -- -D warnings)
```

## Rules and dashboards

Edit provider label rules in `monitoring/provider-labels.yml`. Regenerate the scrape jobs and Operator monitors with `python3 monitoring/build.py`. The provider test runs a local Prometheus server on a temporary port.

```sh
sh alerts/build.sh
python3 monitoring/build.py
python3 dashboards/build.py
promtool check rules alerts/rpc-xray.rules.yml
promtool test rules alerts/tests/rules_test.yml alerts/tests/healthy_test.yml alerts/tests/offer_test.yml
python3 dashboards/test_queries.py > /tmp/dashboard-tests.json
promtool test rules /tmp/dashboard-tests.json
python3 alerts/tests/test_history_links.py
sh monitoring/test-config.sh
python3 monitoring/test-providers.py
git diff --check
```

Review generated changes before committing. Describe the affected integrations, test results and upgrade steps in your pull request. See the [local packaging guide](docs/guide.md#development-and-release-testing) and [release instructions](RELEASING.md).

Regenerate both hero files with `python3 assets/build_hero.py --chrome /path/to/chrome`. Without `--chrome` the script writes only the SVG.
