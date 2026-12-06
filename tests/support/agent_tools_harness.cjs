// Runs website/agent-tools.js in Node for the pytest tests.
// stdin: {"benchmarks": {...}, "calls": [{"name": "...", "input": ...}]}
// stdout: {"definitions": [...], "results": [{"ok": true, "result": ...} |
//          {"ok": false, "error": {"name": "...", "message": "..."}}]}
const path = require("node:path");

const tools = require(path.join(__dirname, "..", "..", "website", "agent-tools.js"));

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  raw += chunk;
});
process.stdin.on("end", () => {
  const request = JSON.parse(raw);
  const results = request.calls.map((call) => {
    try {
      const result = tools.callTool(call.name, call.input, request.benchmarks);
      return { ok: true, result };
    } catch (error) {
      return { ok: false, error: { name: error.name, message: error.message } };
    }
  });
  process.stdout.write(
    JSON.stringify({ definitions: tools.TOOL_DEFINITIONS, results }),
  );
});
