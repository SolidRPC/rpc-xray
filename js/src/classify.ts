import { CALLER_CODES, RATE_PATTERNS, CALLER_PATTERNS } from "./contract.js";
import { methodLabel } from "./methods.js";

export type Outcome =
  | "ok"
  | "unverified"
  | "http_error"
  | "rate_limited"
  | "rpc_error"
  | "caller_error"
  | "timeout"
  | "network";

export interface Entry {
  method: string;
  outcome: Outcome;
}

export interface ParsedRequest {
  batch: boolean;
  calls: { id: unknown; method: string; latestBlock?: boolean }[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parseRequest(body: string): ParsedRequest | undefined {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return undefined;
  }
  const batch = Array.isArray(parsed);
  const calls: ParsedRequest["calls"] = [];
  for (const item of batch ? (parsed as unknown[]) : [parsed]) {
    if (!isRecord(item) || typeof item.method !== "string") return undefined;
    const latestBlock =
      item.method === "eth_getBlockByNumber" &&
      Array.isArray(item.params) &&
      item.params[0] === "latest";
    calls.push({ id: item.id, method: methodLabel(item.method), latestBlock });
  }
  return calls.length ? { batch, calls } : undefined;
}

export function classifyRpcError(error: unknown): Outcome {
  const code = isRecord(error) && typeof error.code === "number" ? error.code : undefined;
  const message =
    isRecord(error) && typeof error.message === "string" ? error.message.toLowerCase() : "";
  if (code === 429 || RATE_PATTERNS.some((pattern) => message.includes(pattern))) {
    return "rate_limited";
  }
  if (
    (code !== undefined && CALLER_CODES.has(code)) ||
    CALLER_PATTERNS.some((pattern) => message.includes(pattern))
  ) {
    return "caller_error";
  }
  return "rpc_error";
}

function outcomeOfResponseObject(value: unknown): Outcome {
  if (!isRecord(value) || (value.jsonrpc !== undefined && value.jsonrpc !== "2.0"))
    return "rpc_error";
  if ("result" in value) return value.jsonrpc === "2.0" && !("error" in value) ? "ok" : "rpc_error";
  return classifyRpcError(value.error);
}

function replies(request: ParsedRequest, payload: unknown) {
  const indexed = new Map<unknown, Record<string, unknown> | undefined>();
  if (Array.isArray(payload) !== request.batch) return indexed;
  for (const item of Array.isArray(payload) ? payload : [payload]) {
    if (!isRecord(item) || !(typeof item.id === "string" || Number.isSafeInteger(item.id)))
      continue;
    indexed.set(item.id, indexed.has(item.id) ? undefined : item);
  }
  if (request.batch) {
    const seen = new Set<unknown>();
    for (const { id } of request.calls) {
      if (seen.has(id)) indexed.delete(id);
      seen.add(id);
    }
  }
  return indexed;
}

function all(request: ParsedRequest, outcome: Outcome): Entry[] {
  return request.calls.map((call) => ({ method: call.method, outcome }));
}

export function classifyFailure(request: ParsedRequest, kind: "timeout" | "network"): Entry[] {
  return all(request, kind);
}

export function classifyResponse(
  request: ParsedRequest,
  status: number,
  body: string | undefined,
): Entry[] {
  if (status === 429) return all(request, "rate_limited");
  if (status >= 400) return all(request, "http_error");
  if (body === undefined) return all(request, "unverified");
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return all(request, "rpc_error");
  }
  if (isRecord(parsed) && parsed.id == null && parsed.error != null) {
    return all(request, outcomeOfResponseObject(parsed));
  }
  const byId = replies(request, parsed);
  return request.calls.map((call) => ({
    method: call.method,
    outcome: outcomeOfResponseObject(byId.get(call.id)),
  }));
}

export function passiveHead(request: ParsedRequest, body?: string): number | undefined {
  const ids = new Map(
    request.calls
      .filter(
        (c) =>
          (c.latestBlock || c.method === "eth_blockNumber") &&
          (typeof c.id === "string" || Number.isSafeInteger(c.id)),
      )
      .map((c) => [c.id, c.latestBlock]),
  );
  if (!body || !ids.size) return undefined;
  let payload: unknown;
  try {
    payload = JSON.parse(body);
  } catch {
    return undefined;
  }
  let head: number | undefined;
  for (const item of replies(request, payload).values()) {
    if (!item || outcomeOfResponseObject(item) !== "ok" || !ids.has(item.id)) continue;
    const value = ids.get(item.id)
      ? isRecord(item.result)
        ? item.result.number
        : undefined
      : item.result;
    if (typeof value !== "string" || !/^0x[0-9a-fA-F]{1,16}$/.test(value)) continue;
    const n = Number(value);
    if (Number.isSafeInteger(n)) head = Math.max(head ?? 0, n);
  }
  return head;
}
