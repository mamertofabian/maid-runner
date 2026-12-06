"""Behavioral tests for the generated agent surfaces of https://maidrunner.dev/.

An AI agent asked "which effort is best for model X on MAID Runner?" reads
llms.txt, benchmarks.md, or agents/benchmarks.json instead of the 226 KB
leaderboard page. All of them are generated from the leaderboard snapshot,
so these tests drive the generator with a small synthetic board, then check
the committed files against the committed snapshot and the hand-written
pages that point agents at them.
"""

import contextlib
import copy
import functools
import http.server
import json
import re
import subprocess
import sys
import tempfile
import threading
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
AGENTS_PAGE = WEBSITE / "agents" / "index.html"
BENCHMARKS_PAGE = WEBSITE / "benchmarks" / "index.html"
HOMEPAGE = WEBSITE / "index.html"
SITE = "https://maidrunner.dev"
GENERATED = (
    "llms.txt",
    "benchmarks.md",
    "agents/benchmarks.json",
    "agents/benchmarks.schema.json",
)
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"
CHECK_IDS = ("H1", "H2", "R1", "R2")


def _run(
    run_id: str,
    family: str,
    model: str,
    effort: str,
    *,
    failed: tuple[str, ...] = (),
    status: str = "completed",
    review: str = "ready",
    attempt: str = "single",
    current: bool = True,
    recorded: str = "2026-11-28T10:00:00Z",
    seconds: float = 600.0,
    tokens: int = 100000,
    lower_bound: bool = False,
    usd: float | None = 2.5,
    quota: tuple[float | None, float | None] = (10, 1),
    notes: tuple[str, ...] = (),
) -> dict:
    client = {"claude": "Claude Code", "gemini": "Antigravity CLI", "gpt": "Codex CLI"}
    return {
        "id": run_id,
        "family": family,
        "client": client[family],
        "model": model,
        "effort": effort,
        "attempt": attempt,
        "current": current,
        "recordedAt": recorded,
        "status": status,
        "review": review,
        "checks": {
            check: ("failed" if check in failed else "passed") for check in CHECK_IDS
        },
        "activeSeconds": seconds,
        "freshTokens": tokens,
        "freshTokensLowerBound": lower_bound,
        "quota": {"fiveHourPp": quota[0], "weeklyPp": quota[1]},
        "usd": {
            "amount": usd,
            "source": "claude-cli-list-cost" if usd is not None else None,
        },
        "notes": list(notes),
        "sourceRunId": f"source-{run_id}",
    }


def _campaign(runs: list[dict]) -> dict:
    return {
        "semantics": {
            "source": "Synthetic snapshot for agent-surface tests.",
            "refresh": "Not refreshed.",
            "freshTokens": "Lead-agent uncached input plus output.",
            "quota": "Meters differ by provider.",
            "usd": "A missing amount is shown as not reported.",
        },
        "board": {
            "id": "synthetic",
            "title": "Synthetic Task",
            "updatedAt": "2026-12-03",
            "taskPrompt": "Do the synthetic task.",
            "baselineCommit": "0" * 40,
            "timeLimitSeconds": 3600,
            "videoUrl": "https://example.com/video",
        },
        "checks": [
            {
                "id": "H1",
                "kind": "acceptance",
                "baseline": "fail",
                "description": "First acceptance check.",
            },
            {
                "id": "H2",
                "kind": "acceptance",
                "baseline": "pass",
                "description": "Second acceptance check.",
            },
            {
                "id": "R1",
                "kind": "robustness",
                "baseline": "fail",
                "description": "First robustness check.",
            },
            {
                "id": "R2",
                "kind": "robustness",
                "baseline": "pass",
                "description": "Second robustness check.",
            },
        ],
        "scoring": {
            "weights": {
                "acceptance": 60,
                "robustness": 20,
                "review": 10,
                "duration": 6,
                "tokens": 4,
            },
            "tokenReference": 200000,
            "reviewCredits": {
                "ready": 10,
                "ready-invalid-journal": 8,
                "fixed-after-final-review": 8,
                "changes-requested": 5,
                "implementation-review-interrupted": 5,
                "plan-review-only": 2,
                "none": 0,
            },
        },
        "runs": runs,
        "publishedComparison": [],
        "notRun": [
            {
                "family": "gpt",
                "model": "Model Beta",
                "efforts": ["high"],
                "reason": "Planned but not run.",
            }
        ],
        "limits": [
            "Synthetic limit one: a single run per configuration.",
            "Synthetic limit two | with a pipe.",
        ],
    }


def _board() -> dict:
    """Model Alpha has two completed efforts and one timeout; Model Beta has
    one completed run without a reported cost; Model Gamma never completed."""
    return _campaign(
        [
            # Slower and missing R2, but listed first in the snapshot: the
            # document must order by composite, not by snapshot position.
            _run(
                "alpha-medium",
                "claude",
                "Model Alpha",
                "medium",
                failed=("R2",),
                seconds=900.0,
                tokens=50000,
                usd=4.0,
            ),
            # 60 + 20 + 10 + 6 * (1 - 600/3600) + 4 * 200000/300000 = 97.67
            _run("alpha-low", "claude", "Model Alpha", "low", usd=2.5),
            # Passed every check before the time limit stopped it.
            _run(
                "alpha-high",
                "claude",
                "Model Alpha",
                "high",
                status="timed-out",
                review="implementation-review-interrupted",
                seconds=3600.0,
                tokens=300000,
                lower_bound=True,
                usd=None,
                notes=("Stopped at the 60 minute limit.",),
            ),
            # Replaced by alpha-low: must not appear anywhere.
            _run(
                "alpha-low-first",
                "claude",
                "Model Alpha",
                "low",
                attempt="first",
                current=False,
                status="quota-exhausted",
                review="none",
                recorded="2026-11-27T10:00:00Z",
            ),
            _run(
                "beta-medium",
                "gpt",
                "Model Beta",
                "medium",
                failed=("H2",),
                review="fixed-after-final-review",
                seconds=300.0,
                tokens=80000,
                usd=None,
                quota=(None, None),
            ),
            _run(
                "gamma-max",
                "gemini",
                "Model Gamma",
                "max",
                failed=("H1", "R1"),
                status="quota-exhausted",
                review="plan-review-only",
                usd=None,
            ),
        ]
    )


def _document(campaign: dict | None = None) -> dict:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    return build_agent_benchmarks(campaign if campaign is not None else _board())


def _runs_by_id(document: dict) -> dict[str, dict]:
    return {run["id"]: run for run in document["runs"]}


def _models(document: dict) -> dict[str, dict]:
    return {entry["model"]: entry for entry in document["best_by_model"]}


def _snapshot() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _website_copy(directory: Path, campaign: dict) -> Path:
    website = directory / "website"
    (website / "data").mkdir(parents=True)
    (website / "benchmarks").mkdir()
    (website / "data" / SNAPSHOT.name).write_text(
        json.dumps(campaign), encoding="utf-8"
    )
    (website / "benchmarks" / "index.html").write_text(
        f"<main>{START}\n<p>stale</p>\n{END}</main>", encoding="utf-8"
    )
    return website


# --------------------------------------------------------------------------
# The document


def test_document_gives_completed_runs_a_two_decimal_composite_and_rank() -> None:
    from scripts.render_benchmarks_page import composite_score

    campaign = _board()

    document = _document(campaign)

    runs = _runs_by_id(document)
    assert runs["alpha-low"]["composite_score"] == 97.67
    assert runs["alpha-low"]["composite_rank"] == 1
    source = {run["id"]: run for run in campaign["runs"]}
    completed = [run for run in document["runs"] if run["completed"]]
    assert [run["id"] for run in completed] == [
        "alpha-low",
        "alpha-medium",
        "beta-medium",
    ]
    for rank, run in enumerate(completed, start=1):
        expected = round(composite_score(source[run["id"]], campaign), 2)
        assert run["composite_score"] == expected
        assert run["composite_rank"] == rank
        assert run["status"] == "completed"


def test_document_leaves_incomplete_runs_unscored_and_unranked() -> None:
    document = _document()

    runs = _runs_by_id(document)
    for run_id, status in (
        ("alpha-high", "timed-out"),
        ("gamma-max", "quota-exhausted"),
    ):
        run = runs[run_id]
        assert run["completed"] is False
        assert run["status"] == status
        assert run["composite_score"] is None
        assert run["composite_rank"] is None
    # Incomplete runs follow every completed run.
    flags = [run["completed"] for run in document["runs"]]
    assert flags == sorted(flags, reverse=True)
    assert runs["alpha-high"]["fresh_tokens_lower_bound"] is True
    assert runs["alpha-high"]["notes"] == ["Stopped at the 60 minute limit."]


def test_document_lists_only_current_runs() -> None:
    document = _document()

    assert sorted(_runs_by_id(document)) == [
        "alpha-high",
        "alpha-low",
        "alpha-medium",
        "beta-medium",
        "gamma-max",
    ]
    assert "alpha-low-first" not in json.dumps(document)


def test_document_reports_check_totals_and_missed_checks() -> None:
    document = _document()

    runs = _runs_by_id(document)
    medium = runs["alpha-medium"]
    assert (medium["acceptance_passed"], medium["acceptance_total"]) == (2, 2)
    assert (medium["robustness_passed"], medium["robustness_total"]) == (1, 2)
    assert (medium["checks_passed"], medium["checks_total"]) == (3, 4)
    assert medium["missed_checks"] == ["R2"]
    assert runs["alpha-low"]["missed_checks"] == []
    assert runs["gamma-max"]["missed_checks"] == ["H1", "R1"]
    assert runs["gamma-max"]["checks_passed"] == 2
    assert [check["id"] for check in document["checks"]] == list(CHECK_IDS)
    assert document["checks"][0] == {
        "id": "H1",
        "kind": "acceptance",
        "description": "First acceptance check.",
    }


def test_document_reports_missing_cost_and_quota_as_null() -> None:
    document = _document()

    runs = _runs_by_id(document)
    assert runs["alpha-low"]["usd"] == 2.5
    assert runs["alpha-low"]["quota"] == {"five_hour_pp": 10, "weekly_pp": 1}
    assert runs["beta-medium"]["usd"] is None
    assert runs["beta-medium"]["quota"] == {"five_hour_pp": None, "weekly_pp": None}
    assert runs["beta-medium"]["active_seconds"] == 300.0
    assert runs["beta-medium"]["fresh_tokens"] == 80000
    assert runs["beta-medium"]["client"] == "Codex CLI"
    assert runs["beta-medium"]["recorded_at"] == "2026-11-28T10:00:00Z"


def test_best_by_model_picks_highest_composite_completed_run() -> None:
    document = _document()

    models = _models(document)
    alpha = models["Model Alpha"]
    assert alpha["family"] == "claude"
    assert alpha["client"] == "Claude Code"
    assert alpha["best"] == {
        "run_id": "alpha-low",
        "effort": "low",
        "composite_score": 97.67,
    }
    assert [entry["run_id"] for entry in alpha["completed"]] == [
        "alpha-low",
        "alpha-medium",
    ]
    scores = [entry["composite_score"] for entry in alpha["completed"]]
    assert scores == sorted(scores, reverse=True)
    # Models are ordered by their best composite; no completed run goes last.
    assert [entry["model"] for entry in document["best_by_model"]] == [
        "Model Alpha",
        "Model Beta",
        "Model Gamma",
    ]


def test_best_by_model_lists_incomplete_efforts_with_status() -> None:
    document = _document()

    alpha = _models(document)["Model Alpha"]
    assert alpha["not_completed"] == [
        {"run_id": "alpha-high", "effort": "high", "status": "timed-out"}
    ]
    assert "alpha-high" not in [entry["run_id"] for entry in alpha["completed"]]


def test_best_by_model_says_when_a_model_has_no_completed_run() -> None:
    document = _document()

    gamma = _models(document)["Model Gamma"]
    assert gamma["best"] is None
    assert gamma["completed"] == []
    assert gamma["not_completed"] == [
        {"run_id": "gamma-max", "effort": "max", "status": "quota-exhausted"}
    ]
    assert "Model Gamma" in gamma["summary"]
    assert "no completed run" in gamma["summary"].lower()
    assert not re.search(r"\d+\.\d{2}", gamma["summary"])


def test_best_by_model_summary_names_best_effort_and_score() -> None:
    document = _document()

    models = _models(document)
    alpha = models["Model Alpha"]["summary"]
    assert alpha.startswith("Model Alpha")
    # Best effort and its score come before the runner-up.
    assert alpha.index("Low") < alpha.index("97.67") < alpha.index("Medium")
    assert f"{models['Model Alpha']['completed'][1]['composite_score']:.2f}" in alpha
    # The timed-out effort is named with its status, after the completed ones.
    assert alpha.index("Medium") < alpha.index("High")
    assert "timed out" in alpha.lower()
    beta = models["Model Beta"]["summary"]
    assert "Medium" in beta
    assert f"{models['Model Beta']['best']['composite_score']:.2f}" in beta


def test_document_carries_caveats_scoring_and_urls() -> None:
    campaign = _board()

    document = _document(campaign)

    assert document["schema_version"] == "1"
    assert document["$schema"] == f"{SITE}/agents/benchmarks.schema.json"
    assert document["updated_at"] == "2026-12-03"
    assert document["urls"] == {
        "page": f"{SITE}/benchmarks/",
        "json": f"{SITE}/agents/benchmarks.json",
        "schema": f"{SITE}/agents/benchmarks.schema.json",
        "markdown": f"{SITE}/benchmarks.md",
        "agents": f"{SITE}/agents/",
        "mcp": f"{SITE}/api/mcp",
        "llms": f"{SITE}/llms.txt",
    }
    assert document["task"] == {
        "id": "synthetic",
        "title": "Synthetic Task",
        "prompt": "Do the synthetic task.",
        "time_limit_seconds": 3600,
    }
    assert document["caveats"] == campaign["limits"]
    scoring = document["scoring"]
    assert scoring["weights"] == campaign["scoring"]["weights"]
    assert scoring["token_reference"] == 200000
    assert scoring["review_credits"] == campaign["scoring"]["reviewCredits"]
    assert "completed" in scoring["ranking_rule"]
    assert "composite" in scoring["ranking_rule"]
    assert document["semantics"] == {
        "fresh_tokens": "Lead-agent uncached input plus output.",
        "quota": "Meters differ by provider.",
        "usd": "A missing amount is shown as not reported.",
    }
    assert document["not_run"] == [
        {
            "model": "Model Beta",
            "family": "gpt",
            "efforts": ["high"],
            "reason": "Planned but not run.",
        }
    ]


# --------------------------------------------------------------------------
# The schema


def test_document_validates_against_its_schema() -> None:
    import jsonschema
    from scripts.render_agent_surfaces import agent_benchmarks_schema

    schema = agent_benchmarks_schema()

    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == f"{SITE}/agents/benchmarks.schema.json"
    jsonschema.validate(_document(), schema, cls=jsonschema.Draft202012Validator)
    jsonschema.validate(
        _document(_snapshot()), schema, cls=jsonschema.Draft202012Validator
    )


def test_schema_rejects_unknown_fields_and_scored_incomplete_shape() -> None:
    import jsonschema
    from scripts.render_agent_surfaces import agent_benchmarks_schema

    validator = jsonschema.Draft202012Validator(agent_benchmarks_schema())
    document = _document()

    extra_top = {**copy.deepcopy(document), "surprise": True}
    extra_run = copy.deepcopy(document)
    extra_run["runs"][0]["surprise"] = True
    extra_model = copy.deepcopy(document)
    extra_model["best_by_model"][0]["surprise"] = True
    missing = copy.deepcopy(document)
    del missing["runs"][0]["composite_score"]
    wrong_type = copy.deepcopy(document)
    wrong_type["runs"][0]["composite_score"] = "97.67"
    wrong_version = {**copy.deepcopy(document), "schema_version": "2"}

    assert validator.is_valid(document)
    for broken in (
        extra_top,
        extra_run,
        extra_model,
        missing,
        wrong_type,
        wrong_version,
    ):
        assert not validator.is_valid(broken)


# --------------------------------------------------------------------------
# Markdown and llms.txt


def _runs_table(markdown: str) -> list[list[str]]:
    """Cells of the current-runs table: header, separator, then one row per run."""
    lines = markdown.splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.startswith("| Model |")
    )
    table = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        cells = re.split(r"(?<!\\)\|", line.strip().strip("|"))
        table.append([cell.strip() for cell in cells])
    return table


def test_markdown_states_best_configuration_runs_and_caveats() -> None:
    from scripts.render_agent_surfaces import render_benchmarks_markdown

    document = _document()

    markdown = render_benchmarks_markdown(document)

    assert markdown.startswith("# ")
    assert "Synthetic Task" in markdown.splitlines()[0]
    assert "2026-12-03" in markdown
    for entry in document["best_by_model"]:
        assert entry["summary"] in markdown
    assert "Synthetic limit one: a single run per configuration." in markdown
    rows = _runs_table(markdown)
    assert rows[0] == [
        "Model",
        "Effort",
        "Outcome",
        "Checks",
        "Composite",
        "Active time",
        "Fresh tokens",
        "Run id",
    ]
    body = {cells[-1]: cells for cells in rows[2:]}
    assert list(body) == [run["id"] for run in document["runs"]]
    for run in document["runs"]:
        cells = body[run["id"]]
        assert cells[0] == run["model"]
        assert cells[3] == f"{run['checks_passed']}/{run['checks_total']}"
        if run["completed"]:
            assert cells[4] == f"{run['composite_score']:.2f}"
        else:
            assert cells[4] == "not scored"
    assert body["alpha-low"][1] == "Low"
    assert body["alpha-high"][2].lower() == "timed out"
    assert body["alpha-high"][6] == "at least 300,000"
    assert body["alpha-low"][5] == "10m 00s"
    lowered = markdown.lower()
    for name, weight in document["scoring"]["weights"].items():
        assert re.search(rf"{name}\D{{0,12}}{weight}\b", lowered), name
    assert document["scoring"]["ranking_rule"] in markdown
    assert f"{SITE}/agents/benchmarks.json" in markdown
    assert f"{SITE}/benchmarks/" in markdown
    assert markdown.endswith("\n")


def test_markdown_escapes_table_pipes_and_has_no_html() -> None:
    from scripts.render_agent_surfaces import render_benchmarks_markdown

    campaign = _board()
    campaign["runs"][1]["model"] = "Model <b>Al|pha</b>"
    campaign["runs"][0]["model"] = "Model <b>Al|pha</b>"
    campaign["runs"][2]["model"] = "Model <b>Al|pha</b>"
    campaign["runs"][3]["model"] = "Model <b>Al|pha</b>"

    markdown = render_benchmarks_markdown(_document(campaign))

    rows = _runs_table(markdown)
    assert len(rows) == 2 + 5
    for cells in rows:
        assert len(cells) == len(rows[0])
    assert "Al\\|pha" in markdown
    assert "<b>" not in markdown
    assert "&lt;b&gt;" in markdown


def test_llms_txt_links_machine_access_and_answers_per_model() -> None:
    from scripts.render_agent_surfaces import render_llms_txt

    document = _document()

    text = render_llms_txt(document)

    lines = text.splitlines()
    assert lines[0] == "# MAID Runner"
    assert next(line for line in lines[1:] if line.strip()).startswith("> ")
    for url in document["urls"].values():
        assert f"({url})" in text or url in text
    for link in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        assert link.startswith("https://")
    assert "get_maid_benchmarks" in text
    assert "recommend_benchmark_config" in text
    assert "2026-12-03" in text
    for entry in document["best_by_model"]:
        assert entry["summary"] in text
    assert any(line.startswith("## ") for line in lines)
    assert text.endswith("\n")


# --------------------------------------------------------------------------
# Writing the files


def test_update_agent_surfaces_writes_all_files_idempotently() -> None:
    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
        render_benchmarks_markdown,
        render_llms_txt,
        update_agent_surfaces,
    )

    campaign = _board()
    with tempfile.TemporaryDirectory() as directory:
        website = _website_copy(Path(directory), campaign)

        returned = update_agent_surfaces(website)
        first = {name: (website / name).read_bytes() for name in GENERATED}
        update_agent_surfaces(website)
        second = {name: (website / name).read_bytes() for name in GENERATED}

    document = build_agent_benchmarks(campaign)
    assert returned == document
    assert json.loads(first["agents/benchmarks.json"]) == document
    assert json.loads(first["agents/benchmarks.schema.json"]) == (
        agent_benchmarks_schema()
    )
    assert first["benchmarks.md"].decode() == render_benchmarks_markdown(document)
    assert first["llms.txt"].decode() == render_llms_txt(document)
    assert first == second
    for content in first.values():
        assert content.endswith(b"\n")


def test_update_agent_surfaces_refuses_an_invalid_snapshot() -> None:
    from scripts.render_agent_surfaces import update_agent_surfaces

    campaign = _board()
    campaign["scoring"]["weights"]["tokens"] = 5  # weights no longer sum to 100
    with tempfile.TemporaryDirectory() as directory:
        website = _website_copy(Path(directory), campaign)

        with pytest.raises(ValueError):
            update_agent_surfaces(website)

        written = [name for name in GENERATED if (website / name).exists()]
    assert written == []


def test_update_benchmarks_page_writes_nothing_when_the_snapshot_is_invalid() -> None:
    from scripts.render_benchmarks_page import update_benchmarks_page

    campaign = _board()
    campaign["runs"][0]["review"] = "unheard-of"
    with tempfile.TemporaryDirectory() as directory:
        website = _website_copy(Path(directory), campaign)
        (website / "agents").mkdir()
        (website / "agents" / "benchmarks.json").write_text("{}", encoding="utf-8")
        page_before = (website / "benchmarks" / "index.html").read_text(
            encoding="utf-8"
        )

        with pytest.raises(ValueError):
            update_benchmarks_page(website)

        page_after = (website / "benchmarks" / "index.html").read_text(encoding="utf-8")
        stale = (website / "agents" / "benchmarks.json").read_text(encoding="utf-8")
        present = [name for name in GENERATED if (website / name).exists()]
    assert page_after == page_before
    assert stale == "{}"
    assert present == ["agents/benchmarks.json"]


def test_render_command_keeps_the_published_site_current() -> None:
    # The documented refresh command must run as a script (not only as an
    # imported module) and find nothing to change in the committed files.
    paths = [BENCHMARKS_PAGE, *(WEBSITE / name for name in GENERATED)]
    before = {path: path.read_bytes() for path in paths}

    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "render_benchmarks_page.py")],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
    )

    assert completed.returncode == 0, completed.stderr
    assert {path: path.read_bytes() for path in paths} == before
    for name in GENERATED:
        assert name in completed.stdout


def test_update_benchmarks_page_refreshes_agent_surfaces() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks
    from scripts.render_benchmarks_page import update_benchmarks_page

    campaign = _board()
    with tempfile.TemporaryDirectory() as directory:
        website = _website_copy(Path(directory), campaign)
        (website / "agents").mkdir()
        (website / "agents" / "benchmarks.json").write_text("{}", encoding="utf-8")

        update_benchmarks_page(website)

        page = (website / "benchmarks" / "index.html").read_text(encoding="utf-8")
        published = json.loads(
            (website / "agents" / "benchmarks.json").read_text(encoding="utf-8")
        )
        present = [name for name in GENERATED if (website / name).exists()]
    assert "<p>stale</p>" not in page
    assert published == build_agent_benchmarks(campaign)
    assert present == list(GENERATED)


# --------------------------------------------------------------------------
# The published site


def test_published_agent_files_match_the_snapshot() -> None:
    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
        render_benchmarks_markdown,
        render_llms_txt,
    )

    document = build_agent_benchmarks(_snapshot())

    published = json.loads(
        (WEBSITE / "agents" / "benchmarks.json").read_text(encoding="utf-8")
    )
    schema = json.loads(
        (WEBSITE / "agents" / "benchmarks.schema.json").read_text(encoding="utf-8")
    )
    assert published == document
    assert schema == agent_benchmarks_schema()
    assert (WEBSITE / "benchmarks.md").read_text(
        encoding="utf-8"
    ) == render_benchmarks_markdown(document)
    assert (WEBSITE / "llms.txt").read_text(encoding="utf-8") == render_llms_txt(
        document
    )


def test_published_document_answers_the_fable_question() -> None:
    from scripts.render_benchmarks_page import composite_score

    snapshot = _snapshot()
    published = json.loads(
        (WEBSITE / "agents" / "benchmarks.json").read_text(encoding="utf-8")
    )
    fable_runs = [
        run
        for run in snapshot["runs"]
        if run["current"] and run["model"] == "Claude Fable 5.2"
    ]
    completed = [run for run in fable_runs if run["status"] == "completed"]
    best = max(completed, key=lambda run: composite_score(run, snapshot))

    entry = _models(published)["Claude Fable 5.2"]

    assert entry["best"]["run_id"] == best["id"]
    assert entry["best"]["effort"] == best["effort"]
    assert entry["best"]["composite_score"] == round(composite_score(best, snapshot), 2)
    assert len(entry["completed"]) == len(completed)
    assert len(entry["not_completed"]) == len(fable_runs) - len(completed)
    llms = (WEBSITE / "llms.txt").read_text(encoding="utf-8")
    markdown = (WEBSITE / "benchmarks.md").read_text(encoding="utf-8")
    assert entry["summary"] in llms
    assert entry["summary"] in markdown


def test_robots_txt_allows_named_ai_crawlers() -> None:
    robots = (WEBSITE / "robots.txt").read_text(encoding="utf-8")

    groups = [group.strip().splitlines() for group in robots.split("\n\n")]
    allowed = {
        line.split(":", 1)[1].strip()
        for group in groups
        if "Allow: /" in group
        for line in group
        if line.lower().startswith("user-agent:")
    }
    assert {
        "OAI-SearchBot",
        "ChatGPT-User",
        "GPTBot",
        "Claude-SearchBot",
        "Claude-User",
        "ClaudeBot",
        "PerplexityBot",
        "Googlebot",
        "Bingbot",
        "*",
    } <= allowed
    assert "Disallow" not in robots
    assert f"Sitemap: {SITE}/sitemap.xml" in robots


class _Head(HTMLParser):
    """Collects <link>, <script> attributes, anchors, and JSON-LD bodies."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict] = []
        self.scripts: list[dict] = []
        self.anchors: list[dict] = []
        self.json_ld: list[str] = []
        self.headings: list[tuple[str, str]] = []
        self._capture: str | None = None
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = dict(attrs)
        if tag == "link":
            self.links.append(attributes)
        elif tag == "a":
            self.anchors.append(attributes)
        elif tag == "script":
            self.scripts.append(attributes)
            if attributes.get("type") == "application/ld+json":
                self._capture, self._buffer = "ld", []
        elif tag in ("h1", "h2"):
            self._capture, self._buffer = tag, []

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._capture == "ld":
            self.json_ld.append("".join(self._buffer))
            self._capture = None
        elif tag in ("h1", "h2") and self._capture == tag:
            self.headings.append((tag, " ".join("".join(self._buffer).split())))
            self._capture = None


def _parse(path: Path) -> _Head:
    parser = _Head()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def test_benchmarks_page_head_describes_the_dataset_for_agents() -> None:
    page = _parse(BENCHMARKS_PAGE)
    head = BENCHMARKS_PAGE.read_text(encoding="utf-8").split("</head>", 1)[0]

    alternates = {
        link.get("type"): link.get("href")
        for link in page.links
        if link.get("rel") == "alternate"
    }
    assert alternates["application/json"] == "/agents/benchmarks.json"
    assert alternates["text/markdown"] == "/benchmarks.md"
    assert len(page.json_ld) == 1
    assert "application/ld+json" in head
    dataset = json.loads(page.json_ld[0])
    assert dataset["@context"] == "https://schema.org"
    assert dataset["@type"] == "Dataset"
    assert dataset["url"] == f"{SITE}/benchmarks/"
    assert dataset["name"] and dataset["description"]
    distributions = {
        entry["encodingFormat"]: entry["contentUrl"]
        for entry in dataset["distribution"]
    }
    assert distributions == {
        "application/json": f"{SITE}/agents/benchmarks.json",
        "text/markdown": f"{SITE}/benchmarks.md",
    }
    # Numbers live in the generated files, not in hand-written structured data.
    assert not re.search(r"\d+\.\d{2}", page.json_ld[0])


def test_agents_page_documents_contracts_tools_and_safety() -> None:
    page = _parse(AGENTS_PAGE)
    markup = AGENTS_PAGE.read_text(encoding="utf-8")
    text = " ".join(re.sub(r"<[^>]+>", " ", markup).split())

    assert [title for tag, title in page.headings if tag == "h1"] == [
        "MAID Runner for AI agents"
    ]
    hrefs = {anchor.get("href") for anchor in page.anchors}
    assert {
        "/llms.txt",
        "/benchmarks.md",
        "/agents/benchmarks.json",
        "/agents/benchmarks.schema.json",
        "/benchmarks/",
    } <= hrefs
    assert f"{SITE}/api/mcp" in text
    assert "POST" in text
    assert text.count("get_maid_benchmarks") >= 2
    assert text.count("recommend_benchmark_config") >= 2
    assert "document.modelContext" in text
    lowered = text.lower()
    for phrase in ("read-only", "no repository access", "never submit"):
        assert phrase in lowered
    assert {"href": "/styles.css", "rel": "stylesheet"}.items() <= next(
        link for link in page.links if link.get("rel") == "stylesheet"
    ).items()
    assert any(
        link.get("rel") == "canonical" and link.get("href") == f"{SITE}/agents/"
        for link in page.links
    )
    sources = [script.get("src") for script in page.scripts]
    assert "/agent-tools.js" in sources
    assert "/script.js" in sources
    # The page documents contracts; benchmark numbers stay in generated files.
    assert not re.search(r"\b\d{2}\.\d{2}\b", text)


def test_site_pages_link_to_the_agents_page() -> None:
    for path in (HOMEPAGE, BENCHMARKS_PAGE):
        page = _parse(path)
        footer = path.read_text(encoding="utf-8").split('<footer class="site-footer">')[
            1
        ]

        assert 'href="/agents/"' in footer, path.name
        assert "/agent-tools.js" in [script.get("src") for script in page.scripts]
        tool_script = next(s for s in page.scripts if s.get("src") == "/agent-tools.js")
        assert "defer" in tool_script, path.name


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


_TYPE_AND_OVERFLOW = """
() => {
  const sizes = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!node.textContent.trim()) continue;
    const element = node.parentElement;
    const style = getComputedStyle(element);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (!element.getClientRects().length) continue;
    sizes.push(parseFloat(style.fontSize));
  }
  return {
    smallest: Math.min(...sizes),
    count: sizes.length,
    viewport: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
  };
}
"""


def test_agents_page_keeps_type_floor_without_horizontal_scroll() -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    results = {}
    statuses = {}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width in (280, 390, 820, 1440):
                    context = browser.new_context(
                        viewport={"width": width, "height": 900}
                    )
                    context.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if route.request.url.startswith(origin)
                            else route.abort()
                        ),
                    )
                    page = context.new_page()
                    response = page.goto(origin + "/agents/", wait_until="load")
                    statuses[width] = response.status if response else None
                    results[width] = page.evaluate(_TYPE_AND_OVERFLOW)
                    context.close()
            finally:
                browser.close()
    finally:
        with contextlib.suppress(Exception):
            server.shutdown()
        server.server_close()

    for width, result in results.items():
        assert statuses[width] == 200, width
        assert result["count"] > 20, width
        assert result["smallest"] >= 12, width
        assert result["scrollWidth"] <= result["viewport"], width
