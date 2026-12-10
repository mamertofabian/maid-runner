/*
 * Read-only agent tools for https://maidrunner.dev/.
 *
 * One file, two hosts:
 *   - In a browser it registers the tools through WebMCP
 *     (document.modelContext.registerTool) when the browser provides it.
 *   - In Node the MCP endpoint (api/mcp.mjs) imports it with require().
 *
 * Both tools only read the generated document at /agents/benchmarks.json.
 * They never access a repository, submit a form, or change anything.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.MaidAgentTools = api;
    if (root.document) {
      api
        .registerAgentTools(root.document, () => api.fetchBenchmarks(root.fetch.bind(root)))
        .catch((error) => {
          console.warn("MAID Runner WebMCP registration failed", error);
        });
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const BENCHMARKS_PATH = "/agents/benchmarks.json";
  const SCHEMA_VERSION = "1";
  const PRIORITIES = ["composite", "checks", "speed", "tokens", "cost"];
  const MAX_ALTERNATIVES = 3;
  const MAX_MODEL_LENGTH = 80;
  const EFFORT_LABELS = { off: "Off", low: "Low", medium: "Medium", high: "High", xhigh: "XHigh", max: "Max" };

  const TOOL_DEFINITIONS = [
    {
      name: "get_maid_benchmarks",
      title: "Get MAID Runner benchmarks",
      description:
        "Return the current maid-bench results for coding agents using the MAID workflow: every current run with its composite score and rank, the best completed run per model, scoring weights, and stated limits. Read-only; it takes no arguments.",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
    },
    {
      name: "recommend_benchmark_config",
      title: "Recommend a benchmark configuration",
      description:
        "Pick the best completed benchmark run for a model or model family, for example the best effort level for one model. Ranks by composite score unless another priority is given. Runs that did not complete are never recommended. Read-only computation over the published results.",
      inputSchema: {
        type: "object",
        properties: {
          model: {
            type: "string",
            minLength: 1,
            maxLength: MAX_MODEL_LENGTH,
            description:
              'Case-insensitive part of a model name, for example "fable" or "GPT-6.2 Sol".',
          },
          family: {
            type: "string",
            description: 'Model family on the board, for example "claude", "gpt", "gemini", or "qwen".',
          },
          priority: {
            type: "string",
            enum: PRIORITIES,
            default: "composite",
            description:
              "composite: highest composite score. checks: most hidden checks passed. speed: least active time. tokens: fewest fresh tokens. cost: lowest reported USD (runs without a reported cost are excluded).",
          },
        },
        additionalProperties: false,
      },
    },
  ];

  class ToolInputError extends Error {
    constructor(message) {
      super(message);
      this.name = "ToolInputError";
    }
  }

  class UnknownToolError extends Error {
    constructor(name) {
      super(`Unknown tool: ${String(name)}`);
      this.name = "UnknownToolError";
    }
  }

  function requireObject(input) {
    if (input === null || typeof input !== "object" || Array.isArray(input)) {
      throw new ToolInputError("Tool input must be a JSON object.");
    }
    return input;
  }

  function rejectUnknownKeys(input, allowed) {
    for (const key of Object.keys(input)) {
      if (!allowed.includes(key)) {
        const expected = allowed.length ? allowed.join(", ") : "no properties";
        throw new ToolInputError(`Unknown property "${key}". Expected: ${expected}.`);
      }
    }
  }

  function familiesOf(benchmarks) {
    return [...new Set(benchmarks.runs.map((run) => run.family))].sort();
  }

  function parseRecommendationInput(input, benchmarks) {
    requireObject(input);
    rejectUnknownKeys(input, ["model", "family", "priority"]);
    const query = { model: null, family: null, priority: "composite" };
    if (input.model !== undefined) {
      if (
        typeof input.model !== "string" ||
        !input.model.trim() ||
        input.model.length > MAX_MODEL_LENGTH
      ) {
        throw new ToolInputError(
          `model must be a non-empty string of at most ${MAX_MODEL_LENGTH} characters.`,
        );
      }
      query.model = input.model;
    }
    if (input.family !== undefined) {
      const families = familiesOf(benchmarks);
      if (typeof input.family !== "string" || !families.includes(input.family)) {
        throw new ToolInputError(
          `Unknown family ${JSON.stringify(input.family)}. Families on the board: ${families.join(", ")}.`,
        );
      }
      query.family = input.family;
    }
    if (input.priority !== undefined) {
      if (!PRIORITIES.includes(input.priority)) {
        throw new ToolInputError(`priority must be one of: ${PRIORITIES.join(", ")}.`);
      }
      query.priority = input.priority;
    }
    return query;
  }

  // Every ordering ends on composite_rank, which the generator derives from
  // the unrounded score, so equal rounded scores keep the page's order.
  const ORDERINGS = {
    composite: () => 0,
    checks: (a, b) => b.checks_passed - a.checks_passed,
    speed: (a, b) => a.active_seconds - b.active_seconds,
    tokens: (a, b) => a.fresh_tokens - b.fresh_tokens,
    cost: (a, b) => a.usd - b.usd,
  };

  const MEASURES = {
    composite: (run) => `composite score ${run.composite_score.toFixed(2)}/100`,
    checks: (run) =>
      `${run.checks_passed}/${run.checks_total} hidden checks passed (composite ${run.composite_score.toFixed(2)}/100)`,
    speed: (run) => `${Math.round(run.active_seconds)} seconds of active time`,
    tokens: (run) => `${run.fresh_tokens} fresh tokens`,
    cost: (run) => `reported cost $${run.usd.toFixed(2)}`,
  };

  function describeQuery(query) {
    const parts = [];
    if (query.model !== null) parts.push(`model "${query.model}"`);
    if (query.family !== null) parts.push(`family "${query.family}"`);
    return parts.length ? parts.join(" in ") : "any model";
  }

  function recommendBenchmarkConfig(benchmarks, input) {
    const query = parseRecommendationInput(input, benchmarks);
    const needle = query.model === null ? null : query.model.trim().toLowerCase();
    const matching = benchmarks.runs.filter(
      (run) =>
        (needle === null || run.model.toLowerCase().includes(needle)) &&
        (query.family === null || run.family === query.family),
    );
    const completed = matching.filter((run) => run.completed);
    const excluded = [];
    let candidates = completed;
    if (query.priority === "cost") {
      candidates = completed.filter((run) => typeof run.usd === "number");
      for (const run of completed) {
        if (typeof run.usd !== "number") {
          excluded.push({
            run_id: run.id,
            reason: "No reported cost for this run, so it cannot be ranked by cost.",
          });
        }
      }
    }
    const order = ORDERINGS[query.priority];
    const ranked = [...candidates].sort(
      (a, b) => order(a, b) || a.composite_rank - b.composite_rank,
    );
    const recommendation = ranked.length ? ranked[0] : null;
    const result = {
      schema_version: SCHEMA_VERSION,
      query,
      recommendation,
      reason: "",
      alternatives: ranked.slice(1, 1 + MAX_ALTERNATIVES),
      not_completed: matching.filter((run) => !run.completed),
      excluded,
      caveats: benchmarks.caveats,
      source: benchmarks.urls.page,
    };
    const subject = describeQuery(query);
    if (recommendation) {
      result.reason =
        `${recommendation.model} at ${EFFORT_LABELS[recommendation.effort] || recommendation.effort} effort is the best completed run for ${subject} ` +
        `by ${query.priority}: ${MEASURES[query.priority](recommendation)}.`;
      if (recommendation.attempts) {
        result.reason +=
          ` This row is the ${recommendation.attempts.selection} of ${recommendation.attempts.count} attempts of that configuration; ` +
          "rows without attempts are single attempts.";
      }
    } else if (!matching.length) {
      result.reason = `No current run matches ${subject}.`;
      if (needle !== null) {
        result.known_models = [...new Set(benchmarks.runs.map((run) => run.model))].sort();
      }
    } else if (!completed.length) {
      result.reason = `No run for ${subject} completed the workflow, so none is recommended.`;
    } else {
      result.reason = `No completed run for ${subject} has a reported cost, so none can be ranked by cost.`;
    }
    return result;
  }

  function callTool(name, input, benchmarks) {
    if (name === "get_maid_benchmarks") {
      rejectUnknownKeys(requireObject(input), []);
      return benchmarks;
    }
    if (name === "recommend_benchmark_config") {
      return recommendBenchmarkConfig(benchmarks, input);
    }
    throw new UnknownToolError(name);
  }

  async function fetchBenchmarks(fetchImpl) {
    const response = await fetchImpl(BENCHMARKS_PATH, { headers: { accept: "application/json" } });
    if (!response.ok) {
      throw new Error(`Could not load ${BENCHMARKS_PATH}: HTTP ${response.status}`);
    }
    return response.json();
  }

  const registrations = new WeakMap();

  // Registers both tools when the browser implements WebMCP. Resolves to
  // false, doing nothing, when document.modelContext is absent.
  function registerAgentTools(documentRef, loadBenchmarks) {
    const modelContext = documentRef && documentRef.modelContext;
    if (!modelContext || typeof modelContext.registerTool !== "function") {
      return Promise.resolve(false);
    }
    const existing = registrations.get(documentRef);
    if (existing) return existing;
    const registration = (async () => {
      for (const definition of TOOL_DEFINITIONS) {
        await modelContext.registerTool({
          name: definition.name,
          title: definition.title,
          description: definition.description,
          inputSchema: definition.inputSchema,
          annotations: {
            readOnlyHint: true,
            consequentialHint: false,
            untrustedContentHint: false,
          },
          // The document is loaded per call: a failed load rejects the call
          // instead of answering from stale or empty data.
          execute: async (input) =>
            callTool(definition.name, input === undefined ? {} : input, await loadBenchmarks()),
        });
      }
      return true;
    })();
    registrations.set(documentRef, registration);
    return registration;
  }

  return {
    TOOL_DEFINITIONS,
    ToolInputError,
    UnknownToolError,
    callTool,
    fetchBenchmarks,
    recommendBenchmarkConfig,
    registerAgentTools,
  };
});
