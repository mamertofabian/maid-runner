// Stateless MCP endpoint for https://maidrunner.dev/api/mcp.
//
// Implements the JSON-response subset of Streamable HTTP MCP by hand, with
// no runtime dependency: initialize, ping, tools/list, tools/call, and
// notifications. Each POST is answered on its own; no session is kept.
//
// Everything the handler needs is passed in. It reads no environment
// variable, clock, or file, so it runs the same in tests and on Vercel.

const MAX_BODY_BYTES = 64 * 1024;
const PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"];
const SERVER_INFO = {
  name: "maid-runner-benchmarks",
  title: "MAID Runner benchmarks",
  version: "1.0.0",
};
const INSTRUCTIONS =
  "Read-only access to the public MAID Runner benchmark results. Use recommend_benchmark_config to pick the best completed run for a model or family, and get_maid_benchmarks for the full board with scoring and limits.";
const TOOL_ANNOTATIONS = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
};
const LOCAL_HOST = /^(127\.0\.0\.1|localhost)(:\d+)?$/;
const LOCAL_ORIGIN = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/;

const PARSE_ERROR = -32700;
const INVALID_REQUEST = -32600;
const METHOD_NOT_FOUND = -32601;
const INVALID_PARAMS = -32602;
const INTERNAL_ERROR = -32603;
const TRANSPORT_ERROR = -32000;

function jsonResponse(status, payload, extraHeaders = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      ...extraHeaders,
    },
  });
}

function rpcError(status, id, code, message, extraHeaders) {
  return jsonResponse(status, { jsonrpc: "2.0", id, error: { code, message } }, extraHeaders);
}

function rpcResult(id, result) {
  return jsonResponse(200, { jsonrpc: "2.0", id, result });
}

async function readLimitedBody(request) {
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(body);
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isRequestObject(message) {
  if (!isObject(message) || message.jsonrpc !== "2.0") return false;
  if (typeof message.method !== "string") return false;
  if (!("id" in message)) return true;
  return typeof message.id === "string" || typeof message.id === "number";
}

export function createMcpHandler({ benchmarks, tools, allowedHosts, allowLocalhost = false }) {
  const hosts = new Set(allowedHosts);
  const origins = new Set(allowedHosts.map((host) => `https://${host}`));

  // Host names are case-insensitive and may carry the default HTTPS port.
  const normalize = (host) => host.toLowerCase().replace(/:443$/, "");
  const hostAllowed = (host) =>
    hosts.has(normalize(host)) || (allowLocalhost && LOCAL_HOST.test(normalize(host)));
  const originAllowed = (origin) =>
    origin === null || origins.has(origin) || (allowLocalhost && LOCAL_ORIGIN.test(origin));

  function callTool(id, params) {
    if (!isObject(params) || typeof params.name !== "string") {
      return rpcError(200, id, INVALID_PARAMS, "tools/call needs a tool name.");
    }
    if (!tools.TOOL_DEFINITIONS.some((tool) => tool.name === params.name)) {
      return rpcError(200, id, INVALID_PARAMS, `Unknown tool: ${params.name}`);
    }
    if ("arguments" in params && !isObject(params.arguments)) {
      return rpcError(200, id, INVALID_PARAMS, "Tool arguments must be a JSON object.");
    }
    try {
      const payload = tools.callTool(params.name, params.arguments ?? {}, benchmarks);
      return rpcResult(id, {
        content: [{ type: "text", text: JSON.stringify(payload) }],
        structuredContent: payload,
        isError: false,
      });
    } catch (error) {
      if (error instanceof tools.ToolInputError) {
        return rpcResult(id, {
          content: [{ type: "text", text: error.message }],
          isError: true,
        });
      }
      // Keep the answer a well-formed JSON-RPC error; details stay in logs.
      console.error("MCP tool call failed", error);
      return rpcError(200, id, INTERNAL_ERROR, "Internal error while running the tool.");
    }
  }

  function dispatch(message) {
    const { id, method, params } = message;
    switch (method) {
      case "initialize": {
        const requested = isObject(params) ? params.protocolVersion : undefined;
        return rpcResult(id, {
          protocolVersion: PROTOCOL_VERSIONS.includes(requested)
            ? requested
            : PROTOCOL_VERSIONS[0],
          capabilities: { tools: {} },
          serverInfo: SERVER_INFO,
          instructions: INSTRUCTIONS,
        });
      }
      case "ping":
        return rpcResult(id, {});
      case "tools/list":
        return rpcResult(id, {
          tools: tools.TOOL_DEFINITIONS.map((tool) => ({
            name: tool.name,
            title: tool.title,
            description: tool.description,
            inputSchema: tool.inputSchema,
            annotations: TOOL_ANNOTATIONS,
          })),
        });
      case "tools/call":
        return callTool(id, params);
      default:
        return rpcError(200, id, METHOD_NOT_FOUND, `Method not found: ${method}`);
    }
  }

  return async function handleMcpRequest(request) {
    const host = request.headers.get("host") ?? new URL(request.url).host;
    if (!hostAllowed(host)) {
      return rpcError(421, null, TRANSPORT_ERROR, "Invalid Host header");
    }
    if (!originAllowed(request.headers.get("origin"))) {
      return rpcError(403, null, TRANSPORT_ERROR, "Invalid Origin header");
    }
    if (request.method !== "POST") {
      return rpcError(405, null, TRANSPORT_ERROR, "Only POST is supported", { allow: "POST" });
    }
    const mediaType = request.headers.get("content-type")?.split(";", 1)[0].trim().toLowerCase();
    if (mediaType !== "application/json") {
      return rpcError(415, null, TRANSPORT_ERROR, "Content-Type must be application/json");
    }
    const body = await readLimitedBody(request);
    if (body === null) {
      return rpcError(413, null, TRANSPORT_ERROR, "Request body exceeds 64 KB");
    }
    let message;
    try {
      message = JSON.parse(body);
    } catch {
      return rpcError(400, null, PARSE_ERROR, "Invalid JSON");
    }
    if (Array.isArray(message)) {
      return rpcError(400, null, INVALID_REQUEST, "JSON-RPC batches are not supported");
    }
    if (!isRequestObject(message)) {
      return rpcError(400, null, INVALID_REQUEST, "Not a JSON-RPC 2.0 request");
    }
    if (!("id" in message)) {
      // A notification: accepted, nothing to answer.
      return new Response(null, { status: 202, headers: { "cache-control": "no-store" } });
    }
    return dispatch(message);
  };
}
