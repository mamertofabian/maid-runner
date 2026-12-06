"""Behavioral tests for website/agent-tools.js.

The file holds the two read-only agent tools (get_maid_benchmarks and
recommend_benchmark_config). The same code runs in the browser, where it
registers the tools through WebMCP (document.modelContext), and in Node,
where the MCP endpoint imports it. These tests run the tool logic in Node
against a small hand-written document, compare it with the published
document, and exercise the browser registration in headless Chromium with a
stand-in for document.modelContext.
"""

import contextlib
import functools
import http.server
import json
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
HARNESS = ROOT / "tests" / "support" / "agent_tools_harness.cjs"
PUBLISHED = WEBSITE / "agents" / "benchmarks.json"
PRIORITIES = ["composite", "checks", "speed", "tokens", "cost"]


def _run(
    run_id: str,
    model: str,
    family: str,
    effort: str,
    *,
    status: str = "completed",
    composite: float | None,
    rank: int | None,
    checks: int = 4,
    seconds: float = 600.0,
    tokens: int = 100000,
    usd: float | None = None,
) -> dict:
    return {
        "id": run_id,
        "model": model,
        "family": family,
        "client": {
            "claude": "Claude Code",
            "gpt": "Codex CLI",
            "gemini": "Antigravity",
        }[family],
        "effort": effort,
        "status": status,
        "review": "ready" if status == "completed" else "none",
        "completed": status == "completed",
        "acceptance_passed": min(checks, 2),
        "acceptance_total": 2,
        "robustness_passed": max(checks - 2, 0),
        "robustness_total": 2,
        "checks_passed": checks,
        "checks_total": 4,
        "missed_checks": [],
        "active_seconds": seconds,
        "fresh_tokens": tokens,
        "fresh_tokens_lower_bound": False,
        "usd": usd,
        "quota": {"five_hour_pp": None, "weekly_pp": None},
        "recorded_at": "2026-12-01T00:00:00Z",
        "composite_score": composite,
        "composite_rank": rank,
        "notes": [],
    }


def _document() -> dict:
    """Five completed runs whose order differs under every priority, plus two
    runs that did not complete."""
    runs = [
        _run(
            "delta-xhigh",
            "Delta Pro",
            "gemini",
            "xhigh",
            composite=99.0,
            rank=1,
            seconds=1200.0,
            tokens=150000,
            usd=1.0,
        ),
        _run(
            "alpha-low",
            "Model Alpha",
            "claude",
            "low",
            composite=97.67,
            rank=2,
            usd=2.5,
        ),
        _run(
            "alpha-medium",
            "Model Alpha",
            "claude",
            "medium",
            composite=87.7,
            rank=3,
            checks=3,
            seconds=900.0,
            tokens=50000,
            usd=4.0,
        ),
        _run(
            "beta-medium",
            "Model Beta",
            "gpt",
            "medium",
            composite=65.0,
            rank=4,
            checks=3,
            seconds=300.0,
            tokens=80000,
        ),
        _run(
            "epsilon-low",
            "Model Epsilon",
            "gpt",
            "low",
            composite=50.0,
            rank=5,
            seconds=2000.0,
            tokens=250000,
        ),
        # Would win on speed, tokens, and cost if incomplete runs were ranked.
        _run(
            "alpha-high",
            "Model Alpha",
            "claude",
            "high",
            status="timed-out",
            composite=None,
            rank=None,
            seconds=10.0,
            tokens=10,
            usd=0.01,
        ),
        _run(
            "gamma-max",
            "Model Gamma",
            "gemini",
            "max",
            status="quota-exhausted",
            composite=None,
            rank=None,
            checks=2,
        ),
    ]
    return {
        "$schema": "https://maidrunner.dev/agents/benchmarks.schema.json",
        "schema_version": "1",
        "updated_at": "2026-12-03",
        "urls": {"page": "https://maidrunner.dev/benchmarks/"},
        "runs": runs,
        "best_by_model": [],
        "caveats": ["One run per configuration on one task."],
    }


def _call(calls: list[dict], benchmarks: dict | None = None) -> dict:
    request = {
        "benchmarks": benchmarks if benchmarks is not None else _document(),
        "calls": calls,
    }
    completed = subprocess.run(
        ["node", str(HARNESS)],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _recommend(arguments: dict, benchmarks: dict | None = None) -> dict:
    outcome = _call(
        [{"name": "recommend_benchmark_config", "input": arguments}], benchmarks
    )["results"][0]
    assert outcome["ok"], outcome
    return outcome["result"]


def _ids(runs: list[dict]) -> list[str]:
    return [run["id"] for run in runs]


# --------------------------------------------------------------------------
# Tool logic in Node


def test_tool_definitions_describe_both_read_only_tools() -> None:
    definitions = _call([])["definitions"]

    by_name = {definition["name"]: definition for definition in definitions}
    assert list(by_name) == ["get_maid_benchmarks", "recommend_benchmark_config"]
    for definition in definitions:
        assert definition["title"]
        assert "read-only" in definition["description"].lower()
        assert definition["inputSchema"]["type"] == "object"
        assert definition["inputSchema"]["additionalProperties"] is False
    assert by_name["get_maid_benchmarks"]["inputSchema"]["properties"] == {}
    properties = by_name["recommend_benchmark_config"]["inputSchema"]["properties"]
    assert sorted(properties) == ["family", "model", "priority"]
    assert properties["priority"]["enum"] == PRIORITIES
    assert properties["model"]["type"] == "string"
    assert "required" not in by_name["recommend_benchmark_config"]["inputSchema"]


def test_get_maid_benchmarks_returns_the_document() -> None:
    document = _document()

    outcomes = _call(
        [
            {"name": "get_maid_benchmarks", "input": {}},
            {"name": "get_maid_benchmarks", "input": {"unexpected": 1}},
        ],
        document,
    )["results"]

    assert outcomes[0] == {"ok": True, "result": document}
    assert outcomes[1]["ok"] is False
    assert outcomes[1]["error"]["name"] == "ToolInputError"


def test_recommend_defaults_to_highest_composite_for_a_model() -> None:
    result = _recommend({"model": "Model Alpha"})

    assert result["schema_version"] == "1"
    assert result["query"] == {
        "model": "Model Alpha",
        "family": None,
        "priority": "composite",
    }
    assert result["recommendation"]["id"] == "alpha-low"
    assert result["recommendation"]["composite_score"] == 97.67
    assert _ids(result["alternatives"]) == ["alpha-medium"]
    assert "Model Alpha" in result["reason"]
    assert "97.67" in result["reason"]
    assert result["caveats"] == ["One run per configuration on one task."]
    assert result["source"] == "https://maidrunner.dev/benchmarks/"
    assert result["excluded"] == []


def test_recommend_matches_model_names_case_insensitively() -> None:
    by_fragment = _recommend({"model": "ALPHA"})
    across_models = _recommend({"model": "model"})

    assert by_fragment["recommendation"]["id"] == "alpha-low"
    assert _ids(by_fragment["alternatives"]) == ["alpha-medium"]
    # "model" matches Alpha, Beta, Epsilon, and Gamma but not Delta Pro.
    assert across_models["recommendation"]["id"] == "alpha-low"
    assert _ids(across_models["alternatives"]) == [
        "alpha-medium",
        "beta-medium",
        "epsilon-low",
    ]


def test_recommend_never_recommends_an_incomplete_run() -> None:
    for priority in PRIORITIES:
        result = _recommend({"model": "alpha", "priority": priority})

        ranked = [result["recommendation"], *result["alternatives"]]
        assert "alpha-high" not in _ids(ranked), priority
        assert all(run["completed"] for run in ranked), priority
        assert _ids(result["not_completed"]) == ["alpha-high"], priority
        assert result["not_completed"][0]["status"] == "timed-out"
    only_incomplete = _recommend({"model": "gamma"})
    assert only_incomplete["recommendation"] is None
    assert only_incomplete["alternatives"] == []
    assert _ids(only_incomplete["not_completed"]) == ["gamma-max"]
    assert "completed" in only_incomplete["reason"]


def test_recommend_orders_by_each_priority() -> None:
    expected = {
        "composite": ["delta-xhigh", "alpha-low", "alpha-medium", "beta-medium"],
        # delta, alpha-low, and epsilon-low all pass 4/4, so composite rank
        # orders them; epsilon-low outranks alpha-medium (3/4) despite its
        # lower composite.
        "checks": ["delta-xhigh", "alpha-low", "epsilon-low", "alpha-medium"],
        "speed": ["beta-medium", "alpha-low", "alpha-medium", "delta-xhigh"],
        "tokens": ["alpha-medium", "beta-medium", "alpha-low", "delta-xhigh"],
    }

    for priority, order in expected.items():
        result = _recommend({"priority": priority})

        ranked = [result["recommendation"], *result["alternatives"]]
        assert _ids(ranked) == order, priority
        assert result["query"]["priority"] == priority
        # At most three alternatives, even with five completed runs.
        assert len(result["alternatives"]) == 3, priority


def test_recommend_breaks_ties_by_composite_rank() -> None:
    # Both runs publish as 91.58, are equally fast, and cost the same; the
    # document's composite_rank (from the unrounded score) decides, not the
    # run id or the position in the list.
    document = _document()
    document["runs"] = [
        _run("aaa-low", "Model Tie", "claude", "low", composite=91.58, rank=2, usd=3.0),
        _run(
            "zzz-medium",
            "Model Tie",
            "claude",
            "medium",
            composite=91.58,
            rank=1,
            usd=3.0,
        ),
    ]

    for priority in PRIORITIES:
        result = _recommend({"priority": priority}, document)

        assert result["recommendation"]["id"] == "zzz-medium", priority
        assert _ids(result["alternatives"]) == ["aaa-low"], priority


def test_recommend_cost_excludes_runs_without_a_reported_cost() -> None:
    result = _recommend({"priority": "cost"})

    ranked = [result["recommendation"], *result["alternatives"]]
    assert _ids(ranked) == ["delta-xhigh", "alpha-low", "alpha-medium"]
    assert sorted(entry["run_id"] for entry in result["excluded"]) == [
        "beta-medium",
        "epsilon-low",
    ]
    for entry in result["excluded"]:
        assert "cost" in entry["reason"].lower()
    no_cost = _recommend({"model": "beta", "priority": "cost"})
    assert no_cost["recommendation"] is None
    assert [entry["run_id"] for entry in no_cost["excluded"]] == ["beta-medium"]
    assert "cost" in no_cost["reason"].lower()


def test_recommend_filters_by_family() -> None:
    gpt = _recommend({"family": "gpt"})
    combined = _recommend({"family": "claude", "model": "alpha", "priority": "tokens"})
    mismatch = _recommend({"family": "gpt", "model": "alpha"})

    assert _ids([gpt["recommendation"], *gpt["alternatives"]]) == [
        "beta-medium",
        "epsilon-low",
    ]
    assert gpt["query"]["family"] == "gpt"
    assert combined["recommendation"]["id"] == "alpha-medium"
    assert mismatch["recommendation"] is None
    assert mismatch["not_completed"] == []


def test_recommend_reports_no_match_with_known_models() -> None:
    result = _recommend({"model": "nonexistent"})

    assert result["recommendation"] is None
    assert result["alternatives"] == []
    assert result["not_completed"] == []
    assert "nonexistent" in result["reason"]
    assert result["known_models"] == [
        "Delta Pro",
        "Model Alpha",
        "Model Beta",
        "Model Epsilon",
        "Model Gamma",
    ]


def test_recommend_rejects_invalid_input_visibly() -> None:
    invalid = [
        ({"family": "llama"}, "llama"),
        ({"priority": "vibes"}, "priority"),
        ({"model": 7}, "model"),
        ({"model": ""}, "model"),
        ({"model": "alpha", "effort": "low"}, "effort"),
        ("alpha", "object"),
        (None, "object"),
        ([], "object"),
    ]

    outcomes = _call(
        [
            {"name": "recommend_benchmark_config", "input": arguments}
            for arguments, _ in invalid
        ]
    )["results"]

    for outcome, (arguments, mention) in zip(outcomes, invalid):
        assert outcome["ok"] is False, arguments
        assert outcome["error"]["name"] == "ToolInputError", arguments
        assert mention in outcome["error"]["message"], arguments
    # The family error names the families that exist on the board.
    for family in ("claude", "gemini", "gpt"):
        assert family in outcomes[0]["error"]["message"]


def test_call_tool_rejects_an_unknown_tool() -> None:
    outcome = _call([{"name": "delete_everything", "input": {}}])["results"][0]

    assert outcome["ok"] is False
    assert outcome["error"]["name"] == "UnknownToolError"
    assert "delete_everything" in outcome["error"]["message"]


def test_recommend_agrees_with_best_by_model_on_the_published_snapshot() -> None:
    published = json.loads(PUBLISHED.read_text(encoding="utf-8"))
    entries = published["best_by_model"]
    assert entries

    families = sorted({run["family"] for run in published["runs"]})
    outcomes = _call(
        [
            {"name": "recommend_benchmark_config", "input": {"model": entry["model"]}}
            for entry in entries
        ]
        + [{"name": "recommend_benchmark_config", "input": {}}]
        + [
            {"name": "recommend_benchmark_config", "input": {"family": family}}
            for family in families
        ],
        published,
    )["results"]

    # Unfiltered and per-family answers follow the published composite_rank,
    # including where two runs round to the same score.
    overall = outcomes[len(entries)]["result"]
    assert overall["recommendation"]["composite_rank"] == 1
    assert [run["composite_rank"] for run in overall["alternatives"]] == [2, 3, 4]
    for family, outcome in zip(families, outcomes[len(entries) + 1 :]):
        ranks = [
            run["composite_rank"]
            for run in published["runs"]
            if run["family"] == family and run["completed"]
        ]
        assert outcome["result"]["recommendation"]["composite_rank"] == min(ranks)

    for entry, outcome in zip(entries, outcomes):
        assert outcome["ok"], entry["model"]
        ranked = [
            run
            for run in (
                outcome["result"]["recommendation"],
                *outcome["result"]["alternatives"],
            )
            if run and run["model"] == entry["model"]
        ]
        if entry["best"] is None:
            assert ranked == [], entry["model"]
        else:
            assert ranked[0]["id"] == entry["best"]["run_id"], entry["model"]
            assert ranked[0]["composite_score"] == entry["best"]["composite_score"]


# --------------------------------------------------------------------------
# WebMCP registration in a browser


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


_FAKE_MODEL_CONTEXT = """
window.__registered = [];
Object.defineProperty(Document.prototype, "modelContext", {
  configurable: true,
  value: {
    registerTool: async (tool) => {
      window.__registered.push(tool);
    },
  },
});
"""

_DESCRIBE_TOOLS = """
() => window.__registered.map((tool) => ({
  name: tool.name,
  description: tool.description,
  inputSchema: tool.inputSchema,
  annotations: tool.annotations,
  hasExecute: typeof tool.execute === "function",
}))
"""

_EXECUTE = """
async ([name, input]) => {
  const tool = window.__registered.find((entry) => entry.name === name);
  try {
    return { ok: true, result: await tool.execute(input) };
  } catch (error) {
    return { ok: false, name: error.name, message: String(error.message) };
  }
}
"""


def _in_browser(
    scenario,
    *,
    model_context: bool,
    path: str = "/agents/",
    fail_document: bool = False,
):
    """Serve the website, open a page, and return scenario(page, errors)."""
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context()

                def route(request_route) -> None:
                    url = request_route.request.url
                    if not url.startswith(origin):
                        # Answer third-party requests (analytics) with an
                        # empty response; aborting them logs a console error.
                        request_route.fulfill(status=204, body="")
                    elif fail_document and url.endswith("/agents/benchmarks.json"):
                        request_route.fulfill(status=503, body="unavailable")
                    else:
                        request_route.continue_()

                context.route("**/*", route)
                if model_context:
                    context.add_init_script(_FAKE_MODEL_CONTEXT)
                page = context.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on(
                    "console",
                    lambda message: (
                        errors.append(message.text) if message.type == "error" else None
                    ),
                )
                response = page.goto(origin + path, wait_until="load")
                assert response is not None and response.status == 200
                return scenario(page, errors)
            finally:
                browser.close()
    finally:
        with contextlib.suppress(Exception):
            server.shutdown()
        server.server_close()


def test_browser_registers_read_only_webmcp_tools() -> None:
    def scenario(page, errors):
        page.wait_for_function("window.__registered.length >= 2")
        return page.evaluate(_DESCRIBE_TOOLS), errors

    for path in ("/", "/benchmarks/", "/agents/"):
        tools, errors = _in_browser(scenario, model_context=True, path=path)

        assert [tool["name"] for tool in tools] == [
            "get_maid_benchmarks",
            "recommend_benchmark_config",
        ], path
        for tool in tools:
            assert tool["hasExecute"], path
            assert tool["description"]
            assert tool["inputSchema"]["type"] == "object"
            assert tool["annotations"] == {
                "readOnlyHint": True,
                "consequentialHint": False,
                "untrustedContentHint": False,
            }
        assert errors == [], path


def test_browser_tools_answer_from_the_published_document() -> None:
    published = json.loads(PUBLISHED.read_text(encoding="utf-8"))
    fable = next(
        entry
        for entry in published["best_by_model"]
        if entry["model"] == "Claude Fable 5.2"
    )

    def scenario(page, errors):
        page.wait_for_function("window.__registered.length >= 2")
        document = page.evaluate(_EXECUTE, ["get_maid_benchmarks", {}])
        recommendation = page.evaluate(
            _EXECUTE, ["recommend_benchmark_config", {"model": "fable"}]
        )
        invalid = page.evaluate(
            _EXECUTE, ["recommend_benchmark_config", {"priority": "vibes"}]
        )
        return document, recommendation, invalid, errors

    document, recommendation, invalid, errors = _in_browser(
        scenario, model_context=True
    )

    assert document == {"ok": True, "result": published}
    assert recommendation["ok"]
    assert recommendation["result"]["recommendation"]["id"] == fable["best"]["run_id"]
    assert invalid["ok"] is False
    assert invalid["name"] == "ToolInputError"
    assert errors == []


def test_browser_without_model_context_loads_without_errors() -> None:
    def scenario(page, errors):
        registered = page.evaluate(
            "async () => MaidAgentTools.registerAgentTools(document, async () => ({}))"
        )
        names = page.evaluate(
            "() => MaidAgentTools.TOOL_DEFINITIONS.map((tool) => tool.name)"
        )
        return registered, names, errors

    registered, names, errors = _in_browser(scenario, model_context=False)

    assert registered is False
    assert names == ["get_maid_benchmarks", "recommend_benchmark_config"]
    assert errors == []


def test_browser_tool_call_fails_visibly_when_the_document_is_unavailable() -> None:
    def scenario(page, errors):
        page.wait_for_function("window.__registered.length >= 2")
        return [
            page.evaluate(_EXECUTE, [name, {}])
            for name in ("get_maid_benchmarks", "recommend_benchmark_config")
        ]

    outcomes = _in_browser(scenario, model_context=True, fail_document=True)

    for outcome in outcomes:
        assert outcome["ok"] is False
        assert "503" in outcome["message"]
        assert "/agents/benchmarks.json" in outcome["message"]
