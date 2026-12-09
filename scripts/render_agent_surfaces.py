"""Generate the machine-readable agent surfaces of https://maidrunner.dev/.

An AI agent asked "which effort is best for model X on MAID Runner?" should
not have to read the leaderboard page. This module turns the leaderboard
snapshot (website/data/benchmarks-support-triage.json) into:

    website/llms.txt                       site index for language models
    website/benchmarks.md                  Markdown summary of the board
    website/agents/benchmarks.json         versioned document with scores
    website/agents/benchmarks.schema.json  JSON Schema for that document

`scripts/render_benchmarks_page.py` calls `update_agent_surfaces` whenever
the page is re-rendered, so these files never lag the page. Edit the
snapshot, not the generated files.
"""

from __future__ import annotations

import json
import os
import sys
from html import escape
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.render_benchmarks_page import (  # noqa: E402
    _RUNTIME_SOURCES,
    attempt_summary,
    _EFFORT_LABELS,
    _REVIEW_LABELS,
    _STATUS_LABELS,
    _duration,
    composite_score,
    current_runs,
    hidden_check_totals,
    order_completed_runs,
    validate_benchmark_campaign,
)

_SITE = "https://maidrunner.dev"
_SNAPSHOT_PATH = "data/benchmarks-support-triage.json"
_LLMS_PATH = "llms.txt"
_MARKDOWN_PATH = "benchmarks.md"
_JSON_PATH = "agents/benchmarks.json"
_SCHEMA_PATH = "agents/benchmarks.schema.json"
_GENERATED_PATHS = (_LLMS_PATH, _MARKDOWN_PATH, _JSON_PATH, _SCHEMA_PATH)
_SCHEMA_VERSION = "1"
_TOOL_NAMES = ("get_maid_benchmarks", "recommend_benchmark_config")
_RANKING_RULE = (
    "Runs are ranked by composite score, highest first, among current "
    "completed runs only. A run that did not complete (timed out, quota "
    "exhausted, or needs discussion) has no composite score and is never "
    "ranked or recommended."
)
_URLS = {
    "page": f"{_SITE}/benchmarks/",
    "json": f"{_SITE}/{_JSON_PATH}",
    "schema": f"{_SITE}/{_SCHEMA_PATH}",
    "markdown": f"{_SITE}/{_MARKDOWN_PATH}",
    "agents": f"{_SITE}/agents/",
    "mcp": f"{_SITE}/api/mcp",
    "llms": f"{_SITE}/{_LLMS_PATH}",
}

# What the MAID Benchmark is, for agents that never open the leaderboard
# page. This is the visible text of the page's second hero paragraph and of
# its #what-makes-it-different section; tests/test_agent_surfaces_about.py
# fails when the two differ, so change both together.
_ABOUT_PAGE = f"{_SITE}/benchmarks/#what-makes-it-different"
_ABOUT_SUMMARY = (
    "The MAID Benchmark measures how a coding agent carries a whole change "
    "from plan to reviewed result, not a single generated patch. The protocol "
    "has the agent work through the MAID Runner CLI: write its plan as a YAML "
    "manifest, show its tests failing before it implements, stay inside the "
    "scope it declared, have independent subagents review the work, and "
    "record an Outcome."
)
_ABOUT_POINTS = (
    (
        "The plan is a YAML manifest.",
        "Before it implements, the agent states the goal, the files it may "
        "touch, the public artifacts it will add, and the commands that verify "
        "them. The plan is data that a tool can check.",
    ),
    (
        "A deterministic tool checks the work.",
        "maid validate confirms the tests exercise what the manifest declares. "
        "maid plan lock records the tests failing before implementation and "
        "fingerprints them. maid verify confirms the lock, the failing-first "
        "evidence, and that changes stayed in the declared files. No model is "
        "involved in these checks, so the same input gives the same result.",
    ),
    (
        "Reviewers check it.",
        "The protocol has independent subagents that did not write the code "
        "review the plan and then the implementation. The agent has to fix "
        "their blocking findings, and the review outcome is part of the "
        "composite score. A run that did not complete its reviews is labelled "
        "that way on the board.",
    ),
    (
        "The agent writes an Outcome.",
        "It records the result and the validation evidence in the manifest, so "
        "every run leaves a record of what was done and how it was checked.",
    ),
    (
        "Hidden checks measure correctness.",
        "Every model starts from the same frozen repository and the same "
        "prompt. The hidden checks are never in the workspace, so the agent's "
        "own tests and its own report do not count toward the hidden-check "
        "result, which carries most of the composite score.",
    ),
    (
        "The harness checks the process.",
        "After the session, the harness checks gate order, review rounds, and "
        "fixes in the agent's review journal, and keeps the native event "
        "stream for corroboration.",
    ),
    (
        "Why this resembles everyday work.",
        "A change at work starts from a short request and an existing "
        "codebase, has edge cases nobody listed, and is reviewed before it "
        "merges. The benchmark has the same parts, and it reports time and "
        "tokens beside correctness.",
    ),
    (
        "What it does not show.",
        "Every run uses MAID, so the board compares models under this "
        "workflow. The results do not measure what MAID adds.",
    ),
)


def _about() -> dict:
    return {
        "summary": _ABOUT_SUMMARY,
        "points": [{"title": title, "text": text} for title, text in _ABOUT_POINTS],
        "page": _ABOUT_PAGE,
    }


# --------------------------------------------------------------------------
# The document


def _agent_run(run: dict, campaign: dict, rank: int | None) -> dict:
    checks = campaign["checks"]
    acceptance, robustness = hidden_check_totals(run, checks)
    acceptance_total = sum(check["kind"] == "acceptance" for check in checks)
    completed = run["status"] == "completed"
    quota = run.get("quota") or {}
    return {
        "id": run["id"],
        "model": run["model"],
        "family": run["family"],
        "client": run["client"],
        "effort": run["effort"],
        "status": run["status"],
        "review": run["review"],
        "completed": completed,
        "acceptance_passed": acceptance,
        "acceptance_total": acceptance_total,
        "robustness_passed": robustness,
        "robustness_total": len(checks) - acceptance_total,
        "checks_passed": acceptance + robustness,
        "checks_total": len(checks),
        "missed_checks": [
            check["id"] for check in checks if run["checks"][check["id"]] != "passed"
        ],
        "active_seconds": run["activeSeconds"],
        "fresh_tokens": run["freshTokens"],
        "fresh_tokens_lower_bound": bool(run.get("freshTokensLowerBound")),
        "usd": (run.get("usd") or {}).get("amount"),
        "quota": {
            "five_hour_pp": quota.get("fiveHourPp"),
            "weekly_pp": quota.get("weeklyPp"),
        },
        "recorded_at": run["recordedAt"],
        "composite_score": (
            round(composite_score(run, campaign), 2) if completed else None
        ),
        "composite_rank": rank,
        "attempts": _attempts(run, campaign),
        "notes": list(run.get("notes") or []),
    }


def _attempts(run: dict, campaign: dict) -> dict | None:
    """Spread of a repeat study with at least two attempts; else None."""
    summary = attempt_summary(campaign, run)
    if summary is None or summary["count"] < 2:
        return None
    composite = summary["composite"] or {}
    passed = summary["checks_passed"] or {}

    def rounded(value: float | None) -> float | None:
        return None if value is None else round(value, 2)

    return {
        "count": summary["count"],
        "completed": summary["completed"],
        "selection": "best",
        "composite_median": rounded(composite.get("median")),
        "composite_min": rounded(composite.get("min")),
        "composite_max": rounded(composite.get("max")),
        "checks_passed_median": passed.get("median"),
        "checks_passed_min": passed.get("min"),
        "checks_passed_max": passed.get("max"),
    }


def _summary(
    model: str,
    completed: list[dict],
    not_completed: list[dict],
    attempt_counts: dict[str, int],
) -> str:
    incomplete = ", ".join(
        f"{_EFFORT_LABELS[entry['effort']]} "
        f"({_STATUS_LABELS[entry['status']].lower()})"
        for entry in not_completed
    )
    if not completed:
        text = f"{model}: no completed run."
    else:
        best = completed[0]
        count = attempt_counts.get(best["run_id"])
        chosen = f", best of {count} attempts" if count else ""
        text = (
            f"{model}: best completed run is {_EFFORT_LABELS[best['effort']]} "
            f"effort ({best['composite_score']:.2f}/100{chosen})."
        )
        if completed[1:]:

            def other(entry: dict) -> str:
                count = attempt_counts.get(entry["run_id"])
                mark = f", best of {count} attempts" if count else ""
                return (
                    f"{_EFFORT_LABELS[entry['effort']]} "
                    f"({entry['composite_score']:.2f}{mark})"
                )

            others = ", ".join(other(entry) for entry in completed[1:])
            text += f" Also completed: {others}."
    if incomplete:
        text += f" Did not complete: {incomplete}."
    return text


def _best_by_model(runs: list[dict]) -> list[dict]:
    """One entry per model; `runs` is already in composite order."""
    entries: dict[str, dict] = {}
    attempt_counts = {
        run["id"]: run["attempts"]["count"] for run in runs if run["attempts"]
    }
    for run in runs:
        entry = entries.setdefault(
            run["model"],
            {
                "model": run["model"],
                "family": run["family"],
                "client": run["client"],
                "best": None,
                "completed": [],
                "not_completed": [],
                "summary": "",
            },
        )
        if run["completed"]:
            entry["completed"].append(
                {
                    "run_id": run["id"],
                    "effort": run["effort"],
                    "composite_score": run["composite_score"],
                }
            )
        else:
            entry["not_completed"].append(
                {"run_id": run["id"], "effort": run["effort"], "status": run["status"]}
            )
    for entry in entries.values():
        if entry["completed"]:
            entry["best"] = dict(entry["completed"][0])
        entry["summary"] = _summary(
            entry["model"], entry["completed"], entry["not_completed"], attempt_counts
        )
    # Completed runs come first in `runs`, best first, so insertion order
    # already has models by best composite; models with no completed run
    # follow, sorted by name.
    ranked = [entry for entry in entries.values() if entry["best"]]
    unranked = sorted(
        (entry for entry in entries.values() if not entry["best"]),
        key=lambda entry: entry["model"],
    )
    return ranked + unranked


def build_agent_benchmarks(campaign: dict) -> dict:
    """Return the versioned agent document for a campaign snapshot."""
    ranked = sorted(
        order_completed_runs(campaign),
        key=lambda run: -composite_score(run, campaign),
    )
    runs = [_agent_run(run, campaign, rank) for rank, run in enumerate(ranked, start=1)]
    runs += [
        _agent_run(run, campaign, None)
        for run in current_runs(campaign)
        if run["status"] != "completed"
    ]
    board = campaign["board"]
    scoring = campaign["scoring"]
    semantics = campaign["semantics"]
    return {
        "$schema": _URLS["schema"],
        "schema_version": _SCHEMA_VERSION,
        "updated_at": board["updatedAt"],
        "urls": dict(_URLS),
        "about": _about(),
        "task": {
            "id": board["id"],
            "title": board["title"],
            "prompt": board["taskPrompt"],
            "time_limit_seconds": board["timeLimitSeconds"],
        },
        "checks": [
            {
                "id": check["id"],
                "kind": check["kind"],
                "description": check["description"],
            }
            for check in campaign["checks"]
        ],
        "scoring": {
            "weights": dict(scoring["weights"]),
            "token_reference": scoring["tokenReference"],
            "review_credits": dict(scoring["reviewCredits"]),
            "ranking_rule": _RANKING_RULE,
        },
        "runs": runs,
        "best_by_model": _best_by_model(runs),
        "not_run": [
            {
                "model": entry["model"],
                "family": entry["family"],
                "efforts": list(entry["efforts"]),
                "reason": entry["reason"],
            }
            for entry in campaign["notRun"]
        ],
        "local_runtimes": [
            {
                "family": runtime["family"],
                "model": runtime["model"],
                "summary": runtime["summary"],
                "parameters": [
                    {
                        "group": parameter["group"],
                        "name": parameter["name"],
                        "value": parameter["value"],
                        "source": parameter["source"],
                    }
                    for parameter in runtime["parameters"]
                ],
            }
            for runtime in campaign.get("localRuntimes", [])
        ],
        "caveats": list(campaign["limits"]),
        "semantics": {
            "fresh_tokens": semantics["freshTokens"],
            "quota": semantics["quota"],
            "usd": semantics["usd"],
        },
    }


# --------------------------------------------------------------------------
# The schema


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def agent_benchmarks_schema() -> dict:
    """Return the JSON Schema (draft 2020-12) for the agent document."""
    text = {"type": "string"}
    count = {"type": "integer", "minimum": 0}
    number = {"type": "number", "minimum": 0}
    optional_number = {"type": ["number", "null"], "minimum": 0}
    score = {"type": "number", "minimum": 0, "maximum": 100}
    optional_score = {"type": ["number", "null"], "minimum": 0, "maximum": 100}
    effort = {"enum": list(_EFFORT_LABELS)}
    status = {"enum": list(_STATUS_LABELS)}
    ranked_run = _object({"run_id": text, "effort": effort, "composite_score": score})
    run = _object(
        {
            "id": text,
            "model": text,
            "family": text,
            "client": text,
            "effort": effort,
            "status": status,
            "review": {"enum": list(_REVIEW_LABELS)},
            "completed": {"type": "boolean"},
            "acceptance_passed": count,
            "acceptance_total": count,
            "robustness_passed": count,
            "robustness_total": count,
            "checks_passed": count,
            "checks_total": count,
            "missed_checks": {"type": "array", "items": text},
            "active_seconds": number,
            "fresh_tokens": count,
            "fresh_tokens_lower_bound": {"type": "boolean"},
            "usd": optional_number,
            "quota": _object(
                {"five_hour_pp": optional_number, "weekly_pp": optional_number}
            ),
            "recorded_at": text,
            "composite_score": {
                "type": ["number", "null"],
                "minimum": 0,
                "maximum": 100,
                "description": "Null unless status is completed.",
            },
            "composite_rank": {"type": ["integer", "null"], "minimum": 1},
            "attempts": {
                "description": (
                    "Null for a single attempt. Otherwise this run is the best "
                    "of repeated attempts of its model and effort; statistics "
                    "cover the completed attempts. When none completed they "
                    "are null and the run is the newest attempt."
                ),
                "anyOf": [
                    {"type": "null"},
                    _object(
                        {
                            "count": {"type": "integer", "minimum": 2},
                            "completed": count,
                            "selection": {"const": "best"},
                            "composite_median": optional_score,
                            "composite_min": optional_score,
                            "composite_max": optional_score,
                            "checks_passed_median": optional_number,
                            "checks_passed_min": optional_number,
                            "checks_passed_max": optional_number,
                        }
                    ),
                ],
            },
            "notes": {"type": "array", "items": text},
        }
    )
    model = _object(
        {
            "model": text,
            "family": text,
            "client": text,
            "best": {"anyOf": [ranked_run, {"type": "null"}]},
            "completed": {"type": "array", "items": ranked_run},
            "not_completed": {
                "type": "array",
                "items": _object({"run_id": text, "effort": effort, "status": status}),
            },
            "summary": text,
        }
    )
    document = _object(
        {
            "$schema": {"const": _URLS["schema"]},
            "schema_version": {"const": _SCHEMA_VERSION},
            "updated_at": text,
            "urls": _object({name: {"const": url} for name, url in _URLS.items()}),
            "about": _object(
                {
                    "summary": text,
                    "points": {
                        "type": "array",
                        "minItems": 1,
                        "items": _object({"title": text, "text": text}),
                    },
                    "page": {"const": _ABOUT_PAGE},
                }
            ),
            "task": _object(
                {
                    "id": text,
                    "title": text,
                    "prompt": text,
                    "time_limit_seconds": number,
                }
            ),
            "checks": {
                "type": "array",
                "items": _object(
                    {
                        "id": text,
                        "kind": {"enum": ["acceptance", "robustness"]},
                        "description": text,
                    }
                ),
            },
            "scoring": _object(
                {
                    "weights": {"type": "object", "additionalProperties": number},
                    "token_reference": number,
                    "review_credits": {
                        "type": "object",
                        "additionalProperties": number,
                    },
                    "ranking_rule": text,
                }
            ),
            "runs": {"type": "array", "items": run},
            "best_by_model": {"type": "array", "items": model},
            "not_run": {
                "type": "array",
                "items": _object(
                    {
                        "model": text,
                        "family": text,
                        "efforts": {"type": "array", "items": effort},
                        "reason": text,
                    }
                ),
            },
            "local_runtimes": {
                "type": "array",
                "description": (
                    "Runtime settings of locally served models. A parameter's "
                    "source is run-record when the value is written in the "
                    "maid-bench evidence of each run, and machine-config when "
                    "it comes from the machine that ran the benchmark (the "
                    "model server's service configuration, or the machine's "
                    "own hardware for the GPU) and is not in the run evidence."
                ),
                "items": _object(
                    {
                        "family": text,
                        "model": text,
                        "summary": text,
                        "parameters": {
                            "type": "array",
                            "minItems": 1,
                            "items": _object(
                                {
                                    "group": text,
                                    "name": text,
                                    "value": text,
                                    "source": {"enum": list(_RUNTIME_SOURCES)},
                                }
                            ),
                        },
                    }
                ),
            },
            "caveats": {"type": "array", "items": text},
            "semantics": _object({"fresh_tokens": text, "quota": text, "usd": text}),
        }
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": _URLS["schema"],
        "title": "MAID Runner benchmarks for agents",
        "description": (
            "Current maid-bench runs with composite scores and the best "
            "completed run per model. Generated from the leaderboard snapshot."
        ),
        **document,
    }


# --------------------------------------------------------------------------
# Markdown and llms.txt


def _md(value: object) -> str:
    """Snapshot text as Markdown text: never HTML, never a table divider."""
    return escape(str(value), quote=False).replace("|", "\\|")


def _outcome(run: dict) -> str:
    if run["completed"]:
        return _REVIEW_LABELS[run["review"]]
    return _STATUS_LABELS[run["status"]]


def _run_row(run: dict) -> str:
    tokens = f"{run['fresh_tokens']:,}"
    if run["fresh_tokens_lower_bound"]:
        tokens = f"at least {tokens}"
    composite = (
        f"{run['composite_score']:.2f}"
        if run["composite_score"] is not None
        else "not scored"
    )
    cells = [
        run["model"],
        _EFFORT_LABELS[run["effort"]],
        _outcome(run),
        f"{run['checks_passed']}/{run['checks_total']}",
        composite,
        _duration(run["active_seconds"]),
        tokens,
        run["id"],
    ]
    return "| " + " | ".join(_md(cell) for cell in cells) + " |"


def _range(low: float, high: float) -> str:
    return f"{low:g} to {high:g}"


def _attempt_lines(document: dict) -> list[str]:
    repeated = [run for run in document["runs"] if run["attempts"]]
    if not repeated:
        return []
    lines = [
        "## Repeated attempts",
        "",
        "These rows are the highest-composite completed attempt of a "
        "configuration in the local repeat study. Each cloud row shows its latest run.",
        "",
    ]
    for run in repeated:
        attempts = run["attempts"]
        if attempts["composite_median"] is None:
            lines.append(
                f"- {_md(run['model'])}, {_EFFORT_LABELS[run['effort']]}: "
                f"{attempts['count']} attempts, none completed; the row is the "
                "newest attempt."
            )
            continue
        text = (
            f"- {_md(run['model'])}, {_EFFORT_LABELS[run['effort']]}: best of "
            f"{attempts['count']} attempts ({attempts['completed']} completed)."
        )
        text += (
            f" Composite median {attempts['composite_median']:.2f}, range "
            f"{attempts['composite_min']:.2f} to "
            f"{attempts['composite_max']:.2f}. Checks passed median "
            f"{attempts['checks_passed_median']:g}, range "
            f"{_range(attempts['checks_passed_min'], attempts['checks_passed_max'])}"
            f" of {run['checks_total']}."
        )
        lines.append(text)
    return [*lines, ""]


def _runtime_lines(document: dict) -> list[str]:
    lines: list[str] = []
    for runtime in document["local_runtimes"]:
        lines += [
            f"## Local model settings: {_md(runtime['model'])}",
            "",
            _md(runtime["summary"]),
            "",
            "Recorded in: Run record means the value is written in the "
            "maid-bench evidence of each run (the run record or its per-request "
            "effort receipts). Machine configuration means it comes from the "
            "machine that ran the benchmark (the model server's service "
            "configuration, or the machine's own hardware for the GPU) and is "
            "not written in the run evidence.",
            "",
            "| Setting | Group | Value | Recorded in |",
            "| --- | --- | --- | --- |",
            *(
                "| "
                + " | ".join(
                    _md(cell)
                    for cell in (
                        parameter["name"],
                        parameter["group"],
                        parameter["value"],
                        _RUNTIME_SOURCES[parameter["source"]],
                    )
                )
                + " |"
                for parameter in runtime["parameters"]
            ),
            "",
        ]
    return lines


def render_benchmarks_markdown(document: dict) -> str:
    """Return the Markdown summary of the agent document."""
    task = document["task"]
    urls = document["urls"]
    about = document["about"]
    scoring = document["scoring"]
    weights = ", ".join(
        f"{name.capitalize()} {weight:g}%"
        for name, weight in scoring["weights"].items()
    )
    lines = [
        f"# MAID benchmarks: {_md(task['title'])}",
        "",
        f"Last updated: {_md(document['updated_at'])}. Every run used the MAID "
        "workflow on one task and was graded on hidden checks. Generated from "
        f"the leaderboard at {urls['page']}.",
        "",
        "## What the MAID Benchmark is",
        "",
        _md(about["summary"]),
        "",
        *(
            f"- **{_md(point['title'])}** {_md(point['text'])}"
            for point in about["points"]
        ),
        "",
        f"Source: {about['page']}",
        "",
        "## Best configuration per model",
        "",
        *(f"- {_md(entry['summary'])}" for entry in document["best_by_model"]),
        "",
        "## Current runs",
        "",
        "| Model | Effort | Outcome | Checks | Composite | Active time "
        "| Fresh tokens | Run id |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        *(_run_row(run) for run in document["runs"]),
        "",
        *_attempt_lines(document),
        *_runtime_lines(document),
        "## Scoring",
        "",
        f"Composite score out of 100. Weights: {weights}.",
        "",
        _md(scoring["ranking_rule"]),
        "",
        "## Limits",
        "",
        *(f"- {_md(caveat)}" for caveat in document["caveats"]),
        "",
        "## Task",
        "",
        _md(task["prompt"]),
        "",
        "## Links",
        "",
        f"- Leaderboard page: {urls['page']}",
        f"- JSON document: {urls['json']}",
        f"- JSON Schema: {urls['schema']}",
        f"- For AI agents: {urls['agents']}",
        "",
    ]
    return "\n".join(lines)


def render_llms_txt(document: dict) -> str:
    """Return llms.txt for the site in the llmstxt.org layout."""
    urls = document["urls"]
    title = document["task"]["title"]
    lines = [
        "# MAID Runner",
        "",
        "> MAID Runner validates AI-written code against a manifest: a "
        "machine-checked contract that declares a change's goal, the files it "
        "may touch, and the commands that verify it. This site also publishes "
        f"maid-bench results for coding agents on the {title} task.",
        "",
        f"Canonical site: {_SITE}/",
        "",
        "## Benchmarks",
        "",
        f"Last updated: {document['updated_at']}.",
        "",
        document["about"]["summary"],
        "",
        *(
            [
                "Some rows are the best of repeated attempts of one model and "
                "effort; the Markdown and JSON give the attempt count, median, "
                "and range for those rows.",
                "",
            ]
            if any(run["attempts"] for run in document["runs"])
            else []
        ),
        f"- [Benchmark summary in Markdown]({urls['markdown']}): Best "
        "configuration per model, every current run, scoring, and limits.",
        f"- [Benchmark data in JSON]({urls['json']}): Current runs with "
        "composite scores, ranks, and best_by_model.",
        f"- [JSON Schema]({urls['schema']}): Contract for the JSON document.",
        f"- [Leaderboard page]({urls['page']}): Charts and full tables.",
        "",
        "## Best configuration per model",
        "",
        document["scoring"]["ranking_rule"],
        "",
        *(f"- {entry['summary']}" for entry in document["best_by_model"]),
        "",
        "## Machine access",
        "",
        f"- [For AI agents]({urls['agents']}): Contracts, tools, and the "
        "safety boundary.",
        f"- [MCP endpoint]({urls['mcp']}): Stateless Streamable HTTP MCP "
        f"(POST only) exposing {_TOOL_NAMES[0]} and {_TOOL_NAMES[1]}.",
        f"- Browser tools (WebMCP): pages register {_TOOL_NAMES[0]} and "
        f"{_TOOL_NAMES[1]} through document.modelContext when available.",
        f"- [This file]({urls['llms']})",
        "",
        "## Project",
        "",
        f"- [Home]({_SITE}/): What MAID Runner is and how to install it.",
        "- [Source](https://github.com/mamertofabian/maid-runner): Code, "
        "documentation, and issues.",
        "- [Package](https://pypi.org/project/maid-runner/): maid-runner on PyPI.",
        "",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Writing the files


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _json(value: dict) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _agent_contents(campaign: dict) -> tuple[dict, dict[str, str]]:
    """Return the document and every generated file's text, in memory."""
    document = build_agent_benchmarks(campaign)
    return document, {
        _LLMS_PATH: render_llms_txt(document),
        _MARKDOWN_PATH: render_benchmarks_markdown(document),
        _JSON_PATH: _json(document),
        _SCHEMA_PATH: _json(agent_benchmarks_schema()),
    }


def _write_contents(website_dir: Path, contents: dict[str, str]) -> None:
    for relative, content in contents.items():
        _write(website_dir / relative, content)


def update_agent_surfaces(website_dir: Path) -> dict:
    """Validate the snapshot and rewrite every generated agent file."""
    snapshot = website_dir / _SNAPSHOT_PATH
    campaign = json.loads(snapshot.read_text(encoding="utf-8"))
    validate_benchmark_campaign(campaign)
    # Build everything before the first write: a failure writes nothing.
    document, contents = _agent_contents(campaign)
    _write_contents(website_dir, contents)
    return document
