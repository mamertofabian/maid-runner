// Sends Web Requests to the MCP handler (or the Vercel entry) for the pytest
// tests.
// stdin: {"target": "handler" | "entry", "benchmarks": {...},
//         "allowedHosts": [...], "allowLocalhost": bool,
//         "requests": [{"method", "url", "headers", "body"}]}
// stdout: [{"status", "headers": {...}, "body": "..."}]
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const require = createRequire(import.meta.url);

let raw = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) raw += chunk;
const spec = JSON.parse(raw);

let handle;
if (spec.target === "entry") {
  const entry = await import(pathToFileURL(path.join(root, "api", "mcp.mjs")).href);
  handle = (request) => entry.default.fetch(request);
} else {
  const { createMcpHandler } = await import(
    pathToFileURL(path.join(root, "server", "mcp-handler.mjs")).href
  );
  handle = createMcpHandler({
    benchmarks: spec.benchmarks,
    tools: require(path.join(root, "website", "agent-tools.js")),
    allowedHosts: spec.allowedHosts,
    allowLocalhost: spec.allowLocalhost === true,
  });
}

const responses = [];
for (const item of spec.requests) {
  const init = { method: item.method, headers: item.headers ?? {} };
  if (item.body !== undefined && item.body !== null) init.body = item.body;
  const response = await handle(new Request(item.url, init));
  responses.push({
    status: response.status,
    headers: Object.fromEntries(response.headers.entries()),
    body: await response.text(),
  });
}
process.stdout.write(JSON.stringify(responses));
