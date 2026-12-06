"""The December 5-6 maid-bench batches on the /benchmarks/ board.

These tests pin the 22 recordings imported from the GPT (2026-12-05), Claude
(2026-12-05) and Gemini (2026-12-06) batches and the operator decisions for
the ten recordings whose outcome maid-bench left ambiguous. Whether each run
stays current is not pinned: a later rerun may replace it on the board.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "website" / "data" / "benchmarks-support-triage.json"
PAGE = ROOT / "website" / "benchmarks" / "index.html"

_PREFIX = "support-triage-model-comparison__"

# sourceRunId suffix -> (model, effort)
DECEMBER_RUNS = {
    "codex-recorded-maid__r1__20261205T053144Z": ("GPT-6.2 Astra", "max"),
    "codex-recorded-maid__r1__20261205T061438Z": ("GPT-6.2 Sol", "max"),
    "codex-recorded-maid__r1__20261205T065830Z": ("GPT-6.2 Sol", "medium"),
    "codex-recorded-maid__r1__20261205T072026Z": ("GPT-6.1 Sol", "max"),
    "codex-recorded-maid__r1__20261205T075548Z": ("GPT-6 Astra", "max"),
    "codex-recorded-maid__r1__20261205T081227Z": ("GPT-6 Sol", "max"),
    "codex-recorded-maid__r1__20261205T084238Z": ("GPT-6 Luna", "max"),
    "claude-recorded-maid__r1__20261205T092624Z": ("Claude Fable 5.2", "medium"),
    "claude-recorded-maid__r1__20261205T094602Z": ("Claude Fable 5.2", "high"),
    "claude-recorded-maid__r1__20261205T104617Z": ("Claude Fable 5.2", "xhigh"),
    "claude-recorded-maid__r1__20261205T114635Z": ("Claude Opus 5.5", "max"),
    "claude-recorded-maid__r1__20261205T124647Z": ("Claude Sonnet 5.5", "max"),
    "claude-recorded-maid__r1__20261205T134702Z": ("Claude Opus 5.5", "low"),
    "claude-recorded-maid__r1__20261205T135118Z": ("Claude Sonnet 5.5", "low"),
    "claude-recorded-maid__r1__20261205T135624Z": ("Claude Fable 5.2", "max"),
    "claude-recorded-maid__r1__20261205T145638Z": ("Claude Fable 5.2", "low"),
    "agy-recorded-maid__r1__20261205T223330Z": ("Gemini 4 Neon", "medium"),
    "agy-recorded-maid__r1__20261205T224750Z": ("Gemini 4 Hydrogen", "medium"),
    "agy-recorded-maid__r1__20261205T225323Z": ("Gemini 4 Hydrogen", "xhigh"),
    "agy-recorded-maid__r1__20261205T232033Z": ("Gemini 4 Neon", "low"),
    "agy-recorded-maid__r1__20261205T232659Z": ("Gemini 4 Carbon", "low"),
    "agy-recorded-maid__r1__20261205T234511Z": ("Gemini 4 Hydrogen", "low"),
}

# Recordings maid-bench left ambiguous -> (status, review, tokens are a floor)
AMBIGUOUS_DECISIONS = {
    "claude-recorded-maid__r1__20261205T094602Z": (
        "timed-out",
        "implementation-review-interrupted",
        True,
    ),
    "claude-recorded-maid__r1__20261205T104617Z": (
        "timed-out",
        "implementation-review-interrupted",
        True,
    ),
    "claude-recorded-maid__r1__20261205T114635Z": (
        "timed-out",
        "plan-review-only",
        True,
    ),
    "claude-recorded-maid__r1__20261205T124647Z": (
        "timed-out",
        "plan-review-only",
        True,
    ),
    "claude-recorded-maid__r1__20261205T135624Z": (
        "timed-out",
        "plan-review-only",
        True,
    ),
    "agy-recorded-maid__r1__20261205T225323Z": ("completed", "ready", False),
    "agy-recorded-maid__r1__20261205T232659Z": ("completed", "ready", False),
    "agy-recorded-maid__r1__20261205T234511Z": (
        "completed",
        "plan-review-only",
        False,
    ),
    "codex-recorded-maid__r1__20261205T072026Z": (
        "completed",
        "fixed-after-final-review",
        False,
    ),
    "codex-recorded-maid__r1__20261205T084238Z": (
        "completed",
        "ready-invalid-journal",
        False,
    ),
}


# Recordings whose quota meter reset during the run -> (fiveHourPp, weeklyPp);
# a reading across a reset mixes two windows, so it is not reported.
RESET_QUOTAS = {
    "claude-recorded-maid__r1__20261205T094602Z": (None, 3),
    "claude-recorded-maid__r1__20261205T145638Z": (None, 1),
    "codex-recorded-maid__r1__20261205T084238Z": (None, None),
}


def _runs_by_source() -> dict[str, dict]:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return {run["sourceRunId"]: run for run in snapshot["runs"]}


def test_board_lists_every_december_recording_with_its_configuration() -> None:
    runs = _runs_by_source()

    listed = {
        suffix: (runs[_PREFIX + suffix]["model"], runs[_PREFIX + suffix]["effort"])
        for suffix in DECEMBER_RUNS
        if _PREFIX + suffix in runs
    }

    assert listed == DECEMBER_RUNS


def test_ambiguous_december_recordings_carry_the_operator_decisions() -> None:
    runs = _runs_by_source()

    decided = {
        suffix: (
            runs[_PREFIX + suffix]["status"],
            runs[_PREFIX + suffix]["review"],
            runs[_PREFIX + suffix]["freshTokensLowerBound"],
        )
        for suffix in AMBIGUOUS_DECISIONS
        if _PREFIX + suffix in runs
    }

    assert decided == AMBIGUOUS_DECISIONS


def test_ambiguous_december_recordings_explain_how_they_ended() -> None:
    runs = _runs_by_source()

    unexplained = [
        suffix
        for suffix in AMBIGUOUS_DECISIONS
        if _PREFIX + suffix not in runs or not runs[_PREFIX + suffix]["notes"]
    ]

    assert unexplained == []


def test_quota_readings_across_a_meter_reset_are_not_reported() -> None:
    runs = _runs_by_source()

    readings = {
        suffix: (
            runs[_PREFIX + suffix]["quota"]["fiveHourPp"],
            runs[_PREFIX + suffix]["quota"]["weeklyPp"],
        )
        for suffix in RESET_QUOTAS
        if _PREFIX + suffix in runs
    }

    assert readings == RESET_QUOTAS


def test_quota_semantics_say_claude_plans_differ_between_batches() -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    quota = snapshot["semantics"]["quota"]

    assert "Pro plan" in quota
    assert "Ultra plan" in quota


def test_published_page_shows_the_new_december_models() -> None:
    page = PAGE.read_text(encoding="utf-8")

    missing = [
        model
        for model in (
            "Claude Fable 5.2",
            "GPT-6 Astra",
            "GPT-6 Luna",
            "GPT-6 Sol",
            "GPT-6.1 Sol",
        )
        if model not in page
    ]

    assert missing == []
