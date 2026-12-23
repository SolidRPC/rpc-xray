import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { after, before, test } from "node:test";
import { FetchRequest, JsonRpcProvider } from "ethers";
import { createPublicClient, http } from "viem";
import { classifyFailure, classifyResponse, parseRequest, passiveHead } from "../src/classify.js";
import { Xray, xray, xrayEthers, metrics, type FetchLike } from "../src/index.js";

interface Vector {
  name: string;
  request: string;
  status?: number;
  response?: string | null;
  failure?: "cancelled" | "timeout" | "network";
  expected: { method: string; outcome: string }[];
}

const vectors = JSON.parse(
  readFileSync(new URL("../../spec/vectors.json", import.meta.url), "utf8"),
) as Vector[];

interface Mock {
  server: Server;
  url: string;
  head: number;
  chainId: number;
}

async function startMock(chainId: number, head: number): Promise<Mock> {
  const mock: Mock = { server: createServer(), url: "", head, chainId };
  mock.server.on("request", (request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => {
      const path = request.url ?? "/";
      const text = Buffer.concat(chunks).toString("utf8");
      if (path.startsWith("/status/")) {
        response.statusCode = Number(path.slice(8));
        response.end("nope");
        return;
      }
      if (path === "/big") {
        response.setHeader("content-type", "application/json");
        response.end(JSON.stringify({ jsonrpc: "2.0", id: 1, result: "x".repeat(4096) }));
        return;
      }
      if (path === "/no-headers") return;
      if (path === "/stalled-body") {
        response.writeHead(200, { "content-type": "application/json" });
        response.write("{");
        return;
      }
      if (path === "/reset") {
        request.socket.destroy();
        return;
      }
      if (path === "/slow") {
        setTimeout(() => response.end('{"jsonrpc":"2.0","id":1,"result":"0x1"}'), 1100);
        return;
      }
      const answer = (call: { id: unknown; method: string }) => {
        if (call.method === "eth_chainId") {
          return { jsonrpc: "2.0", id: call.id, result: `0x${mock.chainId.toString(16)}` };
        }
        if (call.method === "eth_blockNumber") {
          return { jsonrpc: "2.0", id: call.id, result: `0x${mock.head.toString(16)}` };
        }
        if (call.method === "eth_call") {
          return { jsonrpc: "2.0", id: call.id, error: { code: 3, message: "execution reverted" } };
        }
        if (call.method === "eth_getBalance") {
          return {
            jsonrpc: "2.0",
            id: call.id,
            error: { code: -32000, message: "header not found" },
          };
        }
        return { jsonrpc: "2.0", id: call.id, result: "0x0" };
      };
      const parsed = JSON.parse(text) as
        { id: unknown; method: string } | { id: unknown; method: string }[];
      response.setHeader("content-type", "application/json");
      response.end(JSON.stringify(Array.isArray(parsed) ? parsed.map(answer) : answer(parsed)));
    });
  });
  await new Promise<void>((resolve) => mock.server.listen(0, "127.0.0.1", resolve));
  mock.url = `http://127.0.0.1:${(mock.server.address() as AddressInfo).port}`;
  return mock;
}

function rpc(method: string, id = 1): RequestInit {
  return {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id, method, params: [] }),
  };
}

async function until(read: () => string, pattern: RegExp): Promise<string> {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    const text = read();
    if (pattern.test(text)) return text;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.fail(`metrics never matched ${String(pattern)}:\n${read()}`);
}

let mock: Mock;
let lagging: Mock;

before(async () => {
  mock = await startMock(1, 100);
  lagging = await startMock(1, 90);
});

after(() => {
  mock.server.close();
  lagging.server.close();
  mock.server.closeAllConnections();
  lagging.server.closeAllConnections();
});

for (const vector of vectors) {
  test(`vector: ${vector.name}`, () => {
    const request = parseRequest(vector.request);
    if (!request) {
      assert.deepEqual(vector.expected, []);
      return;
    }
    const entries = vector.failure
      ? classifyFailure(request, vector.failure)
      : classifyResponse(request, vector.status ?? 200, vector.response ?? undefined);
    assert.deepEqual(entries, vector.expected);
    if (vector.status === 200 && entries.every((e) => e.outcome === "rpc_error"))
      assert.equal(passiveHead(request, vector.response ?? undefined), undefined);
  });
}

for (const chain of ["ethereum", undefined]) {
  test("passive traffic with " + (chain ?? "automatic discovery"), async () => {
    const telemetry = new Xray({ probeIntervalSeconds: 0 });
    const methods: string[] = [];
    const send = telemetry.wrap(
      async (_url: string, init?: RequestInit) => {
        const { id, method } = JSON.parse(String(init?.body));
        methods.push(method);
        return Response.json({ jsonrpc: "2.0", id, result: "0x1" });
      },
      chain ? { chain } : undefined,
    );
    try {
      await send("http://rpc.example", rpc("eth_getBalance"));
      const text = await until(
        () => telemetry.metrics(),
        /rpc_xray_requests_total\{chain="ethereum",[^}]*outcome="ok"\} 1/,
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
      assert.deepEqual(methods, chain ? ["eth_getBalance"] : ["eth_getBalance", "eth_chainId"]);
      assert.doesNotMatch(text, /rpc_xray_probe_requests_total\{/);
    } finally {
      telemetry.close();
    }
  });
}

test("explicit networks stay separate when wrappers share a URL", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  try {
    for (const chain of ["ethereum", "base"]) {
      await (await instance.wrap(fetch, { chain })(mock.url, rpc("eth_blockNumber"))).text();
      const text = await until(
        () => instance.metrics(),
        new RegExp('rpc_xray_head_block\\{chain="' + chain + '"'),
      );
      assert.match(
        text,
        new RegExp('rpc_xray_requests_total\\{chain="' + chain + '",[^}]+outcome="ok"\\} 1'),
      );
    }
  } finally {
    instance.close();
  }
});

test("returns the same promise and an untouched body", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  let inner: Promise<Response> | undefined;
  const base = (input: string, init?: RequestInit) => {
    inner = fetch(input, init);
    return inner;
  };
  const wrapped = instance.wrap(base);
  const promise = wrapped(mock.url, rpc("eth_gasPrice"));
  assert.equal(promise, inner);
  const response = await promise;
  assert.equal(await response.text(), '{"jsonrpc":"2.0","id":1,"result":"0x0"}');
  const text = await until(() => instance.metrics(), /rpc_xray_requests_total\{/);
  assert.match(
    text,
    /rpc_xray_requests_total\{chain="ethereum",provider="127\.0\.0\.1:\d+",method="eth_gasPrice",outcome="ok"\} 1/,
  );
  assert.match(text, /rpc_xray_response_bytes_total\{[^}]+\} 39\n/);
  assert.match(text, /rpc_xray_sized_responses_total\{[^}]+\} 1\n/);
  assert.match(text, /rpc_xray_request_duration_seconds_count\{[^}]*method="eth_gasPrice"\} 1/);
  instance.close();
});

test("classifies live outcomes and batches", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const wrapped = instance.wrap(fetch, { chain: "base" });
  await (await wrapped(mock.url, rpc("eth_call"))).text();
  await (await wrapped(mock.url, rpc("eth_getBalance"))).text();
  await (await wrapped(`${mock.url}/status/429`, rpc("eth_getLogs"))).text();
  await (await wrapped(`${mock.url}/status/502`, rpc("eth_getLogs"))).text();
  const batch = [
    { jsonrpc: "2.0", id: 1, method: "eth_blockNumber" },
    { jsonrpc: "2.0", id: 2, method: "eth_call" },
  ];
  await (await wrapped(mock.url, { method: "POST", body: JSON.stringify(batch) })).json();
  const text = await until(() => instance.metrics(), /method="batch"/);
  for (const [status, count] of [
    [200, 3],
    [429, 1],
    [502, 1],
  ]) {
    assert.match(
      text,
      new RegExp(`rpc_xray_http_responses_total\\{[^}]*status_code="${status}"\\} ${count}\\n`),
    );
  }
  assert.match(text, /chain="base",[^}]*method="eth_call",outcome="caller_error"\} 2/);
  assert.match(text, /method="eth_getBalance",outcome="rpc_error"\} 1/);
  assert.match(text, /method="eth_getLogs",outcome="rate_limited"\} 1/);
  assert.match(text, /method="eth_getLogs",outcome="http_error"\} 1/);
  assert.match(text, /method="eth_blockNumber",outcome="ok"\} 1/);
  instance.close();
});

test("a rejected request reaches the caller unchanged", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const failure = new TypeError("fetch failed");
  const wrapped = instance.wrap<FetchLike>(() => Promise.reject(failure), { chain: "ethereum" });
  await assert.rejects(
    wrapped("http://rpc.invalid/", rpc("eth_call")),
    (error) => error === failure,
  );
  const text = await until(() => instance.metrics(), /outcome="network"/);
  assert.match(text, /provider="rpc\.invalid",method="eth_call",outcome="network"\} 1/);
  assert.doesNotMatch(text, /rpc_xray_http_responses_total/);
  const cancellation = Object.assign(new Error("aborted"), { name: "AbortError" });
  const aborted = instance.wrap<FetchLike>(() => Promise.reject(cancellation), {
    chain: "ethereum",
  });
  await assert.rejects(aborted("http://rpc.invalid/", rpc("eth_call")));
  await until(() => instance.metrics(), /outcome="timeout"\} 1/);
  instance.close();
});

test("internal failures never reach the caller", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const broken = {
    status: 200,
    get headers(): Headers {
      throw new Error("boom");
    },
    clone(): Response {
      throw new Error("boom");
    },
  } as unknown as Response;
  const wrapped = instance.wrap<FetchLike>(() => Promise.resolve(broken), { chain: "ethereum" });
  assert.equal(await wrapped("http://rpc.invalid/", rpc("eth_call")), broken);
  assert.equal(await wrapped("not a url", rpc("eth_call")), broken);
  assert.equal(await wrapped("http://rpc.invalid/", { method: "POST", body: "{" }), broken);
  const sync = instance.wrap<FetchLike>(() => {
    throw new RangeError("sync");
  });
  assert.throws(() => sync("http://rpc.invalid/", rpc("eth_call")), RangeError);
  instance.close();
});

test("non JSON-RPC traffic is not recorded", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const wrapped = instance.wrap(fetch, { chain: "ethereum" });
  await (await wrapped(`${mock.url}/status/200`)).text();
  await (await wrapped(`${mock.url}/status/200`, { method: "POST", body: '{"query":"x"}' })).text();
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.doesNotMatch(instance.metrics(), /rpc_xray_requests_total\{/);
  instance.close();
});

test("an oversized body is delivered whole and marked unverified", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0, maxBodyBytes: 512 });
  const wrapped = instance.wrap(fetch, { chain: "ethereum" });
  const response = await wrapped(`${mock.url}/big`, rpc("eth_getLogs"));
  const payload = (await response.json()) as { result: string };
  assert.equal(payload.result.length, 4096);
  await until(() => instance.metrics(), /method="eth_getLogs",outcome="unverified"\} 1/);
  instance.close();
});

test("slow requests add to the slow seconds counter", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const wrapped = instance.wrap(fetch, { chain: "ethereum" });
  await (await wrapped(`${mock.url}/slow`, rpc("eth_call"))).text();
  const text = await until(() => instance.metrics(), /rpc_xray_slow_seconds_total\{/);
  const value = Number(/rpc_xray_slow_seconds_total\{[^}]*\} (\S+)/.exec(text)?.[1]);
  assert.ok(value > 0 && value < 1, `slow seconds ${value}`);
  instance.close();
});

test("the configured head probe reports head, age and lag", async () => {
  const instance = new Xray({ probeIntervalSeconds: 1 });
  const wrapped = instance.wrap(fetch);
  await (await wrapped(mock.url, rpc("eth_gasPrice"))).text();
  await (await wrapped(lagging.url, rpc("eth_gasPrice"))).text();
  const text = await until(() => instance.metrics(), /rpc_xray_head_lag_blocks\{[^}]*\} 10/);
  assert.match(text, /rpc_xray_head_block\{chain="ethereum",[^}]*\} 100/);
  assert.match(text, /rpc_xray_head_block\{chain="ethereum",[^}]*\} 90/);
  assert.match(text, /rpc_xray_head_lag_blocks\{[^}]*\} 0/);
  assert.match(text, /rpc_xray_probe_requests_total\{[^}]*result="ok"\} \d+/);
  assert.ok(
    text.includes("# HELP rpc_xray_head_age_seconds Seconds since the first observed head"),
  );
  assert.match(text, /rpc_xray_head_age_seconds\{/);
  assert.doesNotMatch(text, /method="eth_blockNumber"/);
  mock.head = 85;
  try {
    await until(() => instance.metrics(), /rpc_xray_head_lag_blocks\{[^}]*\} 5\n/);
  } finally {
    mock.head = 100;
    instance.close();
  }
});

test("works as a viem transport", async () => {
  const client = createPublicClient({
    transport: http(mock.url, { fetchFn: xray(fetch, { probeIntervalSeconds: 0 }) }),
  });
  assert.equal(await client.getBlockNumber(), 100n);
  await until(metrics, /method="eth_blockNumber",outcome="ok"\} 1/);
});

test("viem HTTP deadlines count as timeouts before headers and during a body read", async () => {
  for (const phase of ["no-headers", "stalled-body"]) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const client = createPublicClient({
      cacheTime: 0,
      transport: http(`${mock.url}/${phase}`, {
        fetchFn: x.wrap(fetch, { chain: "ethereum" }),
        retryCount: 0,
        timeout: 300,
      }),
    });
    await assert.rejects(client.getBlockNumber(), { name: "TimeoutError" });
    const text = await until(() => x.metrics(), /rpc_xray_requests_total\{/);
    assert.match(text, /outcome="timeout"\} 1/);
    assert.doesNotMatch(text, /outcome="cancelled"/);
    assert.match(text, /rpc_xray_request_duration_seconds_count\{[^}]+\} 1/);
    assert.equal(text.includes('status_code="200"'), phase === "stalled-body");
    x.close();
  }
});

test("aborting in finally cannot hide a connection reset", async () => {
  for (const asRequest of [false, true]) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const send = x.wrap(fetch, { chain: "ethereum" });
    const controller = new AbortController();
    const init = { ...rpc("eth_call"), signal: controller.signal };
    const url = `${mock.url}/reset`;
    await assert.rejects(async () => {
      try {
        await (asRequest ? send(new Request(url, init)) : send(url, init));
      } finally {
        controller.abort();
      }
    }, TypeError);
    const text = await until(() => x.metrics(), /rpc_xray_requests_total\{/);
    assert.match(text, /outcome="network"\} 1/);
    assert.match(text, /rpc_xray_request_duration_seconds_count\{[^}]+\} 1/);
    assert.doesNotMatch(text, /outcome="cancelled"|outcome="timeout"/);
    x.close();
  }
});

test("an unrelated abort cannot reclassify a failed response stream", async () => {
  const x = new Xray({ probeIntervalSeconds: 0 });
  const controller = new AbortController();
  const failure = new TypeError("connection reset");
  const send = x.wrap<FetchLike>(
    async () =>
      new Response(
        new ReadableStream({
          start(stream) {
            controller.signal.addEventListener("abort", () => stream.error(failure));
          },
        }),
      ),
    { chain: "ethereum" },
  );
  const response = await send(mock.url, { ...rpc("eth_call"), signal: controller.signal });
  const body = response.text();
  controller.abort(new Error("cleanup"));
  await assert.rejects(body, (e) => e === failure);
  const text = await until(() => x.metrics(), /rpc_xray_requests_total\{/);
  assert.match(text, /outcome="network"\} 1/);
  assert.match(text, /status_code="200"\} 1/);
  x.close();
});

test("works as an ethers transport", async () => {
  const request = new FetchRequest(mock.url);
  request.getUrlFunc = xrayEthers({ probeIntervalSeconds: 0 });
  const provider = new JsonRpcProvider(request, 1, { staticNetwork: true, batchMaxCount: 1 });
  assert.equal(await provider.getBlockNumber(), 100);
  await until(metrics, /method="eth_blockNumber",outcome="ok"\} 2/);
  provider.destroy();
});

test(
  "the exposition passes promtool",
  { skip: spawnSync("promtool", ["--version"]).error !== undefined },
  async () => {
    const instance = new Xray({ probeIntervalSeconds: 1, valuePerRequest: 0.002 });
    const wrapped = instance.wrap(fetch);
    await (await wrapped(mock.url, rpc("eth_call"))).text();
    const text = await until(() => instance.metrics(), /rpc_xray_head_block\{/);
    execFileSync("promtool", ["check", "metrics"], {
      input: text,
      stdio: ["pipe", "pipe", "pipe"],
    });
    instance.close();
  },
);

test("passive head uses only a matching latest block without extra calls", async (t) => {
  const telemetry = new Xray({ probeIntervalSeconds: 0 });
  let calls = 0;
  const send = telemetry.wrap(
    async (_url: string, _init?: RequestInit) => {
      calls++;
      return new Response(
        JSON.stringify([
          { jsonrpc: "2.0", id: 2, result: { number: "0xffff" } },
          { jsonrpc: "2.0", id: 1, result: { number: "0x29" } },
          { id: 3, result: { number: "wrong" } },
          { id: 9, result: { number: "0xff" } },
        ]),
      );
    },
    { chain: "ethereum" },
  );
  try {
    const body = JSON.stringify(
      ["latest", "safe", "latest"].map((tag, i) => ({
        method: "eth_getBlockByNumber",
        params: [tag, false],
        id: i + 1,
      })),
    );
    await send("http://rpc.example", { method: "POST", body });
    const text = await until(() => telemetry.metrics(), /rpc_xray_head_block\{[^}]+\} 41/);
    const expired = Date.now() + 121_000;
    t.mock.method(Date, "now", () => expired);
    assert.doesNotMatch(telemetry.metrics(), /rpc_xray_head_block\{/);
    assert.equal(calls, 1);
    assert.doesNotMatch(text, /rpc_xray_probe_requests_total\{/);
  } finally {
    telemetry.close();
  }
});

test("measures an unsized HTTP error without treating its payload as a head", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const body = '{"jsonrpc":"2.0","id":1,"result":"0x10"}';
  const wrapped = instance.wrap(
    async (_url: string, _init?: RequestInit) => new Response(body, { status: 429 }),
    { chain: "base" },
  );
  const response = await wrapped(mock.url, rpc("eth_blockNumber"));
  assert.equal(await response.text(), body);
  const metrics = await until(() => instance.metrics(), /rpc_xray_requests_total\{/);
  assert.match(metrics, /outcome="rate_limited"\} 1/);
  assert.ok(
    metrics
      .split("\n")
      .some(
        (line) =>
          line.startsWith("rpc_xray_response_bytes_total{") && line.endsWith(" " + body.length),
      ),
  );
  assert.doesNotMatch(metrics, /rpc_xray_head_block\{/);
  instance.close();
});

test("constructed Requests keep their body and record the response", async () => {
  const x = new Xray({ probeIntervalSeconds: 0 });
  const response = await x.wrap(fetch)(new Request(mock.url, rpc("eth_blockNumber")));
  assert.ok(await response.json());
  await until(() => x.metrics(), /method="eth_blockNumber",outcome="ok"/);
});

test("custom abort reasons and transport deadlines remain distinct", async () => {
  for (const [reason, outcome] of [
    [new Error("stop polling"), "cancelled"],
    [new DOMException("deadline", "TimeoutError"), "timeout"],
  ] as const) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const signal = AbortSignal.abort(reason);
    const send = x.wrap(fetch, { chain: "ethereum" });
    await assert.rejects(send(mock.url, { ...rpc("eth_call"), signal }), (e) => e === reason);
    const text = await until(() => x.metrics(), new RegExp('outcome="' + outcome + '"'));
    assert.equal(text.includes("rpc_xray_request_duration_seconds_count"), outcome === "timeout");
    assert.doesNotMatch(text, /rpc_xray_http_responses_total/);
  }
});

test("ethers cancellation and timeout codes preserve the original error", async () => {
  for (const [code, outcome] of [
    ["CANCELLED", "cancelled"],
    ["TIMEOUT", "timeout"],
  ] as const) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const error = Object.assign(new Error("request stopped"), { code });
    const request = {
      url: mock.url,
      method: "POST",
      headers: {},
      body: new TextEncoder().encode(JSON.stringify({ id: 1, method: "eth_call" })),
    };
    const pending = x.observeTransport(request, () => Promise.reject(error), { chain: "ethereum" });
    await assert.rejects(pending, (e) => e === error);
    const text = await until(() => x.metrics(), new RegExp('outcome="' + outcome + '"'));
    assert.equal(text.includes("rpc_xray_request_duration_seconds_count"), outcome === "timeout");
  }
});

test("cancelled body reads keep the status and respect HTTP error precedence", async () => {
  for (const [status, outcome] of [
    [200, "cancelled"],
    [429, "rate_limited"],
    [503, "http_error"],
  ] as const) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const controller = new AbortController();
    const response = await x.wrap<FetchLike>(
      async () =>
        new Response(
          new ReadableStream({
            start(stream) {
              controller.signal.addEventListener("abort", () =>
                stream.error(new DOMException("stop", "AbortError")),
              );
            },
          }),
          { status },
        ),
      { chain: "ethereum" },
    )(mock.url, { ...rpc("eth_call"), signal: controller.signal });
    const body = response.text();
    controller.abort(new Error("stop polling"));
    await assert.rejects(body);
    const text = await until(() => x.metrics(), new RegExp('outcome="' + outcome + '"'));
    assert.ok(text.includes('status_code="' + status + '"} 1'));
    assert.doesNotMatch(text, /outcome="timeout"|rpc_xray_sized_responses_total/);
    assert.equal(text.includes("rpc_xray_request_duration_seconds_count"), status !== 200);
  }
});

test("a timeout during the response body retains the HTTP status", async () => {
  const x = new Xray({ probeIntervalSeconds: 0 });
  const response = await x.wrap(
    async (_url: string, _init: RequestInit) =>
      new Response(
        new ReadableStream({
          start(controller) {
            setTimeout(() => controller.error(new DOMException("late", "TimeoutError")), 20);
          },
        }),
      ),
    { chain: "ethereum" },
  )("https://rpc.example", rpc("eth_call"));
  await assert.rejects(response.text());
  await until(() => x.metrics(), /outcome="timeout"/);
  assert.match(x.metrics(), /status_code="200"/);
});

test("ethers honors request timeouts and preserves POST on redirects", async () => {
  const methods: string[] = [];
  const server = createServer((req, res) => {
    if (req.url === "/slow") return;
    if (req.url === "/redirect") {
      res.writeHead(302, { location: base + "/target" });
      res.end();
      return;
    }
    methods.push(req.method ?? "");
    res.end("{}");
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + (server.address() as AddressInfo).port;
  try {
    for (const path of ["/redirect", "/slow"]) {
      const request = new FetchRequest(base + path);
      request.body = String(rpc("eth_call").body);
      request.timeout = path === "/slow" ? 120 : 2000;
      request.getUrlFunc = xrayEthers({ chain: "ethereum", probeIntervalSeconds: 0 });
      if (path === "/slow") await assert.rejects(request.send(), { code: "TIMEOUT" });
      else await request.send();
    }
    assert.deepEqual(methods, ["POST"]);
    const matching = metrics()
      .split("\n")
      .filter((line) => line.includes(new URL(base).host))
      .join("\n");
    assert.match(matching, /status_code="302"/);
    assert.match(matching, /outcome="timeout"/);
    assert.doesNotMatch(matching, /outcome="rpc_error"/);
  } finally {
    server.closeAllConnections();
    server.close();
  }
});

test("gzip size uses decoded bytes with and without a declared length", async () => {
  const { gzipSync } = await import("node:zlib");
  const body = JSON.stringify({ jsonrpc: "2.0", id: 1, result: "a".repeat(300) });
  const wire = gzipSync(body);
  const server = createServer((req, res) => {
    res.setHeader("content-encoding", "gzip");
    if (req.url === "/length") res.setHeader("content-length", wire.length);
    else res.setHeader("transfer-encoding", "chunked");
    res.end(wire);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const instance = new Xray({ probeIntervalSeconds: 0 });
  try {
    const wrapped = instance.wrap(fetch, { chain: "ethereum" });
    for (const route of ["length", "chunked"]) {
      const response = await wrapped(
        `http://127.0.0.1:${(server.address() as AddressInfo).port}/${route}`,
        rpc("eth_call"),
      );
      assert.equal(await response.text(), body);
    }
    const m = await until(() => instance.metrics(), /rpc_xray_sized_responses_total\{[^}]+\} 2/);
    assert.match(
      m,
      new RegExp("rpc_xray_response_bytes_total[{][^}]+[}] " + 2 * Buffer.byteLength(body) + "\\n"),
    );
  } finally {
    instance.close();
    server.close();
  }
});

test("unknown content encoding keeps HTTP status and leaves the outcome unverified", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const wrapped = instance.wrap(
    async (_input: string, _init: RequestInit) =>
      new Response("opaque", { headers: { "content-encoding": "custom" } }),
    { chain: "ethereum" },
  );
  assert.equal(await (await wrapped("https://fixture.example", rpc("eth_call"))).text(), "opaque");
  const m = await until(() => instance.metrics(), /outcome="unverified"/);
  assert.match(m, /status_code="200"/);
  assert.doesNotMatch(m, /rpc_xray_sized_responses_total[{]/);
  instance.close();
});

test("invalid UTF-8 cannot match a replacement character or advance the head", async () => {
  const body = JSON.stringify({ jsonrpc: "2.0", method: "eth_blockNumber", params: [], id: "�" });
  for (const [bytes, status, outcome] of [
    [[255], 200, "rpc_error"],
    [[255], 429, "rate_limited"],
    [[239, 191, 189], 200, "ok"],
  ] as const) {
    const chunks = [
      Buffer.from('{"jsonrpc":"2.0","id":"'),
      ...bytes.map((b) => Uint8Array.of(b)),
      Buffer.from('","result":"0xff"}'),
    ];
    const telemetry = new Xray({ probeIntervalSeconds: 0 });
    const send = telemetry.wrap(
      async (_url: string, _init?: RequestInit) =>
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              for (const chunk of chunks) controller.enqueue(chunk);
              controller.close();
            },
          }),
          { status },
        ),
      { chain: "ethereum" },
    );
    const response = await send("http://rpc.example", { method: "POST", body });
    const original = Buffer.concat(chunks);
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), original);
    const metrics = await until(() => telemetry.metrics(), new RegExp('outcome="' + outcome + '"'));
    assert.match(
      metrics,
      new RegExp("rpc_xray_response_bytes_total\\{[^}]+\\} " + original.length),
    );
    assert.equal(metrics.includes("rpc_xray_head_block{"), outcome === "ok");
    telemetry.close();
  }
});

test("probes follow credential rotation and removal on the same endpoint", async () => {
  const instance = new Xray({ probeIntervalSeconds: 1 });
  const seen: string[] = [];
  const wrapped = instance.wrap(
    async (input, init) => {
      const request = new Request(input as RequestInfo, init as RequestInit);
      const { method, id } = (await request.json()) as { method: string; id: number };
      if (method === "eth_blockNumber")
        seen.push(request.headers.get("authorization") ?? "anonymous");
      return Response.json({ jsonrpc: "2.0", id, result: "0x10" });
    },
    { chain: "ethereum" },
  );
  try {
    const url = "https://example.test";
    await wrapped(url, { ...rpc("eth_call"), headers: { authorization: "first" } });
    await until(() => seen.join(","), /first/);
    const next = new Request(url, { ...rpc("eth_call"), headers: { authorization: "second" } });
    await wrapped(next, { body: rpc("eth_call").body! });
    await until(() => seen.join(","), /second/);
    await wrapped(url, rpc("eth_call"));
    await until(() => seen.join(","), /anonymous/);
  } finally {
    instance.close();
  }
});

test("default, capped and disabled probe schedules", async (t) => {
  const timers = t.mock.method(globalThis, "setInterval");
  const x = new Xray();
  try {
    await x.wrap(fetch, { chain: "ethereum" })(mock.url, rpc("eth_call"));
    await until(() => x.metrics(), /rpc_xray_probe_requests_total\{[^}]*result="ok"/);
    assert.ok(timers.mock.calls.some((call) => call.arguments[1] === 15000));
    x.configure({ probeIntervalSeconds: 120 });
    assert.ok(timers.mock.calls.some((call) => call.arguments[1] === 60000));
    const before = timers.mock.callCount();
    x.configure({ probeIntervalSeconds: 0 });
    assert.equal(timers.mock.callCount(), before);
  } finally {
    x.close();
  }
});

test("recent heads suppress only matching probes and credentials survive filtering", async () => {
  const x = new Xray({ probeIntervalSeconds: 1 });
  const seen: string[] = [];
  const wrapped = x.wrap(
    async (input, init) => {
      const r = new Request(input as RequestInfo, init as RequestInit);
      const { id } = (await r.json()) as { id: number };
      if (id === 1) {
        seen.push(
          [
            new URL(r.url).pathname,
            r.headers.get("x-vendor-key"),
            r.headers.get("traceparent"),
            r.headers.get("x-request-id"),
          ].join("|"),
        );
      }
      return Response.json({ jsonrpc: "2.0", id, result: "0x10" });
    },
    { chain: "ethereum" },
  );
  const headers = { "X-Vendor-Key": "secret", Traceparent: "trace", "X-Request-Id": "id" };
  try {
    const active = () =>
      wrapped("https://rpc.example/active", { ...rpc("eth_blockNumber", 2), headers });
    await active();
    await wrapped("https://rpc.example/other", { ...rpc("eth_call", 2), headers });
    await new Promise((resolve) => setTimeout(resolve, 100));
    seen.length = 0;
    for (let i = 0; i < 25; i++) {
      await active();
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    assert.deepEqual(seen, ["/other|secret||"]);
    await until(() => seen.join(","), /active\|secret\|\|/);
  } finally {
    x.close();
  }
});

test("background calls use the dispatch-time header snapshot and reject redirects", async () => {
  for (const streamBody of [false, true]) {
    const x = new Xray();
    const seen: string[] = [];
    const send = x.wrap(async (input: RequestInfo | URL, init?: RequestInit) => {
      const r = new Request(input, init);
      const { method, id } = await r.json();
      if (id === 1) seen.push([method, r.headers.get("x-test"), r.redirect].join(" "));
      return Response.json({ jsonrpc: "2.0", id, result: "0x1" });
    });
    try {
      const url = "https://rpc.example";
      const headers = new Headers({ "x-test": "original" });
      const params = { ...rpc("eth_call", 2), headers };
      const request = new Request(url, params);
      const pending = streamBody ? send(request, { headers }) : send(url, params);
      headers.set("x-test", "changed");
      await pending;
      await until(() => seen.join(","), /eth_blockNumber/);
      assert.deepEqual(seen, ["eth_chainId original error", "eth_blockNumber original error"]);
    } finally {
      x.close();
    }
  }
});

test("overflow keeps each call's network without starting more discovery", async () => {
  const x = new Xray({ probeIntervalSeconds: 0 });
  let calls = 0;
  const fetcher = async (_url: string, _init: RequestInit) => {
    calls++;
    return Response.json({ jsonrpc: "2.0", id: 1, result: "0x1" });
  };
  const full = x.wrap(fetcher, { chain: "ethereum" });
  for (let i = 0; i < 32; i++) await full("https://rpc.example/" + i, rpc("eth_call"));
  for (const chain of ["base", "polygon", undefined]) {
    await x.wrap(fetcher, chain ? { chain } : {})("https://rpc.example/extra", rpc("eth_call"));
  }
  for (const chain of ["base", "polygon", "unknown"]) {
    await until(
      () => x.metrics(),
      new RegExp(
        'rpc_xray_requests_total\\{chain="' +
          chain +
          '",provider="other",method="eth_call",outcome="ok"\\} 1',
      ),
    );
  }
  await x.wrap(fetcher, { chain: "base" })("https://rpc.example/extra", rpc("eth_blockNumber"));
  const text = await until(
    () => x.metrics(),
    /provider="other",method="eth_blockNumber",outcome="ok"/,
  );
  assert.doesNotMatch(text, /rpc_xray_head_.*\{[^}]*provider="other"/);
  assert.equal(calls, 36);
  x.close();
});

test("returning to a previous head height leaves the last advance unchanged", async (t) => {
  const x = new Xray({ probeIntervalSeconds: 0 });
  let now = 10_000;
  t.mock.method(Date, "now", () => now);
  let head = 101;
  const send = x.wrap(
    async (_url: string, _init: RequestInit) =>
      Response.json({ jsonrpc: "2.0", id: 1, result: "0x" + head.toString(16) }),
    { chain: "base" },
  );
  for (const [height, advanced] of [
    [101, 10],
    [100, 10],
    [101, 10],
    [102, 13],
  ]) {
    head = height!;
    await send("https://rpc.example", rpc("eth_blockNumber"));
    const metrics = await until(
      () => x.metrics(),
      new RegExp("rpc_xray_head_block\\{[^}]+\\} " + head + "\\n"),
    );
    assert.match(
      metrics,
      new RegExp("rpc_xray_head_last_advance_timestamp_seconds\\{[^}]+\\} " + advanced + "\\n"),
    );
    now += 1000;
  }
  x.close();
});

test("head progress after a sustained rollback", async (t) => {
  let now = 0;
  t.mock.method(Date, "now", () => now);
  const request = {
    url: "https://rpc.example",
    method: "POST",
    headers: {},
    body: Buffer.from(
      JSON.stringify({ jsonrpc: "2.0", id: 1, method: "eth_blockNumber", params: [] }),
    ),
  };
  const cases = [
    { interval: 5000, heights: Array.from({ length: 80 }, (_, i) => 900 + i), recoveryStep: 25 },
    {
      interval: 5000,
      heights: Array.from({ length: 80 }, (_, i) => 999 + (i % 2)),
      recoveryStep: Infinity,
    },
    { interval: 5000, heights: Array<number>(80).fill(900), recoveryStep: Infinity },
    {
      interval: 15000,
      heights: [999, ...Array.from({ length: 14 }, (_, i) => 900 + i)],
      recoveryStep: 10,
    },
    {
      interval: 15000,
      heights: [990, ...Array.from({ length: 14 }, (_, i) => 900 + i)],
      recoveryStep: 10,
    },
    { interval: 59990, heights: [900, 900, 901, 902], recoveryStep: 3 },
  ];
  for (const { interval, heights, recoveryStep } of cases) {
    const x = new Xray({ probeIntervalSeconds: 0 });
    const observe = (head: number) =>
      x.observeTransport(
        request,
        async () => ({
          statusCode: 200,
          headers: {},
          body: Buffer.from(
            JSON.stringify({ jsonrpc: "2.0", id: 1, result: "0x" + head.toString(16) }),
          ),
        }),
        { chain: "base" },
      );
    now = 1000000;
    await observe(1000);
    for (const [index, head] of heights.entries()) {
      now += interval;
      await observe(head);
      const advanced = index + 1 >= recoveryStep ? now / 1000 : 1000;
      assert.match(
        x.metrics(),
        new RegExp("rpc_xray_head_last_advance_timestamp_seconds\\{[^}]+\\} " + advanced + "\\n"),
      );
      assert.match(x.metrics(), new RegExp("rpc_xray_head_block\\{[^}]+\\} " + head + "\\n"));
    }
    x.close();
  }
});

test("fetch preserves a caller error and its HTTP 400 status", async () => {
  const instance = new Xray({ probeIntervalSeconds: 0 });
  const body = JSON.stringify({
    jsonrpc: "2.0",
    id: 1,
    error: { code: -32602, message: "invalid params" },
  });
  const wrapped = instance.wrap(
    async (_url: string, _init?: RequestInit) => new Response(body, { status: 400 }),
    { chain: "base" },
  );
  try {
    const response = await wrapped("https://rpc.example", rpc("eth_call"));
    assert.equal(response.status, 400);
    assert.equal(await response.text(), body);
    const text = await until(() => instance.metrics(), /outcome="caller_error"/);
    assert.match(text, /status_code="400"} 1/);
  } finally {
    instance.close();
  }
});
