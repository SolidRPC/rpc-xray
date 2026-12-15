import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";
import { configure, serveMetrics, xray } from "../src/index.js";

const host = "127.0.0.1";

test("serveMetrics handles synchronous listen errors and uses the default logger", async (t) => {
  const info = t.mock.method(console, "info", () => {});
  await serveMetrics({ port: -1 });
  assert.equal(info.mock.callCount(), 1);
  assert.deepEqual(info.mock.calls[0]?.arguments, [
    "rpc-xray: metrics server failed on 0.0.0.0:-1: ERR_SOCKET_BAD_PORT",
  ]);
});

test("serveMetrics reports an occupied port before resolving", async (t) => {
  const busy = createServer();
  await new Promise<void>((resolve) => busy.listen(0, host, resolve));
  t.after(() => {
    busy.close();
    configure({ logger: console.info });
  });
  const { port } = busy.address() as AddressInfo;
  const lines: string[] = [];
  xray(fetch, { logger: (line) => lines.push(line) });
  await serveMetrics({ host, port });
  assert.deepEqual(lines, [`rpc-xray: metrics server failed on ${host}:${port}: EADDRINUSE`]);
  configure({
    logger: () => {
      throw new Error("logger failure");
    },
  });
  await assert.doesNotReject(serveMetrics({ host, port }));
});

test("serveMetrics reports a single line when a listen failure has no code", async (t) => {
  const http = await import("node:http");
  const lines: string[] = [];
  configure({ logger: (line) => lines.push(line) });
  t.after(() => configure({ logger: console.info }));
  let failure: unknown = new Error("could not bind\r\naddress unavailable");
  t.mock.method(http.Server.prototype, "listen", () => {
    throw failure;
  });
  await serveMetrics({ host });
  failure = "listener unavailable";
  await serveMetrics({ host });
  assert.deepEqual(lines, [
    "rpc-xray: metrics server failed on 127.0.0.1:9464: could not bind address unavailable",
    "rpc-xray: metrics server failed on 127.0.0.1:9464: listener unavailable",
  ]);
});

test("serveMetrics resolves once the server is listening", async (t) => {
  const http = await import("node:http");
  const original = http.Server.prototype.listen;
  let listening = false;
  let server: ReturnType<typeof createServer> | undefined;
  t.mock.method(
    http.Server.prototype,
    "listen",
    function (this: ReturnType<typeof createServer>, ...args: unknown[]) {
      server = this;
      this.once("listening", () => {
        listening = true;
      });
      return Reflect.apply(original, this, args);
    },
  );
  t.after(() => {
    server?.close();
  });
  await serveMetrics({ host, port: 0 });
  assert.equal(listening, true);
  assert.equal(server?.listening, true);
  const { port } = server?.address() as AddressInfo;
  const response = await fetch(`http://${host}:${port}/metrics`);
  assert.equal(response.status, 200);
  assert.match(await response.text(), /rpc_xray_info/);
});
