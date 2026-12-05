import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { createServer } from "node:http";
import test from "node:test";
import * as esm from "@solidrpc/rpc-xray";

const commonjs = createRequire(import.meta.url)("@solidrpc/rpc-xray");

test("ES modules and CommonJS expose the same SDK and default registry", () => {
  assert.deepEqual(Object.keys(esm).sort(), Object.keys(commonjs).sort());
  for (const name of Object.keys(esm)) assert.equal(esm[name], commonjs[name]);

  commonjs.configure({ offers: false });
  assert.match(esm.metrics(), /^rpc_xray_offers_enabled 0$/m);
  esm.configure({ offers: true });
  assert.match(commonjs.metrics(), /^rpc_xray_offers_enabled 1$/m);
});

test("an inline Request remains cancellable while its response streams", async () => {
  const server = createServer((req, res) => {
    req.resume();
    res.flushHeaders();
    res.write("{");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const x = new esm.Xray({ probeIntervalSeconds: 0 });
  const controller = new AbortController();
  try {
    const response = await x.wrap(fetch, { chain: "base" })(
      new Request("http://127.0.0.1:" + server.address().port, {
        method: "POST",
        body: JSON.stringify({ id: 1, method: "eth_call" }),
        signal: controller.signal,
      }),
    );
    await new Promise((resolve) => setImmediate(resolve));
    globalThis.gc?.();
    await new Promise((resolve) => setImmediate(resolve));
    const body = response.text();
    controller.abort(new DOMException("expired", "TimeoutError"));
    const timer = setTimeout(() => server.closeAllConnections(), 2000);
    try {
      await assert.rejects(body, (error) => ["TimeoutError", "AbortError"].includes(error.name));
    } finally {
      clearTimeout(timer);
    }
  } finally {
    server.closeAllConnections();
    server.close();
  }
});
