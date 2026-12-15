import { Xray, logLine, type FetchLike, type WrapOptions, type XrayOptions } from "./xray.js";

export { Xray, VERSION } from "./xray.js";
export type { FetchLike, WrapOptions, XrayOptions } from "./xray.js";
export type { Outcome } from "./classify.js";

const CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8";

const shared = new Xray();

export function xray<T extends FetchLike>(fetchImpl: T, options?: WrapOptions): T {
  return shared.wrap(fetchImpl, options);
}

export function configure(options: XrayOptions): void {
  shared.configure(options);
}

export function metrics(): string {
  return shared.metrics();
}

export function metricsResponse(): Response {
  return new Response(shared.metrics(), { headers: { "content-type": CONTENT_TYPE } });
}

interface NodeResponse {
  setHeader(name: string, value: string): unknown;
  end(body: string): unknown;
}

export function metricsHandler(): (request: unknown, response: NodeResponse) => void {
  return (_request, response) => {
    response.setHeader("content-type", CONTENT_TYPE);
    response.end(shared.metrics());
  };
}

export async function serveMetrics(options?: { port?: number; host?: string }): Promise<void> {
  const { port = 9464, host = "0.0.0.0" } = options ?? {};
  try {
    const http = await import("node:http");
    const server = http.createServer(metricsHandler());
    await new Promise<void>((resolve, reject) => {
      server.on("error", reject);
      server.listen(port, host, resolve);
      server.unref();
    });
  } catch (error) {
    try {
      const cause =
        (error as NodeJS.ErrnoException)?.code ||
        (error instanceof Error ? error.message : String(error));
      const detail = cause.replace(/[\r\n]+/g, " ").trim() || "UNKNOWN";
      await shared[logLine](`rpc-xray: metrics server failed on ${host}:${port}: ${detail}`);
    } catch {
      return;
    }
  }
}

interface EthersRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: Uint8Array | null;
}

interface EthersSignal {
  addListener(listener: () => void): void;
}

interface EthersResponse {
  statusCode: number;
  statusMessage: string;
  headers: Record<string, string>;
  body: Uint8Array | null;
}

export function xrayEthers(
  options?: WrapOptions,
): (request: EthersRequest, signal?: EthersSignal) => Promise<EthersResponse> {
  return (request, signal) => {
    const RequestType = request.constructor as new (url: string) => {
      getUrlFunc: (request: EthersRequest, signal?: EthersSignal) => Promise<EthersResponse>;
    };
    const transport = new RequestType(request.url).getUrlFunc;
    return shared.observeTransport(request, () => transport(request, signal), options);
  };
}
