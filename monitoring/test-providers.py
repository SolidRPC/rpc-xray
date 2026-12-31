import json
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


CASES = {
    "bsc-mainnet.core.chainstack.com": "Chainstack",
    "ethereum-mainnet.core.chainstack.com": "Chainstack",
    "polygon-mainnet.core.chainstack.com": "Chainstack",
    "chainstack.com:9443": "Chainstack",
    "rpc.solidrpc.io": "SolidRPC",
    "solidrpc.io.": "SolidRPC",
    "shared.eu-central-1.getblock.io": "GetBlock",
    "rpc.vendor.com": "vendor.com",
    "rpc.vendor.co.uk:1234": "vendor.co.uk",
    "rpc.solidrpc.io.unrelated.com": "unrelated.com",
    "notchainstack.com": "notchainstack.com",
    "geth-a.prod.svc:8545": "geth-a.prod.svc:8545",
    "geth-b.prod.svc:8545": "geth-b.prod.svc:8545",
    "archive.default.svc.cluster.local:8545": "archive.default.svc.cluster.local:8545",
    "localhost:8545": "localhost:8545",
    "127.0.0.1:8551": "127.0.0.1:8551",
    "[::1]:8552": "[::1]:8552",
    "other": "other",
}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        for host in CASES:
            self.wfile.write(
                f'rpc_xray_requests_total{{chain="base",provider="{host}",method="eth_call",outcome="ok"}} 1\n'.encode()
            )
        self.wfile.write(b'other_total{provider="rpc.solidrpc.io"} 42\n')


def check(folder, target, port, log):
    fragment = Path(__file__).with_name("prometheus.yml").read_text()
    scrape = fragment[fragment.index("scrape_configs:"):]
    config = folder / "prometheus.yml"
    config.write_text(scrape.replace("checkout:8080", target).replace("15s", "1s"))
    server = subprocess.Popen(
        ["prometheus", f"--config.file={config}", f"--storage.tsdb.path={folder / 'data'}",
         f"--web.listen-address=127.0.0.1:{port}"],
        stdout=subprocess.DEVNULL,
        stderr=log,
    )

    def query(expr):
        url = f"http://127.0.0.1:{port}/api/v1/query?" + urlencode({"query": expr})
        with urlopen(url, timeout=2) as response:
            return json.load(response)["data"]["result"]

    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError(folder.joinpath("server.log").read_text())
            try:
                if query("up == 1"):
                    break
            except URLError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError(folder.joinpath("server.log").read_text())
        rows = query("rpc_xray_requests_total")
        actual = {
            r["metric"].get("rpc_xray_host", r["metric"]["provider"]): r["metric"]["provider"]
            for r in rows
        }
        assert actual == CASES, actual
        assert query('sum(rpc_xray_requests_total{provider="Chainstack"})')[0]["value"][1] == "4"
        other = query("other_total")[0]["metric"]
        assert other["provider"] == "rpc.solidrpc.io" and "rpc_xray_host" not in other
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Fixture) as app, tempfile.TemporaryDirectory() as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        threading.Thread(target=app.serve_forever, daemon=True).start()
        try:
            with (Path(tmp) / "server.log").open("w") as log:
                check(Path(tmp), f"127.0.0.1:{app.server_port}", port, log)
        finally:
            app.shutdown()
