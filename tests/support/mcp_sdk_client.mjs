// Serves the MCP handler on localhost and drives it with the official SDK
// client, proving the hand-written handler interoperates.
// stdin: {"benchmarks": {...}, "calls": [{"name", "arguments"}]}
// stdout: {"server": {...}, "protocolVersion": "...", "tools": [...],
//          "calls": [{...}]}
import http from "node:http";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const require = createRequire(import.meta.url);

let raw = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) raw += chunk;
const spec = JSON.parse(raw);

const { createMcpHandler } = await import(
  pathToFileURL(path.join(root, "server", "mcp-handler.mjs")).href
);
const handle = createMcpHandler({
  benchmarks: spec.benchmarks,
  tools: require(path.join(root, "website", "agent-tools.js")),
  allowedHosts: ["maidrunner.dev"],
  allowLocalhost: true,
});

const server = http.createServer(async (incoming, outgoing) => {
  const chunks = [];
  for await (const chunk of incoming) chunks.push(chunk);
  const headers = new Headers();
  for (const [name, value] of Object.entries(incoming.headers)) {
    if (typeof value === "string") headers.set(name, value);
  }
  const init = { method: incoming.method, headers };
  if (incoming.method !== "GET" && incoming.method !== "HEAD") {
    init.body = Buffer.concat(chunks);
  }
  const response = await handle(
    new Request(`http://${incoming.headers.host}${incoming.url}`, init),
  );
  outgoing.writeHead(response.status, Object.fromEntries(response.headers.entries()));
  outgoing.end(Buffer.from(await response.arrayBuffer()));
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const url = new URL(`http://127.0.0.1:${server.address().port}/api/mcp`);

const client = new Client({ name: "maid-runner-tests", version: "1.0.0" });
const transport = new StreamableHTTPClientTransport(url);
try {
  await client.connect(transport);
  const listed = await client.listTools();
  const calls = [];
  for (const call of spec.calls) {
    calls.push(await client.callTool({ name: call.name, arguments: call.arguments }));
  }
  process.stdout.write(
    JSON.stringify({
      server: client.getServerVersion(),
      protocolVersion: transport.protocolVersion ?? null,
      tools: listed.tools,
      calls,
    }),
  );
} finally {
  await client.close().catch(() => {});
  server.close();
  server.closeAllConnections?.();
}
