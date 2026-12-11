import { PROBE_DROPPED_HEADERS, PROBE_DROPPED_HEADER_PREFIXES } from "./contract.js";
import { chainLabel } from "./chains.js";
import {
  classifyFailure,
  classifyResponse,
  parseRequest,
  parseWire,
  type Entry,
  passiveHead,
  type ParsedRequest,
} from "./classify.js";
import { Registry, type GaugeSample } from "./registry.js";

export const VERSION = "0.3.0";

const MAX_ENDPOINTS = 32;
const MAX_PENDING = 2000;
const PROBE_TIMEOUT_MS = 10_000;
const DETECT_ATTEMPTS = 3;
const STALE_SECONDS = 180;
const OFFER_MONTHLY_REQUESTS = 100_000_000;
const OFFER_MIN_UPTIME_SECONDS = 24 * 3600;
const OFFER_FAILURE_RATIO = 0.01;
const FAILURES = new Set(["http_error", "rate_limited", "rpc_error", "timeout", "network"]);

export type FetchLike = (input: any, init?: any) => Promise<Response>;

export interface XrayOptions {
  maxBodyBytes?: number;
  probeIntervalSeconds?: number;
  valuePerRequest?: number;
  revenuePerHour?: number;
  offers?: boolean;
  logger?: (line: string) => void;
}

export interface WrapOptions extends XrayOptions {
  chain?: string;
}

interface Pending {
  bytes?: number | undefined;
  status: number;
  entries: Entry[];
  seconds: number;
  batch: boolean;
}

interface Endpoint {
  passiveAt?: number;
  sequence: number;
  url: string;
  provider: string;
  chain: string | undefined;
  pending: Pending[];
  head: number | undefined;
  highestHead?: number;
  rollback?: { since: number; highest: number };
  observedAt?: number;
  lastAdvance: number | undefined;
  headers: Headers | undefined;
  fetchImpl: FetchLike;
  attempts: number;
  timer: ReturnType<typeof setInterval> | undefined;
  busy: boolean;
}

interface Context {
  bytes?: number | undefined;
  endpoint: Endpoint;
  request: ParsedRequest;
}

function nowMs(): number {
  return typeof performance !== "undefined" ? performance.now() : Date.now();
}

function unref(timer: unknown): void {
  const candidate = timer as { unref?: () => void };
  if (typeof candidate.unref === "function") candidate.unref();
}

function decodeBody(bytes: ArrayBuffer | ArrayBufferView): string {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return "";
  }
}

function bodyText(body: unknown, cap: number): string | undefined {
  if (typeof body === "string") return body.length <= cap ? body : undefined;
  if (body instanceof ArrayBuffer) {
    return body.byteLength <= cap ? decodeBody(body) : undefined;
  }
  if (ArrayBuffer.isView(body)) {
    return body.byteLength <= cap ? decodeBody(body) : undefined;
  }
  return undefined;
}

async function readCapped(
  copy: Response | Request,
  cap: number,
): Promise<{ text: string; bytes: number } | undefined> {
  const stream = copy.body as ReadableStream<Uint8Array> | null;
  if (!stream) return { text: "", bytes: 0 };
  if (typeof stream.getReader !== "function") {
    const length = Number(copy.headers.get("content-length") ?? Number.NaN);
    if (!Number.isFinite(length) || length > cap) return undefined;
    const buffer = await copy.arrayBuffer();
    if (buffer.byteLength > cap) return undefined;
    return { text: decodeBody(buffer), bytes: buffer.byteLength };
  }
  const reader = stream.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let total = 0;
  let text: string | undefined = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (!done) total += value.byteLength;
    if (total > cap) {
      void reader.cancel().catch(() => undefined);
      return undefined;
    }
    if (text !== undefined) {
      try {
        text += decoder.decode(value, { stream: !done });
      } catch {
        text = undefined;
      }
    }
    if (done) return { text: text ?? "", bytes: total };
  }
}

export class Xray {
  private readonly registry = new Registry();
  private sequence = 0;
  private readonly endpoints = new Map<string, Endpoint>();
  private readonly startedAt = Date.now();
  private options: Required<Omit<XrayOptions, "valuePerRequest" | "revenuePerHour" | "logger">> &
    Pick<XrayOptions, "valuePerRequest" | "revenuePerHour" | "logger"> = {
    maxBodyBytes: 1024 * 1024,
    probeIntervalSeconds: 15,
    offers: true,
  };
  private total = 0;
  private failed = 0;
  private staleSeen = false;
  private offered = false;

  constructor(options?: XrayOptions) {
    this.configure(options);
  }

  configure(options?: XrayOptions): void {
    if (!options) return;
    if (options.probeIntervalSeconds !== undefined) {
      const seconds = options.probeIntervalSeconds;
      if (!Number.isFinite(seconds) || seconds < 0) throw new RangeError("Invalid probe interval");
      const interval = Math.min(60, Math.ceil(seconds));
      if (interval !== this.options.probeIntervalSeconds) {
        this.options.probeIntervalSeconds = interval;
        for (const endpoint of this.endpoints.values()) {
          if (endpoint.timer) clearInterval(endpoint.timer);
          endpoint.timer = undefined;
          this.schedule(endpoint);
        }
      }
    }
    for (const key of [
      "maxBodyBytes",
      "valuePerRequest",
      "revenuePerHour",
      "offers",
      "logger",
    ] as const) {
      if (options[key] !== undefined) (this.options as Record<string, unknown>)[key] = options[key];
    }
  }

  wrap<T extends FetchLike>(fetchImpl: T, options?: WrapOptions): T {
    try {
      this.configure(options);
    } catch {
      return fetchImpl;
    }
    const chain = options?.chain;
    const wrapped = (input: unknown, init?: unknown): Promise<Response> => {
      const started = nowMs();
      const sequence = ++this.sequence;
      let context: Context | undefined | Promise<Context | undefined>;
      let abortSource: Request | RequestInit | undefined;
      try {
        const options = init as RequestInit | undefined;
        const request =
          typeof Request !== "undefined" && input instanceof Request ? input : undefined;
        abortSource = options?.signal !== undefined ? options : request;
        if (
          request?.body &&
          options?.body == null &&
          (options?.method ?? request.method).toUpperCase() === "POST"
        ) {
          const headers = new Headers(options?.headers ?? request.headers);
          context = readCapped(request.clone(), this.options.maxBodyBytes)
            .then(
              (body) =>
                body &&
                this.begin(
                  fetchImpl,
                  request,
                  { ...options, headers, body: body.text },
                  chain,
                  sequence,
                ),
            )
            .catch(() => undefined);
        } else {
          context = this.begin(fetchImpl, input, init, chain, sequence);
        }
      } catch {
        context = undefined;
      }
      const promise = fetchImpl(input, init);
      if (context) {
        void promise
          .then(
            async (response) => {
              let copy: Response;
              try {
                copy = response.clone();
              } catch {
                const active = await context;
                if (active) this.completeResponse(active, response.status, undefined, started);
                return;
              }
              const active = await context;
              if (active) this.onResponse(active, copy, started, abortSource);
              else void copy.body?.cancel().catch(() => undefined);
            },
            async (error) => {
              const active = await context;
              if (active) this.onFailure(active, abortSource?.signal?.reason ?? error, started);
            },
          )
          .catch(() => undefined);
      }
      return promise;
    };
    return wrapped as T;
  }

  observeTransport<
    T extends { statusCode: number; headers: Record<string, string>; body: Uint8Array | null },
  >(
    request: {
      url: string;
      method: string;
      headers: Record<string, string>;
      body: Uint8Array | null;
    },
    send: () => Promise<T>,
    options?: WrapOptions,
  ): Promise<T> {
    const started = nowMs();
    let context: Context | undefined;
    try {
      this.configure(options);
      context = this.begin(globalThis.fetch, request.url, request, options?.chain);
    } catch {
      return send();
    }
    const promise = send();
    const active = context;
    if (active)
      void promise
        .then(
          (response) => {
            const status = response.statusCode;
            const encoding = response.headers["content-encoding"];
            const body =
              !encoding || encoding === "identity" || encoding === "gzip"
                ? response.body
                : undefined;
            if (body && body.byteLength <= this.options.maxBodyBytes)
              active.bytes = body.byteLength;
            if ([301, 302, 307, 308].includes(status) && response.headers.location) {
              this.finish(active, [], started, status);
              return;
            }
            const text = bodyText(body, this.options.maxBodyBytes);
            this.completeResponse(active, status, text, started);
          },
          (error) => this.onFailure(active, error, started),
        )
        .catch(() => undefined);
    return promise;
  }

  metrics(): string {
    try {
      return this.registry.render(this.gauges());
    } catch {
      return "";
    }
  }

  close(): void {
    for (const endpoint of this.endpoints.values()) {
      if (endpoint.timer) clearInterval(endpoint.timer);
      endpoint.timer = undefined;
    }
  }

  private begin(
    fetchImpl: FetchLike,
    input: unknown,
    init: unknown,
    chain: string | undefined,
    sequence = ++this.sequence,
  ): Context | undefined {
    const options = (init ?? {}) as { method?: string; body?: unknown; headers?: unknown };
    const request = input as { url?: unknown; method?: unknown; headers?: unknown };
    const isRequest = typeof input === "object" && input !== null && !(input instanceof URL);
    const method = options.method ?? (isRequest ? request.method : undefined);
    if (typeof method !== "string" || method.toUpperCase() !== "POST") return undefined;
    const text = bodyText(options.body, this.options.maxBodyBytes);
    if (text === undefined) return undefined;
    const parsed = parseRequest(text);
    if (!parsed) return undefined;
    const raw = isRequest ? request.url : input;
    const url = new URL(String(raw));
    return {
      endpoint: this.endpoint(
        url,
        fetchImpl,
        options.headers ?? (isRequest ? request.headers : undefined),
        chain,
        sequence,
      ),
      request: parsed,
    };
  }

  private endpoint(
    url: URL,
    fetchImpl: FetchLike,
    headers: unknown,
    chain: string | undefined,
    sequence: number,
  ): Endpoint {
    const key = JSON.stringify([url.href, chain]);
    const existing = this.endpoints.get(key);
    if (existing) {
      if (sequence > existing.sequence) {
        existing.sequence = sequence;
        existing.headers = new Headers(headers as HeadersInit | undefined);
        existing.fetchImpl = fetchImpl;
      }
      return existing;
    }
    if (this.endpoints.size >= MAX_ENDPOINTS) {
      return {
        sequence,
        url: "",
        provider: "other",
        chain: chain ?? "unknown",
        pending: [],
        head: undefined,
        lastAdvance: undefined,
        headers: undefined,
        fetchImpl,
        attempts: 0,
        timer: undefined,
        busy: false,
      };
    }
    const endpoint: Endpoint = {
      sequence,
      url: url.href,
      provider: url.host.toLowerCase(),
      chain,
      pending: [],
      head: undefined,
      lastAdvance: undefined,
      headers: new Headers(headers as HeadersInit | undefined),
      fetchImpl,
      attempts: 0,
      timer: undefined,
      busy: false,
    };
    this.endpoints.set(key, endpoint);
    this.schedule(endpoint);
    return endpoint;
  }

  private schedule(endpoint: Endpoint): void {
    const interval = this.options.probeIntervalSeconds;
    if (interval <= 0 && endpoint.chain !== undefined) return;
    const run = () => {
      void this.tick(endpoint).catch(() => undefined);
    };

    const period = interval > 0 ? interval * 1000 : 5000;
    endpoint.timer = setInterval(() => {
      if (interval <= 0 && endpoint.chain !== undefined) {
        if (endpoint.timer) clearInterval(endpoint.timer);
        endpoint.timer = undefined;
        return;
      }
      run();
    }, period);
    unref(endpoint.timer);
    const timer = endpoint.timer;
    unref(
      setTimeout(() => {
        if (endpoint.timer === timer) run();
      }, 0),
    );
  }

  private async call(endpoint: Endpoint, method: string): Promise<unknown> {
    const headers = new Headers(endpoint.headers);
    new Headers(headers).forEach((_, name) => {
      if (
        PROBE_DROPPED_HEADERS.has(name) ||
        PROBE_DROPPED_HEADER_PREFIXES.some((prefix) => name.startsWith(prefix))
      )
        headers.delete(name);
    });
    headers.set("content-type", "application/json");
    headers.delete("content-length");
    const response = await endpoint.fetchImpl(endpoint.url, {
      method: "POST",
      headers,
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params: [] }),
      redirect: "error",
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
    if (!response.ok) throw new Error("probe failed");
    const payload = parseWire(decodeBody(await response.arrayBuffer())) as {
      jsonrpc?: unknown;
      id?: unknown;
      result?: unknown;
      error?: unknown;
    };
    if (
      payload.jsonrpc !== "2.0" ||
      payload.id !== 1 ||
      "error" in payload ||
      typeof payload.result !== "string" ||
      !/^0x[0-9a-f]{1,16}$/i.test(payload.result)
    )
      throw new Error("invalid probe response");
    const result = Number(payload.result);
    if (!Number.isSafeInteger(result)) throw new Error("probe result exceeds safe integer range");
    return result;
  }

  private async tick(endpoint: Endpoint): Promise<void> {
    if (endpoint.busy) return;
    endpoint.busy = true;
    try {
      if (endpoint.chain === undefined) await this.detect(endpoint);
      const period = this.options.probeIntervalSeconds * 1000;
      if (
        period > 0 &&
        (endpoint.passiveAt === undefined || nowMs() - endpoint.passiveAt >= period)
      )
        await this.probe(endpoint);
    } finally {
      endpoint.busy = false;
    }
  }

  private async detect(endpoint: Endpoint): Promise<void> {
    endpoint.attempts += 1;
    try {
      const id = (await this.call(endpoint, "eth_chainId")) as number;
      if (!Number.isFinite(id)) throw new Error("bad chain id");
      endpoint.chain = chainLabel(id);
    } catch {
      if (endpoint.attempts < DETECT_ATTEMPTS) return;
      endpoint.chain = "unknown";
    }
    const pending = endpoint.pending;
    endpoint.pending = [];
    for (const item of pending) this.write(endpoint, endpoint.chain, item);
  }

  private async probe(endpoint: Endpoint): Promise<void> {
    const chain = endpoint.chain ?? "unknown";
    const labels = { chain, provider: endpoint.provider };
    try {
      const head = (await this.call(endpoint, "eth_blockNumber")) as number;
      if (!Number.isFinite(head)) throw new Error("bad head");
      this.observeHead(endpoint, head);
      this.registry.inc("rpc_xray_probe_requests_total", "Head probe calls by result.", {
        ...labels,
        result: "ok",
      });
    } catch {
      this.registry.inc("rpc_xray_probe_requests_total", "Head probe calls by result.", {
        ...labels,
        result: "error",
      });
    }
  }

  private observeHead(endpoint: Endpoint, head: number): void {
    if (!endpoint.url) return;
    const now = Date.now();
    if (
      endpoint.highestHead === undefined ||
      now - (endpoint.observedAt ?? 0) > 120_000 ||
      head > endpoint.highestHead
    ) {
      endpoint.lastAdvance = now;
      endpoint.highestHead = head;
      delete endpoint.rollback;
    } else if (head === endpoint.highestHead) {
      delete endpoint.rollback;
    } else {
      const window = (endpoint.rollback ??= { since: now, highest: head });
      if (now - window.since >= 120_000) {
        if (head > window.highest) endpoint.lastAdvance = now;
        endpoint.highestHead = Math.max(head, window.highest);
        delete endpoint.rollback;
      } else {
        window.highest = Math.max(window.highest, head);
      }
    }
    endpoint.head = head;
    endpoint.observedAt = now;
    if (endpoint.lastAdvance !== undefined && now - endpoint.lastAdvance > STALE_SECONDS * 1000)
      this.staleSeen = true;
  }

  private failureKind(error: unknown): "timeout" | "network" {
    const name = (error as { name?: unknown } | null)?.name;
    return name === "AbortError" ||
      name === "TimeoutError" ||
      (error as { code?: unknown } | null)?.code === "TIMEOUT"
      ? "timeout"
      : "network";
  }

  private onFailure(context: Context, error: unknown, started: number): void {
    const kind = this.failureKind(error);
    this.finish(context, classifyFailure(context.request, kind), started);
  }

  private completeResponse(
    context: Context,
    status: number,
    text: string | undefined,
    started: number,
  ): void {
    if (status < 400) {
      const head = passiveHead(context.request, text);
      if (head !== undefined) {
        context.endpoint.passiveAt = nowMs();
        this.observeHead(context.endpoint, head);
      }
    }
    this.finish(context, classifyResponse(context.request, status, text), started, status);
  }

  private onResponse(
    context: Context,
    response: Response,
    started: number,
    abortSource?: Request | RequestInit,
  ): void {
    const status = response.status;
    const cap = this.options.maxBodyBytes;
    const length = Number(response.headers.get("content-length") ?? Number.NaN);
    const encoding = response.headers.get("content-encoding")?.toLowerCase();
    const supported =
      !encoding ||
      encoding
        .split(",")
        .every((name) => ["identity", "gzip", "x-gzip", "deflate", "br"].includes(name.trim()));
    if (!supported || (!encoding && Number.isFinite(length) && length > cap)) {
      void response.body?.cancel().catch(() => undefined);
      this.finish(context, classifyResponse(context.request, status, undefined), started, status);
      return;
    }
    readCapped(response, cap).then(
      (captured) => {
        try {
          context.bytes = captured?.bytes;
          const text = captured?.text;
          this.completeResponse(context, status, text, started);
        } catch {
          return;
        }
      },
      (error: unknown) => {
        try {
          const entries =
            status >= 400
              ? classifyResponse(context.request, status, undefined)
              : classifyFailure(
                  context.request,
                  this.failureKind(abortSource?.signal?.reason ?? error),
                );
          this.finish(context, entries, started, status);
        } catch {
          return;
        }
      },
    );
  }

  private finish(context: Context, entries: Entry[], started: number, status = 0): void {
    const item: Pending = {
      bytes: context.bytes,
      status,
      entries,
      seconds: Math.max(0, (nowMs() - started) / 1000),
      batch: context.request.batch,
    };
    const endpoint = context.endpoint;
    if (endpoint.chain !== undefined) {
      this.write(endpoint, endpoint.chain, item);
    } else if (endpoint.pending.length < MAX_PENDING) {
      endpoint.pending.push(item);
    } else {
      this.write(endpoint, "unknown", item);
    }
  }

  private write(endpoint: Endpoint, chain: string, item: Pending): void {
    const base = { chain, provider: endpoint.provider };
    for (const entry of item.entries) {
      this.registry.inc("rpc_xray_requests_total", "JSON-RPC calls by outcome.", {
        ...base,
        method: entry.method,
        outcome: entry.outcome,
      });
      this.total += 1;
      if (FAILURES.has(entry.outcome)) this.failed += 1;
    }
    if (Number.isInteger(item.status) && item.status >= 100 && item.status <= 599) {
      if (item.bytes !== undefined) {
        this.registry.inc(
          "rpc_xray_response_bytes_total",
          "Observed HTTP response body bytes.",
          base,
          item.bytes,
        );
        this.registry.inc(
          "rpc_xray_sized_responses_total",
          "HTTP responses with a measured size.",
          base,
        );
      }
      this.registry.inc(
        "rpc_xray_http_responses_total",
        "Observed HTTP responses by status code.",
        {
          ...base,
          status_code: String(item.status),
        },
      );
    }
    const first = item.entries[0];
    if (!first) return;
    this.registry.observe(
      "rpc_xray_request_duration_seconds",
      "Duration of JSON-RPC HTTP requests.",
      { ...base, method: item.batch ? "batch" : first.method },
      item.seconds,
    );
    if (item.seconds > 1) {
      this.registry.inc(
        "rpc_xray_slow_seconds_total",
        "Seconds spent waiting beyond one second per request.",
        base,
        item.seconds - 1,
      );
    }
    if (this.total % 10_000 < item.entries.length) this.maybeOffer();
  }

  private maybeOffer(): void {
    if (this.offered || !this.options.offers) return;
    const uptime = (Date.now() - this.startedAt) / 1000;
    if (uptime < OFFER_MIN_UPTIME_SECONDS) return;
    const monthly = (this.total / uptime) * 30 * 24 * 3600;
    if (monthly < OFFER_MONTHLY_REQUESTS) return;
    if (this.failed / this.total < OFFER_FAILURE_RATIO && !this.staleSeen) return;
    this.offered = true;
    const line =
      `rpc-xray: this process sends about ${Math.round(monthly / 1_000_000)}M RPC requests a month ` +
      `and ${this.failed} of ${this.total} failed. SolidRPC offers a 14-day free trial or $100 credit. ` +
      `Email hello@solidrpc.io. Set offers: false to hide this message.`;
    (this.options.logger ?? console.info)(line);
  }

  private gauges(): GaugeSample[] {
    const now = Date.now();
    const best = new Map<string, number>();
    const latest = new Map<string, Endpoint>();
    for (const endpoint of this.endpoints.values()) {
      if (endpoint.chain === undefined || endpoint.observedAt === undefined) continue;
      if (now - endpoint.observedAt > 120_000) continue;
      const key = JSON.stringify([endpoint.chain, endpoint.provider]);
      if ((latest.get(key)?.observedAt ?? 0) <= endpoint.observedAt) latest.set(key, endpoint);
    }
    const known = [...latest.values()];
    for (const endpoint of known) {
      const chain = endpoint.chain as string;
      best.set(chain, Math.max(best.get(chain) ?? 0, endpoint.head as number));
    }
    const perEndpoint = (
      name: string,
      help: string,
      value: (endpoint: Endpoint) => number,
    ): GaugeSample[] =>
      known.map((endpoint) => ({
        name,
        help,
        labels: { chain: endpoint.chain as string, provider: endpoint.provider },
        value: value(endpoint),
      }));
    const samples: GaugeSample[] = [
      ...perEndpoint(
        "rpc_xray_head_block",
        "Latest block reported by the endpoint.",
        (e) => e.head as number,
      ),
      ...perEndpoint(
        "rpc_xray_head_last_advance_timestamp_seconds",
        "Unix time the head last advanced.",
        (e) => (e.lastAdvance as number) / 1000,
      ),
      ...perEndpoint("rpc_xray_head_age_seconds", "Seconds since the head last advanced.", (e) =>
        Math.max(0, (now - (e.lastAdvance as number)) / 1000),
      ),
      ...perEndpoint(
        "rpc_xray_head_lag_blocks",
        "Blocks behind the best endpoint of the same chain.",
        (e) => (best.get(e.chain as string) as number) - (e.head as number),
      ),
    ];
    if (this.options.valuePerRequest !== undefined) {
      samples.push({
        name: "rpc_xray_value_per_request_usd",
        help: "Configured value of one request in USD.",
        labels: {},
        value: this.options.valuePerRequest,
      });
    }
    if (this.options.revenuePerHour !== undefined) {
      samples.push({
        name: "rpc_xray_revenue_per_hour_usd",
        help: "Configured revenue per hour in USD.",
        labels: {},
        value: this.options.revenuePerHour,
      });
    }
    samples.push(
      {
        name: "rpc_xray_offers_enabled",
        help: "1 when offer messages are enabled.",
        labels: {},
        value: this.options.offers ? 1 : 0,
      },
      {
        name: "rpc_xray_info",
        help: "Package information.",
        labels: { version: VERSION, lang: "js", classification: "verified" },
        value: 1,
      },
    );
    return samples;
  }
}
