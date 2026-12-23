export const METHODS = new Set([
  "eth_accounts",
  "eth_blobBaseFee",
  "eth_blockNumber",
  "eth_call",
  "eth_chainId",
  "eth_createAccessList",
  "eth_estimateGas",
  "eth_feeHistory",
  "eth_gasPrice",
  "eth_getBalance",
  "eth_getBlockByHash",
  "eth_getBlockByNumber",
  "eth_getBlockReceipts",
  "eth_getBlockTransactionCountByHash",
  "eth_getBlockTransactionCountByNumber",
  "eth_getCode",
  "eth_getFilterChanges",
  "eth_getFilterLogs",
  "eth_getLogs",
  "eth_getProof",
  "eth_getStorageAt",
  "eth_getTransactionByBlockHashAndIndex",
  "eth_getTransactionByBlockNumberAndIndex",
  "eth_getTransactionByHash",
  "eth_getTransactionCount",
  "eth_getTransactionReceipt",
  "eth_getUncleCountByBlockHash",
  "eth_getUncleCountByBlockNumber",
  "eth_maxPriorityFeePerGas",
  "eth_newBlockFilter",
  "eth_newFilter",
  "eth_newPendingTransactionFilter",
  "eth_sendRawTransaction",
  "eth_simulateV1",
  "eth_syncing",
  "eth_uninstallFilter",
  "net_listening",
  "net_peerCount",
  "net_version",
  "web3_clientVersion",
  "web3_sha3",
  "debug_traceBlockByHash",
  "debug_traceBlockByNumber",
  "debug_traceCall",
  "debug_traceTransaction",
  "trace_block",
  "trace_call",
  "trace_callMany",
  "trace_filter",
  "trace_replayBlockTransactions",
  "trace_replayTransaction",
  "trace_transaction",
  "arbtrace_block",
  "arbtrace_call",
  "arbtrace_filter",
  "arbtrace_transaction"
]);

export const CHAINS: Record<string, string> = {
  "1": "ethereum",
  "10": "optimism",
  "25": "cronos",
  "56": "bsc",
  "100": "gnosis",
  "130": "unichain",
  "137": "polygon",
  "146": "sonic",
  "250": "fantom",
  "324": "zksync",
  "480": "world-chain",
  "999": "hyperevm",
  "1101": "polygon-zkevm",
  "1329": "sei",
  "4663": "robinhood",
  "5000": "mantle",
  "8453": "base",
  "34443": "mode",
  "42161": "arbitrum",
  "42220": "celo",
  "43114": "avalanche",
  "57073": "ink",
  "59144": "linea",
  "80094": "berachain",
  "81457": "blast",
  "534352": "scroll",
  "7777777": "zora",
  "11155111": "sepolia",
  "84532": "base-sepolia",
  "421614": "arbitrum-sepolia",
  "11155420": "optimism-sepolia"
};

export const BUCKETS = [
  0.025,
  0.05,
  0.1,
  0.25,
  0.5,
  1,
  1.1,
  1.25,
  1.5,
  1.75,
  2,
  2.5,
  5,
  10
];

export const HTTP_ERROR_STATUSES = new Set([
  401,
  403
]);

export const CALLER_CODES = new Set([
  3,
  -32600,
  -32601,
  -32602,
  -32700
]);

export const RATE_PATTERNS = [
  "rate limit",
  "too many requests",
  "throttl",
  "capacity exceeded",
  "quota exceeded",
  "exceeded the quota"
];

export const CALLER_PATTERNS = [
  "execution reverted",
  "revert",
  "nonce too low",
  "nonce too high",
  "already known",
  "insufficient funds",
  "underpriced",
  "intrinsic gas too low",
  "gas required exceeds",
  "out of gas",
  "exceeds block gas limit",
  "max fee per gas less than block base fee",
  "invalid opcode",
  "invalid sender",
  "invalid params",
  "method not found",
  "does not exist/is not available"
];

export const PROBE_DROPPED_HEADERS = new Set([
  "b3",
  "baggage",
  "correlation-id",
  "grpc-trace-bin",
  "idempotency-key",
  "request-id",
  "sentry-trace",
  "traceparent",
  "tracestate",
  "uber-trace-id",
  "x-amzn-trace-id",
  "x-cloud-trace-context",
  "x-correlation-id",
  "x-ot-span-context",
  "x-request-id",
  "x-span-id",
  "x-trace-id"
]);

export const PROBE_DROPPED_HEADER_PREFIXES = [
  "x-b3-",
  "x-datadog-"
];

export const METRIC_HELP = {
  "rpc_xray_requests_total": "Application RPC calls by outcome. Each batch member counts separately.",
  "rpc_xray_http_responses_total": "HTTP responses by status code. Each batch counts once.",
  "rpc_xray_response_bytes_total": "Decoded bytes in complete, measured HTTP response bodies.",
  "rpc_xray_sized_responses_total": "HTTP responses with a measured body size.",
  "rpc_xray_request_duration_seconds": "Duration of application HTTP exchanges in seconds, excluding caller cancellations.",
  "rpc_xray_slow_seconds_total": "Seconds spent waiting beyond one second per application request, excluding caller cancellations.",
  "rpc_xray_probe_requests_total": "Scheduled head probes by result, separate from application calls.",
  "rpc_xray_head_block": "Latest block number observed on the endpoint.",
  "rpc_xray_head_last_advance_timestamp_seconds": "Unix time in seconds of the first observed head or its last advance.",
  "rpc_xray_head_age_seconds": "Seconds since the first observed head or its last advance. Repeated heights do not reset this timer.",
  "rpc_xray_head_lag_blocks": "Blocks behind the highest recent head on this network in the same registry.",
  "rpc_xray_value_per_request_usd": "Configured value of one request in USD.",
  "rpc_xray_revenue_per_hour_usd": "Configured revenue per hour in USD.",
  "rpc_xray_offers_enabled": "1 when offer messages are enabled.",
  "rpc_xray_info": "SDK version, language and reply classification support."
};
