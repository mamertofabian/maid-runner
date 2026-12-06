// Vercel function for https://maidrunner.dev/api/mcp.
//
// Composition root: the only place that reads the environment. The imports
// are static so Vercel's file tracing bundles the tools and the generated
// benchmark document with the function.
import tools from "../website/agent-tools.js";
import benchmarks from "../website/agents/benchmarks.json" with { type: "json" };
import { createMcpHandler } from "../server/mcp-handler.mjs";

// Preview deployments answer on their own *.vercel.app hosts.
function deploymentHosts(env) {
  const hosts = [];
  for (const value of [env.VERCEL_URL, env.VERCEL_BRANCH_URL]) {
    const candidate = value?.trim();
    if (!candidate) continue;
    try {
      hosts.push(new URL(candidate.includes("://") ? candidate : `https://${candidate}`).host);
    } catch {
      // Malformed platform metadata must not widen the allowlist.
    }
  }
  return hosts;
}

const handle = createMcpHandler({
  benchmarks,
  tools,
  allowedHosts: ["maidrunner.dev", ...deploymentHosts(process.env)],
});

export default {
  fetch: (request) => handle(request),
};
