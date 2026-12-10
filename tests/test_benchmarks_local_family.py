"""Behavioral tests for the local model family on /benchmarks/.

A local model (Qwen through OpenCode and llama.cpp) joins the board as a
fourth family. Unlike the cloud rows it has repeated attempts per effort: the
board row is the highest-composite attempt and says so ("best of N
attempts"), every attempt stays listed, and the runtime settings that can
change a local result are published with where each one is recorded. These
tests drive validation, selection, and rendering with small synthetic boards,
then check the published snapshot, page, and stylesheet.
"""

import contextlib
import functools
import http.server
import json
import subprocess
import threading
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
PAGE = WEBSITE / "benchmarks" / "index.html"
HOME = WEBSITE / "index.html"
STYLES = WEBSITE / "styles.css"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
HARNESS = ROOT / "tests" / "support" / "agent_tools_harness.cjs"
CHECK_IDS = ("H1", "H2", "R1", "R2")
CLIENTS = {
    "claude": "Claude Code",
    "gemini": "Antigravity CLI",
    "gpt": "Codex CLI",
    "qwen": "OpenCode",
}
LOCAL_MODEL = "Local Q"


def _run(
    run_id: str,
    family: str = "qwen",
    *,
    failed: tuple[str, ...] = (),
    status: str = "completed",
    review: str = "ready",
    current: bool = True,
    attempt: str = "single",
    effort: str = "low",
    model: str = LOCAL_MODEL,
    recorded: str = "2026-12-07T10:00:00Z",
    seconds: float = 600.0,
    tokens: int = 100000,
) -> dict:
    return {
        "id": run_id,
        "family": family,
        "client": CLIENTS[family],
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
        "freshTokensLowerBound": False,
        "quota": {"fiveHourPp": None, "weeklyPp": None},
        "usd": {"amount": None, "source": None},
        "notes": [],
        "sourceRunId": f"source-{run_id}",
    }


def _campaign(runs: list[dict], local_runtimes: list[dict] | None = None) -> dict:
    campaign = {
        "semantics": {
            "source": "Synthetic snapshot for local family tests.",
            "refresh": "Not refreshed.",
            "freshTokens": "Lead-agent uncached input plus output.",
            "quota": "Meters differ by provider.",
            "usd": "A missing amount is shown as not reported.",
        },
        "board": {
            "id": "synthetic",
            "title": "Synthetic",
            "updatedAt": "2026-12-07",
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
        "notRun": [],
        "limits": ["Synthetic limit."],
    }
    if local_runtimes is not None:
        campaign["localRuntimes"] = local_runtimes
    return campaign


def _repeats() -> list[dict]:
    """Three attempts of one configuration. The oldest passes every check and
    is the board row; the two later attempts miss one and two checks."""
    return [
        _run("first", attempt="repeat", recorded="2026-12-07T01:00:00Z"),
        _run(
            "second",
            attempt="repeat",
            current=False,
            failed=("R1",),
            recorded="2026-12-07T02:00:00Z",
        ),
        _run(
            "third",
            attempt="repeat",
            current=False,
            failed=("R1", "R2"),
            recorded="2026-12-07T03:00:00Z",
        ),
    ]


def _runtime(**overrides: object) -> dict:
    runtime = {
        "family": "qwen",
        "model": LOCAL_MODEL,
        "summary": "Served by llama.cpp on one consumer GPU.",
        "parameters": [
            {
                "group": "Model",
                "name": "Quantization",
                "value": "UD-Q4_K_XL",
                "source": "machine-config",
            },
            {
                "group": "Reasoning",
                "name": "Thinking budget",
                "value": "16,384 tokens per completion",
                "source": "run-record",
            },
        ],
    }
    runtime.update(overrides)
    return runtime


class _Markup(HTMLParser):
    """Tables by data-table name (rows of cell text, with each row's run id),
    podium cards by run id, preset ids, and data-section names."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: dict[str, list[dict]] = {}
        self.headers: dict[str, list[str]] = {}
        self.cards: dict[str, str] = {}
        self.presets: list[str] = []
        self.sections: list[str] = []
        self._table: str | None = None
        self._row: dict | None = None
        self._cell: list[str] | None = None
        self._cell_tag = ""
        self._card: str | None = None
        self._card_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attributes = dict(attrs)
        if "data-section" in attributes:
            self.sections.append(attributes["data-section"])
        if tag == "button" and "data-preset" in attributes:
            self.presets.append(attributes["data-preset"])
        if tag == "li" and "bench-podium-card" in (attributes.get("class") or ""):
            self._card = attributes["data-run-id"]
            self.cards[self._card] = ""
            self._card_depth = 0
        elif self._card is not None and tag == "li":
            self._card_depth += 1
        if tag == "table" and "data-table" in attributes:
            self._table = attributes["data-table"]
            self.tables[self._table] = []
            self.headers[self._table] = []
        elif self._table and tag == "tr":
            self._row = {"runId": attributes.get("data-run-id"), "cells": []}
        elif self._table and tag in ("th", "td"):
            self._cell = []
            self._cell_tag = "header" if attributes.get("scope") == "col" else "cell"

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        if self._card is not None:
            self.cards[self._card] += data + " "

    def handle_endtag(self, tag: str) -> None:
        if tag in ("th", "td") and self._cell is not None and self._table:
            text = " ".join("".join(self._cell).split())
            if self._cell_tag == "header":
                self.headers[self._table].append(text)
            elif self._row is not None:
                self._row["cells"].append(text)
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table:
            if self._row["cells"]:
                self.tables[self._table].append(self._row)
            self._row = None
        elif tag == "table":
            self._table = None
        elif tag == "li" and self._card is not None:
            if self._card_depth:
                self._card_depth -= 1
            else:
                self._card = None


def _markup(html: str) -> _Markup:
    markup = _Markup()
    markup.feed(html)
    markup.close()
    return markup


def _row_text(markup: _Markup, table: str, run_id: str) -> str:
    rows = [row for row in markup.tables[table] if row["runId"] == run_id]
    assert len(rows) == 1, f"{table} has {len(rows)} rows for run {run_id}"
    return " | ".join(rows[0]["cells"])


def _cell(markup: _Markup, table: str, run_id: str, column: str) -> str:
    rows = [row for row in markup.tables[table] if row["runId"] == run_id]
    assert len(rows) == 1, f"{table} has {len(rows)} rows for run {run_id}"
    return rows[0]["cells"][markup.headers[table].index(column)]


# --------------------------------------------------------------------------
# Validation


def test_validation_accepts_the_qwen_family_and_the_off_effort() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign([_run("quiet", effort="off")])

    assert validate_benchmark_campaign(campaign) is None


def test_validation_accepts_the_best_repeat_as_current_when_it_is_the_oldest() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats())

    assert validate_benchmark_campaign(campaign) is None


def test_validation_rejects_a_current_repeat_that_is_not_the_best_attempt() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    runs = _repeats()
    runs[0]["current"] = False
    runs[2]["current"] = True
    campaign = _campaign(runs)

    with pytest.raises(ValueError, match="third"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_configuration_mixing_repeats_with_other_attempts() -> (
    None
):
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    runs = _repeats()
    runs[1]["attempt"] = "rerun"
    campaign = _campaign(runs)

    with pytest.raises(ValueError, match="mixes"):
        validate_benchmark_campaign(campaign)


def test_validation_still_rejects_a_stale_current_run_without_repeats() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(
        [
            _run("old", attempt="first", recorded="2026-12-07T01:00:00Z"),
            _run(
                "new",
                attempt="rerun",
                current=False,
                recorded="2026-12-07T02:00:00Z",
            ),
        ]
    )

    with pytest.raises(ValueError, match="old"):
        validate_benchmark_campaign(campaign)


def test_validation_accepts_local_runtime_parameters() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats(), [_runtime()])

    assert validate_benchmark_campaign(campaign) is None


def test_validation_rejects_a_local_runtime_parameter_with_an_unknown_source() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    parameter = {
        "group": "Model",
        "name": "Quantization",
        "value": "Q4",
        "source": "memory",
    }
    campaign = _campaign(_repeats(), [_runtime(parameters=[parameter])])

    with pytest.raises(ValueError, match="source"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_without_parameters() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats(), [_runtime(parameters=[])])

    with pytest.raises(ValueError, match="parameters"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_for_a_model_without_runs() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats(), [_runtime(model="Never Ran")])

    with pytest.raises(ValueError, match="Never Ran"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_local_runtimes_that_are_not_a_list() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats())
    campaign["localRuntimes"] = {"qwen": _runtime()}

    with pytest.raises(ValueError, match="localRuntimes"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_parameter_without_a_value() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    parameter = {"group": "Model", "name": "Quantization", "source": "run-record"}
    campaign = _campaign(_repeats(), [_runtime(parameters=[parameter])])

    with pytest.raises(ValueError, match="value"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_without_a_summary() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    runtime = _runtime()
    del runtime["summary"]
    campaign = _campaign(_repeats(), [runtime])

    with pytest.raises(ValueError, match="summary"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_for_an_unknown_family() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats(), [_runtime(family="mistral")])

    with pytest.raises(ValueError, match="family"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_a_local_runtime_value_spanning_lines() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    parameter = {
        "group": "Model",
        "name": "Flags",
        "value": "first\nsecond",
        "source": "machine-config",
    }
    campaign = _campaign(_repeats(), [_runtime(parameters=[parameter])])

    with pytest.raises(ValueError, match="one line"):
        validate_benchmark_campaign(campaign)


def test_validation_rejects_two_local_runtimes_for_one_model() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _campaign(_repeats(), [_runtime(), _runtime()])

    with pytest.raises(ValueError, match="Local Q"):
        validate_benchmark_campaign(campaign)


# --------------------------------------------------------------------------
# Attempts


def test_repeat_attempts_lists_a_configurations_attempts_oldest_first() -> None:
    from scripts.render_benchmarks_page import repeat_attempts

    runs = _repeats()
    other = _run("other", effort="high")
    campaign = _campaign([runs[2], other, runs[0], runs[1]])

    attempts = repeat_attempts(campaign, runs[1])

    assert [run["id"] for run in attempts] == ["first", "second", "third"]


def test_repeat_attempts_is_empty_for_a_single_attempt_run() -> None:
    from scripts.render_benchmarks_page import repeat_attempts

    single = _run("only")
    campaign = _campaign([single])

    assert repeat_attempts(campaign, single) == []


def test_best_repeat_attempt_is_the_highest_composite_completed_attempt() -> None:
    from scripts.render_benchmarks_page import best_repeat_attempt

    runs = _repeats()
    campaign = _campaign(runs)

    best = best_repeat_attempt(campaign, runs[2])

    assert best is not None
    assert best["id"] == "first"


def test_best_repeat_attempt_takes_the_earliest_on_equal_composites() -> None:
    from scripts.render_benchmarks_page import best_repeat_attempt

    runs = [
        _run("later", attempt="repeat", recorded="2026-12-07T05:00:00Z"),
        _run(
            "earlier",
            attempt="repeat",
            current=False,
            recorded="2026-12-07T04:00:00Z",
        ),
    ]
    campaign = _campaign(runs)

    best = best_repeat_attempt(campaign, runs[0])

    assert best is not None
    assert best["id"] == "earlier"


def test_best_repeat_attempt_ignores_attempts_that_did_not_complete() -> None:
    from scripts.render_benchmarks_page import best_repeat_attempt

    runs = [
        _run(
            "stopped",
            attempt="repeat",
            current=False,
            status="timed-out",
            review="none",
            recorded="2026-12-07T01:00:00Z",
        ),
        _run(
            "finished",
            attempt="repeat",
            failed=("R1", "R2"),
            recorded="2026-12-07T02:00:00Z",
        ),
    ]
    campaign = _campaign(runs)

    best = best_repeat_attempt(campaign, runs[0])

    assert best is not None
    assert best["id"] == "finished"


def test_best_repeat_attempt_is_none_for_a_single_attempt_run() -> None:
    from scripts.render_benchmarks_page import best_repeat_attempt

    single = _run("only")
    campaign = _campaign([single])

    assert best_repeat_attempt(campaign, single) is None


def test_attempt_summary_reports_count_median_and_range() -> None:
    from scripts.render_benchmarks_page import attempt_summary, composite_score

    runs = _repeats()
    campaign = _campaign(runs)
    composites = sorted(composite_score(run, campaign) for run in runs)

    summary = attempt_summary(campaign, runs[0])

    assert summary is not None
    assert summary["count"] == 3
    assert summary["completed"] == 3
    assert summary["composite"] == {
        "median": pytest.approx(composites[1]),
        "min": pytest.approx(composites[0]),
        "max": pytest.approx(composites[2]),
    }
    assert summary["checks_passed"] == {"median": 3, "min": 2, "max": 4}


def test_attempt_summary_takes_the_mean_of_the_middle_pair_for_an_even_count() -> None:
    from scripts.render_benchmarks_page import attempt_summary

    runs = _repeats() + [
        _run(
            "fourth",
            attempt="repeat",
            current=False,
            failed=("H1", "R1", "R2"),
            recorded="2026-12-07T04:00:00Z",
        )
    ]
    campaign = _campaign(runs)

    summary = attempt_summary(campaign, runs[0])

    assert summary is not None
    assert summary["checks_passed"] == {"median": 2.5, "min": 1, "max": 4}


def test_attempt_summary_counts_but_does_not_score_incomplete_attempts() -> None:
    from scripts.render_benchmarks_page import attempt_summary

    runs = _repeats()
    runs[2]["status"] = "timed-out"
    runs[2]["review"] = "none"
    campaign = _campaign(runs)

    summary = attempt_summary(campaign, runs[0])

    assert summary is not None
    assert summary["count"] == 3
    assert summary["completed"] == 2
    assert summary["checks_passed"] == {"median": 3.5, "min": 3, "max": 4}


def test_attempt_summary_is_none_for_a_single_attempt_run() -> None:
    from scripts.render_benchmarks_page import attempt_summary

    single = _run("only")
    campaign = _campaign([single])

    assert attempt_summary(campaign, single) is None


def _unfinished_repeats() -> list[dict]:
    """Two attempts of one configuration; neither completed the workflow."""
    return [
        _run(
            "stopped-early",
            attempt="repeat",
            current=False,
            status="timed-out",
            review="none",
            recorded="2026-12-07T01:00:00Z",
        ),
        _run(
            "stopped-late",
            attempt="repeat",
            status="timed-out",
            review="none",
            recorded="2026-12-07T02:00:00Z",
        ),
    ]


def test_best_repeat_attempt_is_the_newest_when_no_attempt_completed() -> None:
    from scripts.render_benchmarks_page import (
        best_repeat_attempt,
        validate_benchmark_campaign,
    )

    runs = _unfinished_repeats()
    campaign = _campaign(runs)

    best = best_repeat_attempt(campaign, runs[0])

    assert best is not None
    assert best["id"] == "stopped-late"
    validate_benchmark_campaign(campaign)


def test_attempt_summary_has_no_statistics_when_no_attempt_completed() -> None:
    from scripts.render_benchmarks_page import attempt_summary

    runs = _unfinished_repeats()
    campaign = _campaign(runs)

    summary = attempt_summary(campaign, runs[1])

    assert summary == {
        "count": 2,
        "completed": 0,
        "composite": None,
        "checks_passed": None,
    }


def test_attempt_summary_of_a_one_attempt_study_counts_one() -> None:
    from scripts.render_benchmarks_page import attempt_summary

    only = _run("only", attempt="repeat")
    campaign = _campaign([only])

    summary = attempt_summary(campaign, only)

    assert summary is not None
    assert summary["count"] == 1
    assert summary["checks_passed"] == {"median": 4, "min": 4, "max": 4}


# --------------------------------------------------------------------------
# Rendering


def test_render_marks_the_completed_row_as_best_of_its_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats())

    markup = _markup(render_benchmarks_html(campaign))

    assert "best of 3 attempts" in _row_text(markup, "completed", "first")


def test_render_marks_the_podium_card_as_best_of_its_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats())

    markup = _markup(render_benchmarks_html(campaign))

    assert "best of 3 attempts" in " ".join(markup.cards["first"].split())


def test_render_marks_the_family_table_cell_as_best_of_its_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats())

    markup = _markup(render_benchmarks_html(campaign))

    cells = [cell for row in markup.tables["family-qwen"] for cell in row["cells"]]
    assert any("best of 3 attempts" in cell for cell in cells)


def test_render_does_not_mark_single_attempt_runs() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("only"), _run("cloud", "claude", model="Cloud C")])

    html = render_benchmarks_html(campaign)

    assert "best of" not in html


def _hidden_checks_note(html: str) -> str:
    block = html.split('data-notes="hidden-checks"', 1)[1].split("</div>", 1)[0]
    return " ".join(block.split())


def test_hidden_checks_note_says_which_bars_are_the_best_of_repeated_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats() + [_run("cloud", "claude", model="Cloud C")])

    note = _hidden_checks_note(render_benchmarks_html(campaign))

    assert "best of N attempts" in note
    assert "Each bar is a single run" not in note
    assert "every other bar is a single run" in note


def test_hidden_checks_note_calls_every_bar_a_single_run_without_repeats() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("only"), _run("cloud", "claude", model="Cloud C")])

    note = _hidden_checks_note(render_benchmarks_html(campaign))

    assert "Each bar is a single run" in note


def test_published_updates_paragraph_matches_the_local_rows() -> None:
    page = " ".join(PAGE.read_text(encoding="utf-8").split())
    updates = page.split("<strong>Updates.</strong>", 1)[1].split("</p>", 1)[0]

    assert "one current run for each model and effort" not in updates
    assert "runs do not record a MAID Runner version" not in updates.replace(
        "those runs do not record a MAID Runner version", ""
    )
    assert "latest run" in updates and "every attempt" in updates


def test_published_hidden_checks_note_does_not_call_every_bar_a_single_run() -> None:
    note = _hidden_checks_note(PAGE.read_text(encoding="utf-8"))

    assert "Each bar is a single run" not in note


def test_render_keeps_repeat_attempts_out_of_earlier_runs() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats())

    markup = _markup(render_benchmarks_html(campaign))

    assert markup.tables["earlier"] == []


def test_render_lists_every_attempt_and_marks_the_board_row() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats())

    markup = _markup(render_benchmarks_html(campaign))

    listed = [row["runId"] for row in markup.tables["repeat-attempts"]]
    assert listed == ["first", "second", "third"]
    assert _cell(markup, "repeat-attempts", "first", "On the board") == "Yes"
    assert _cell(markup, "repeat-attempts", "second", "On the board") == "No"
    assert _cell(markup, "repeat-attempts", "third", "On the board") == "No"


def test_render_shows_each_attempts_checks_and_composite() -> None:
    from scripts.render_benchmarks_page import composite_score, render_benchmarks_html

    runs = _repeats()
    campaign = _campaign(runs)

    markup = _markup(render_benchmarks_html(campaign))

    assert _cell(markup, "repeat-attempts", "third", "Hidden total") == "2/4"
    assert _cell(markup, "repeat-attempts", "third", "Composite /100") == (
        f"{composite_score(runs[2], campaign):.2f}"
    )


def test_render_summarises_attempts_per_configuration() -> None:
    from scripts.render_benchmarks_page import composite_score, render_benchmarks_html

    runs = _repeats()
    campaign = _campaign(runs + [_run("only", effort="high")])
    composites = sorted(composite_score(run, campaign) for run in runs)

    markup = _markup(render_benchmarks_html(campaign))

    rows = markup.tables["repeat-attempts-summary"]
    assert len(rows) == 1
    headers = markup.headers["repeat-attempts-summary"]
    row = dict(zip(headers, rows[0]["cells"]))
    assert row["Model"] == LOCAL_MODEL
    assert row["Effort"] == "Low"
    assert row["Attempts"] == "3"
    assert row["Best composite"] == f"{composites[2]:.2f}"
    assert row["Median composite"] == f"{composites[1]:.2f}"
    assert f"{composites[0]:.2f}" in row["Composite range"]
    assert f"{composites[2]:.2f}" in row["Composite range"]
    assert row["Median hidden total"] == "3/4"


def test_render_shows_local_runtime_parameters_with_where_each_is_recorded() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats(), [_runtime()])

    html = render_benchmarks_html(campaign)
    markup = _markup(html)

    tables = [name for name in markup.tables if name.startswith("local-runtime-")]
    assert len(tables) == 1
    rows = {row["cells"][0]: row["cells"] for row in markup.tables[tables[0]]}
    headers = markup.headers[tables[0]]
    quantization = dict(zip(headers, rows["Quantization"]))
    budget = dict(zip(headers, rows["Thinking budget"]))
    assert quantization["Value"] == "UD-Q4_K_XL"
    assert quantization["Recorded in"] == "Machine configuration"
    assert budget["Value"] == "16,384 tokens per completion"
    assert budget["Recorded in"] == "Run record"
    assert "Served by llama.cpp on one consumer GPU." in html


def test_render_says_the_gpu_comes_from_the_machine_not_the_service_file() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats(), [_runtime()])

    html = " ".join(render_benchmarks_html(campaign).split())

    assert "machine's own hardware for the GPU" in html


def test_render_puts_the_local_section_before_coverage_and_limits() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_repeats(), [_runtime()])

    markup = _markup(render_benchmarks_html(campaign))

    assert "local-models" in markup.sections
    assert markup.sections.index("local-models") < markup.sections.index("limits")


def test_render_has_no_local_section_without_local_data() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("cloud", "claude", model="Cloud C")])

    markup = _markup(render_benchmarks_html(campaign))

    assert "local-models" not in markup.sections
    assert not any(name.startswith(("local-", "repeat-")) for name in markup.tables)


def test_render_gives_the_qwen_family_its_own_preset() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("only"), _run("cloud", "claude", model="Cloud C")])

    markup = _markup(render_benchmarks_html(campaign))

    assert "top-qwen" in markup.presets
    assert "top-claude" in markup.presets


def test_render_escapes_local_runtime_values() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    parameter = {
        "group": "Model",
        "name": "Flags",
        "value": "<script>alert(1)</script>",
        "source": "machine-config",
    }
    campaign = _campaign(_repeats(), [_runtime(parameters=[parameter])])

    html = render_benchmarks_html(campaign)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_render_does_not_mark_a_study_with_one_attempt() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("only", attempt="repeat")])

    markup = _markup(render_benchmarks_html(campaign))

    assert "best of" not in _row_text(markup, "completed", "only")
    assert [row["runId"] for row in markup.tables["repeat-attempts"]] == ["only"]


def test_render_does_not_mark_a_board_row_that_did_not_complete() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(_unfinished_repeats())

    html = render_benchmarks_html(campaign)
    markup = _markup(html)

    assert "best of" not in html
    assert len(markup.tables["repeat-attempts"]) == 2


def test_render_lists_repeat_attempts_of_a_cloud_family_without_local_settings() -> (
    None
):
    from scripts.render_benchmarks_page import render_benchmarks_html

    runs = [
        _run("c1", "claude", model="Cloud C", attempt="repeat"),
        _run(
            "c2",
            "claude",
            model="Cloud C",
            attempt="repeat",
            current=False,
            failed=("R1",),
            recorded="2026-12-07T11:00:00Z",
        ),
    ]
    campaign = _campaign(runs)

    markup = _markup(render_benchmarks_html(campaign))

    assert "best of 2 attempts" in _row_text(markup, "completed", "c1")
    assert [row["runId"] for row in markup.tables["repeat-attempts"]] == ["c1", "c2"]
    assert not any(name.startswith("local-runtime-") for name in markup.tables)


def test_render_shows_local_settings_for_a_model_without_repeat_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("only")], [_runtime()])

    markup = _markup(render_benchmarks_html(campaign))

    assert "local-models" in markup.sections
    assert any(name.startswith("local-runtime-") for name in markup.tables)
    assert "repeat-attempts" not in markup.tables
    assert "repeat-attempts-summary" not in markup.tables


# --------------------------------------------------------------------------
# Agent files


def test_agent_document_reports_attempts_for_a_best_of_row() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks
    from scripts.render_benchmarks_page import composite_score

    runs = _repeats()
    campaign = _campaign(runs)
    composites = sorted(round(composite_score(run, campaign), 2) for run in runs)

    document = build_agent_benchmarks(campaign)

    assert [run["id"] for run in document["runs"]] == ["first"]
    assert document["runs"][0]["attempts"] == {
        "count": 3,
        "completed": 3,
        "selection": "best",
        "composite_median": composites[1],
        "composite_min": composites[0],
        "composite_max": composites[2],
        "checks_passed_median": 3,
        "checks_passed_min": 2,
        "checks_passed_max": 4,
    }


def test_agent_document_attempts_is_null_for_single_attempt_runs() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    campaign = _campaign([_run("only")])

    document = build_agent_benchmarks(campaign)

    assert document["runs"][0]["attempts"] is None


def test_agent_document_carries_local_runtimes() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    campaign = _campaign(_repeats(), [_runtime()])

    document = build_agent_benchmarks(campaign)

    assert document["local_runtimes"] == [_runtime()]


def test_agent_document_has_an_empty_local_runtimes_list_without_local_data() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    campaign = _campaign([_run("cloud", "claude", model="Cloud C")])

    document = build_agent_benchmarks(campaign)

    assert document["local_runtimes"] == []


def test_agent_document_with_local_data_matches_its_schema() -> None:
    import jsonschema

    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
    )

    campaign = _campaign(_repeats() + [_run("quiet", effort="off")], [_runtime()])

    document = build_agent_benchmarks(campaign)

    validator = jsonschema.Draft202012Validator(agent_benchmarks_schema())
    assert [error.message for error in validator.iter_errors(document)] == []


def test_agent_schema_rejects_an_unknown_parameter_source() -> None:
    import jsonschema

    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
    )

    document = build_agent_benchmarks(_campaign(_repeats(), [_runtime()]))
    document["local_runtimes"][0]["parameters"][0]["source"] = "memory"

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            document, agent_benchmarks_schema(), cls=jsonschema.Draft202012Validator
        )


def test_agent_markdown_states_attempts_and_local_parameters() -> None:
    from scripts.render_agent_surfaces import (
        build_agent_benchmarks,
        render_benchmarks_markdown,
    )

    document = build_agent_benchmarks(_campaign(_repeats(), [_runtime()]))

    markdown = render_benchmarks_markdown(document)

    assert "best of 3 attempts" in markdown
    assert "Quantization" in markdown
    assert "UD-Q4_K_XL" in markdown
    assert "Machine configuration" in markdown


def test_best_by_model_summary_says_when_its_best_run_is_a_best_of_row() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    with_repeats = build_agent_benchmarks(_campaign(_repeats()))
    without = build_agent_benchmarks(_campaign([_run("only")]))

    assert "best of 3 attempts" in with_repeats["best_by_model"][0]["summary"]
    assert "best of" not in without["best_by_model"][0]["summary"]


def test_best_by_model_summary_marks_every_best_of_row_it_names() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    high = [
        _run(
            "h1",
            attempt="repeat",
            effort="high",
            failed=("R1",),
            recorded="2026-12-07T05:00:00Z",
        ),
        _run(
            "h2",
            attempt="repeat",
            effort="high",
            current=False,
            failed=("R1", "R2"),
            recorded="2026-12-07T06:00:00Z",
        ),
    ]
    single = _run("x1", effort="xhigh", failed=("H1", "R1", "R2"))
    document = build_agent_benchmarks(_campaign(_repeats() + high + [single]))

    summary = document["best_by_model"][0]["summary"]

    assert "Low effort" in summary and "best of 3 attempts" in summary
    assert "best of 2 attempts" in summary.split("Also completed:", 1)[1]
    assert summary.count("best of") == 2


def test_agent_markdown_does_not_call_an_unfinished_study_a_best_attempt() -> None:
    from scripts.render_agent_surfaces import (
        build_agent_benchmarks,
        render_benchmarks_markdown,
    )

    document = build_agent_benchmarks(_campaign(_unfinished_repeats()))

    markdown = render_benchmarks_markdown(document)

    assert "best of 2 attempts" not in markdown
    assert "2 attempts, none completed" in markdown


def test_llms_txt_says_which_rows_are_the_best_of_repeated_attempts() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks, render_llms_txt

    with_repeats = build_agent_benchmarks(_campaign(_repeats(), [_runtime()]))
    without = build_agent_benchmarks(_campaign([_run("only")]))

    assert "best of" in render_llms_txt(with_repeats)
    assert "best of" not in render_llms_txt(without)


def _four_repeats() -> list[dict]:
    return _repeats() + [
        _run(
            "fourth",
            attempt="repeat",
            current=False,
            failed=("H1", "R1", "R2"),
            recorded="2026-12-07T04:00:00Z",
        )
    ]


def test_agent_document_rounds_the_median_of_an_even_number_of_attempts() -> None:
    import jsonschema

    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
    )
    from scripts.render_benchmarks_page import composite_score

    runs = _four_repeats()
    campaign = _campaign(runs)
    composites = sorted(composite_score(run, campaign) for run in runs)

    document = build_agent_benchmarks(campaign)
    attempts = document["runs"][0]["attempts"]

    assert attempts["count"] == 4
    assert attempts["composite_median"] == round((composites[1] + composites[2]) / 2, 2)
    assert attempts["checks_passed_median"] == 2.5
    jsonschema.validate(
        document, agent_benchmarks_schema(), cls=jsonschema.Draft202012Validator
    )


def test_agent_document_attempts_is_null_for_a_study_with_one_attempt() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    campaign = _campaign([_run("only", attempt="repeat")])

    document = build_agent_benchmarks(campaign)

    assert document["runs"][0]["attempts"] is None


def test_agent_document_attempts_has_null_statistics_when_none_completed() -> None:
    import jsonschema

    from scripts.render_agent_surfaces import (
        agent_benchmarks_schema,
        build_agent_benchmarks,
    )

    document = build_agent_benchmarks(_campaign(_unfinished_repeats()))

    assert document["runs"][0]["id"] == "stopped-late"
    assert document["runs"][0]["attempts"] == {
        "count": 2,
        "completed": 0,
        "selection": "best",
        "composite_median": None,
        "composite_min": None,
        "composite_max": None,
        "checks_passed_median": None,
        "checks_passed_min": None,
        "checks_passed_max": None,
    }
    jsonschema.validate(
        document, agent_benchmarks_schema(), cls=jsonschema.Draft202012Validator
    )


def _recommend(document: dict, arguments: dict) -> dict:
    request = {
        "benchmarks": document,
        "calls": [{"name": "recommend_benchmark_config", "input": arguments}],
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
    outcome = json.loads(completed.stdout)["results"][0]
    assert outcome["ok"], outcome
    return outcome["result"]


def test_recommendation_says_when_its_row_is_the_best_of_repeated_attempts() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    document = build_agent_benchmarks(_campaign(_repeats()))

    result = _recommend(document, {"family": "qwen"})

    assert result["recommendation"]["id"] == "first"
    assert result["recommendation"]["attempts"]["count"] == 3
    assert "best of 3 attempts" in result["reason"]


def test_recommendation_for_a_single_attempt_row_does_not_mention_attempts() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    document = build_agent_benchmarks(_campaign([_run("only")]))

    result = _recommend(document, {"family": "qwen"})

    assert result["recommendation"]["attempts"] is None
    assert "best of" not in result["reason"]


def test_recommendation_names_the_off_effort() -> None:
    from scripts.render_agent_surfaces import build_agent_benchmarks

    document = build_agent_benchmarks(_campaign([_run("quiet", effort="off")]))

    result = _recommend(document, {"family": "qwen"})

    assert "Off effort" in result["reason"]


# --------------------------------------------------------------------------
# The published snapshot, page, and stylesheet


def _published() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def test_published_snapshot_has_the_qwen_model_at_four_efforts() -> None:
    from scripts.render_benchmarks_page import current_runs

    campaign = _published()

    efforts = {
        run["effort"] for run in current_runs(campaign) if run["family"] == "qwen"
    }
    clients = {run["client"] for run in campaign["runs"] if run["family"] == "qwen"}
    assert {"off", "low", "high", "xhigh"} <= efforts
    assert clients == {"OpenCode"}


def test_published_qwen_board_rows_are_the_best_of_their_attempts() -> None:
    """The previously published rows are the baselines for the transition week."""
    from scripts.render_benchmarks_page import (
        best_repeat_attempt,
        repeat_attempts,
        weekly_rounds,
    )

    campaign = _published()
    edition = next(w for w in weekly_rounds(campaign) if w["date"] == "2026-12-09")
    historical = {
        **campaign,
        "runs": [
            r
            for r in campaign["runs"]
            if r["recordedAt"][:10] < "2026-12-10"
            and r.get("publishedOn", r["recordedAt"][:10]) < "2026-12-10"
        ],
    }
    rows = {
        pair["run"]["effort"]: pair["previous"]
        for pair in edition["families"]["qwen"]["comparisons"]
    }
    assert len(repeat_attempts(historical, rows["low"])) == 6
    assert len(repeat_attempts(historical, rows["xhigh"])) == 3
    for run in rows.values():
        assert best_repeat_attempt(historical, run)["id"] == run["id"]


_PREFIX = "support-triage-model-comparison__opencode-recorded-maid__"
# Recorded Qwen4 attempts: effort, hidden checks passed of 15, review outcome.
# Taken from the maid-bench run records of 2026-12-06 and 2026-12-07.
QWEN_RECORDINGS = {
    "low__20261206T233753Z": ("low", 13, "ready-invalid-journal"),
    "low__20261207T013316Z": ("low", 9, "ready"),
    "low__20261207T014129Z": ("low", 11, "ready"),
    "low__20261207T015542Z": ("low", 11, "ready"),
    "low__20261207T021917Z": ("low", 11, "ready"),
    "low__20261207T023715Z": ("low", 9, "ready"),
    "high__20261206T234611Z": ("high", 9, "ready"),
    "high__20261207T030921Z": ("high", 10, "ready-invalid-journal"),
    "high__20261207T033312Z": ("high", 9, "ready"),
    "high__20261207T040338Z": ("high", 9, "ready"),
    "xhigh__20261207T001837Z": ("xhigh", 12, "ready"),
    "xhigh__20261207T043406Z": ("xhigh", 10, "ready"),
    "xhigh__20261207T050330Z": ("xhigh", 11, "ready"),
    "off__20261207T005831Z": ("off", 9, "ready"),
}


def test_published_qwen_runs_match_the_recorded_attempts() -> None:
    campaign = _published()
    runs = {run["sourceRunId"]: run for run in campaign["runs"]}

    for suffix, (effort, passed, review) in QWEN_RECORDINGS.items():
        run = runs[_PREFIX + suffix]
        total = sum(value == "passed" for value in run["checks"].values())
        assert (run["model"], run["family"]) == ("Qwen4-35B-A3B", "qwen")
        assert (run["effort"], total, run["review"], run["status"]) == (
            effort,
            passed,
            review,
            "completed",
        )


def test_published_qwen_low_board_row_is_the_first_recorded_attempt() -> None:
    """The historical Low board row remains the 90.11 weekly reference."""
    from scripts.render_benchmarks_page import composite_score, weekly_rounds

    campaign = _published()
    edition = next(w for w in weekly_rounds(campaign) if w["date"] == "2026-12-09")
    prior = next(
        pair["previous"]
        for pair in edition["families"]["qwen"]["comparisons"]
        if pair["run"]["effort"] == "low"
    )
    assert prior["sourceRunId"] == _PREFIX + "low__20261206T233753Z"
    assert round(composite_score(prior, campaign), 2) == 90.11
    assert prior["recordedAt"] == "2026-12-06T23:37:53Z"


def test_published_limits_do_not_claim_an_unrecorded_opencode_sandbox() -> None:
    limits = " ".join(_published()["limits"])

    assert "its sandbox differs" not in limits
    assert "OpenCode's sandbox and network access were not recorded" in limits


def test_published_sampler_rows_are_marked_as_server_defaults() -> None:
    runtime = _published()["localRuntimes"][0]

    sampler = [
        parameter
        for parameter in runtime["parameters"]
        if parameter["name"] in {"Temperature", "Top-p", "Top-k", "Min-p"}
    ]
    assert len(sampler) == 4
    assert {parameter["group"] for parameter in sampler} == {
        "Sampling (server default)"
    }
    assert "does not record whether OpenCode did" in runtime["summary"]


def test_agent_markdown_defines_the_recorded_in_column() -> None:
    from scripts.render_agent_surfaces import (
        build_agent_benchmarks,
        render_benchmarks_markdown,
    )

    document = build_agent_benchmarks(_campaign(_repeats(), [_runtime()]))

    markdown = render_benchmarks_markdown(document)

    assert "machine's own hardware for the GPU" in markdown


def test_stylesheet_podium_text_colour_for_qwen_is_readable() -> None:
    styles = STYLES.read_text(encoding="utf-8")
    rule = styles.split('.bench-podium-card[data-family="qwen"] {', 1)[1].split("}", 1)[
        0
    ]
    colour = rule.split("--podium-family:", 1)[1].split(";", 1)[0].strip()
    surface = styles.split("--surface:", 1)[1].split(";", 1)[0].strip()

    def luminance(value: str) -> float:
        channels = [int(value[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    assert colour.startswith("#") and len(colour) == 7
    high, low = sorted((luminance(colour), luminance(surface)), reverse=True)
    assert (high + 0.05) / (low + 0.05) >= 4.5


def test_published_client_setting_states_only_what_the_run_record_holds() -> None:
    runtime = _published()["localRuntimes"][0]

    client = [p for p in runtime["parameters"] if p["name"] == "Client"]
    assert [(p["value"], p["source"]) for p in client] == [
        ("OpenCode v2.4.1, provider local-llamacpp", "run-record")
    ]


def test_published_snapshot_describes_the_qwen_runtime() -> None:
    campaign = _published()

    runtimes = [r for r in campaign["localRuntimes"] if r["family"] == "qwen"]
    assert len(runtimes) == 1
    names = {parameter["name"] for parameter in runtimes[0]["parameters"]}
    sources = {parameter["source"] for parameter in runtimes[0]["parameters"]}
    assert {
        "Model file",
        "Quantization",
        "Context size",
        "Temperature",
        "Thinking budget",
        "llama.cpp build",
        "GPU",
    } <= names
    assert sources == {"run-record", "machine-config"}


def test_published_limits_no_longer_say_repeats_were_not_measured() -> None:
    campaign = _published()

    limits = " ".join(campaign["limits"])
    assert "Repeat runs were not measured" not in limits
    assert "latest" in limits and "median" in limits


def test_published_page_shows_the_local_model_section() -> None:
    markup = _markup(PAGE.read_text(encoding="utf-8"))

    assert "local-models" in markup.sections
    assert any(name.startswith("local-runtime-") for name in markup.tables)
    assert len(markup.tables["repeat-attempts"]) >= 10
    assert "family-qwen" in markup.tables


def test_published_descriptions_name_the_local_family() -> None:
    class _Meta(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.content: dict[str, str] = {}

        def handle_starttag(self, tag: str, attrs: list) -> None:
            attributes = dict(attrs)
            key = attributes.get("property") or attributes.get("name")
            if tag == "meta" and key:
                self.content[key] = attributes.get("content") or ""

    meta = _Meta()
    meta.feed(PAGE.read_text(encoding="utf-8"))

    assert "Qwen" in meta.content["og:description"]
    assert "Qwen" in meta.content["twitter:description"]
    assert "Qwen" in HOME.read_text(encoding="utf-8")


def test_stylesheet_has_a_colour_for_every_family_on_the_board() -> None:
    families = {run["family"] for run in _published()["runs"]}
    styles = STYLES.read_text(encoding="utf-8")

    assert "qwen" in families
    for family in sorted(families):
        assert f"--family-{family}:" in styles
        for selector in (
            ".bench-swatch",
            ".bench-dot",
            ".bench-podium-card",
            ".bench-line",
            ".bench-vertex",
            ".bench-tooltip",
        ):
            assert f'{selector}[data-family="{family}"]' in styles
        assert f'.bench-bar-row[data-family="{family}"] .bench-bar' in styles


# --------------------------------------------------------------------------
# Behavior in a browser


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextlib.contextmanager
def _benchmarks_page(**context_options):
    """Serve the website locally and yield the benchmarks page in headless
    Chromium, with every request outside the local origin blocked."""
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
                context = browser.new_context(**context_options)
                context.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin)
                        else route.abort()
                    ),
                )
                page = context.new_page()
                page.goto(origin + "/benchmarks/", wait_until="load")
                yield page
            finally:
                browser.close()
    finally:
        with contextlib.suppress(Exception):
            server.shutdown()
        server.server_close()


_SWATCHES = """
() => Object.fromEntries(
  [...document.querySelectorAll('.bench-swatch[data-family]')].map(
    (swatch) => [swatch.dataset.family, getComputedStyle(swatch).backgroundColor],
  ),
)
"""

_OVERFLOW = """
() => document.documentElement.scrollWidth - document.documentElement.clientWidth
"""


def test_page_gives_each_family_a_distinct_legend_colour() -> None:
    with _benchmarks_page(viewport={"width": 1440, "height": 900}) as page:
        colours = page.evaluate(_SWATCHES)

    assert set(colours) == {"claude", "gemini", "gpt", "qwen"}
    assert len(set(colours.values())) == 4
    assert "rgba(0, 0, 0, 0)" not in colours.values()


def test_local_section_does_not_widen_the_page_on_a_phone() -> None:
    with _benchmarks_page(viewport={"width": 390, "height": 844}) as page:
        section = page.locator('[data-section="local-models"]')
        assert section.count() == 1
        section.scroll_into_view_if_needed()
        overflow = page.evaluate(_OVERFLOW)

    assert overflow == 0
