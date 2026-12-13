#!/usr/bin/env python3
"""Render the maidrunner.dev benchmarks page from its leaderboard snapshot.

Reads website/data/benchmarks-support-triage.json, validates that the snapshot
is well formed and internally consistent, and rewrites the generated block
between the benchmarks markers in website/benchmarks/index.html: a summary,
five charts with their explanations below them, the full tables in a closed
<details>, and the coverage and limits lists. Nothing is written unless the
snapshot validates and the page has exactly one marker pair, so a broken
snapshot never publishes a half-updated page.

Usage:
    uv run python scripts/render_benchmarks_page.py
"""

from __future__ import annotations

import json
import math
import os
import re
import statistics
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from typing import NamedTuple

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_SNAPSHOT_NAME = "benchmarks-support-triage.json"
_PAGE_PATH = Path("benchmarks") / "index.html"
_START_MARKER = "<!-- benchmarks:generated:start -->"
_END_MARKER = "<!-- benchmarks:generated:end -->"

_WEIGHT_LABELS = {
    "acceptance": "Acceptance",
    "robustness": "Robustness",
    "review": "Subagent review",
    "duration": "Active time",
    "tokens": "Lead-agent tokens",
}
_WEIGHT_MEANINGS = {
    "acceptance": "share of hidden acceptance checks passed.",
    "robustness": "share of hidden robustness checks passed.",
    "review": "credit for the independent review evidence, from the table below.",
    "duration": "falls linearly to zero at the session time limit.",
    "tokens": "reference tokens divided by reference plus fresh lead-agent tokens.",
}
_REVIEW_LABELS = {
    "ready": "Ready",
    "ready-invalid-journal": "Ready, invalid journal",
    "fixed-after-final-review": "Fixed after final review",
    "changes-requested": "Final review requested changes",
    "implementation-review-interrupted": "Implementation review interrupted",
    "plan-review-only": "Plan review only",
    "none": "No completed review",
}
_STATUS_LABELS = {
    "completed": "Completed",
    "quota-exhausted": "Quota exhausted",
    "timed-out": "Timed out",
    "needs-discussion": "Needs discussion",
}
_EFFORT_LABELS = {
    "off": "Off",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}
_FAMILY_LABELS = {
    "claude": "Claude (Claude Code)",
    "gemini": "Gemini (Antigravity CLI)",
    "gpt": "GPT (Codex CLI)",
    "qwen": "Qwen (OpenCode + llama.cpp)",
}
_FAMILY_SHORT = {
    "claude": "Claude",
    "gemini": "Gemini",
    "gpt": "GPT",
    "qwen": "Qwen",
}
_KIND_LABELS = {"acceptance": "Acceptance", "robustness": "Robustness"}
_CHECK_VALUES = {"passed", "failed"}
_ATTEMPTS = {"single", "first", "retry", "rerun", "continuation", "repeat"}
_REPEAT = "repeat"
_RUNTIME_SOURCES = {
    "run-record": "Run record",
    "machine-config": "Machine configuration",
}
_RECORDED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_DATE_FORMAT = "%Y-%m-%d"
_NOT_REPORTED = "not reported"
_PRESET_RUN_COUNT = 5
_WEEKLY_FAMILIES = ("gpt", "gemini", "claude")


_RUNTIME_EVIDENCE_NOTE = (
    "Run record means a run file or its per-request receipts document the value for the batch "
    "identified in the settings summary. Machine configuration means the value comes from the "
    "benchmark machine, such as the server configuration or the machine's own hardware for the GPU."
)


def _text(value: object) -> str:
    return escape(str(value), quote=False)


def _attr(value: object) -> str:
    return escape(str(value), quote=True)


# --------------------------------------------------------------------------
# Validation


def validate_benchmark_campaign(campaign: dict) -> None:
    """Raise ValueError when the snapshot is malformed or inconsistent."""
    try:
        _check_campaign(campaign)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Malformed benchmark snapshot: {error!r}") from error


def _number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _field(mapping: object, key: str, where: str, check, expected: str) -> object:
    """Return mapping[key] after checking its presence and shape."""
    if not isinstance(mapping, dict) or key not in mapping:
        raise ValueError(f"{where} is missing {key!r}")
    value = mapping[key]
    if not check(value):
        raise ValueError(f"{where} {key!r} must be {expected}, not {value!r}")
    return value


def _is_dict(value: object) -> bool:
    return isinstance(value, dict)


def _is_list(value: object) -> bool:
    return isinstance(value, list)


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_positive(value: object) -> bool:
    return _number(value) and value > 0


def _is_non_negative(value: object) -> bool:
    return _number(value) and value >= 0


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_optional_number(value: object) -> bool:
    return value is None or _number(value)


def _is_text_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_timestamp(form: str):
    def check(value: object) -> bool:
        if not isinstance(value, str):
            return False
        try:
            return datetime.strptime(value, form).strftime(form) == value
        except ValueError:
            return False

    return check


def _check_shape(campaign: dict) -> None:
    """Check that every field the renderer reads is present and well typed."""
    semantics = _field(campaign, "semantics", "Snapshot", _is_dict, "an object")
    for key in ("freshTokens", "quota", "usd"):
        _field(semantics, key, "semantics", _is_text, "text")
    board = _field(campaign, "board", "Snapshot", _is_dict, "an object")
    for key in ("id", "title", "taskPrompt", "baselineCommit", "videoUrl"):
        _field(board, key, "board", _is_text, "text")
    _field(board, "timeLimitSeconds", "board", _is_positive, "a positive number")
    _field(
        board, "updatedAt", "board", _is_timestamp(_DATE_FORMAT), "a YYYY-MM-DD date"
    )
    if "latestRepeatFrom" in board:
        _field(
            board,
            "latestRepeatFrom",
            "board",
            _is_timestamp(_DATE_FORMAT),
            "a YYYY-MM-DD date",
        )
    scoring = _field(campaign, "scoring", "Snapshot", _is_dict, "an object")
    _field(
        scoring,
        "tokenReference",
        "scoring",
        lambda v: _is_count(v) and v > 0,
        "a positive whole number",
    )
    weights = _field(scoring, "weights", "scoring", _is_dict, "an object")
    for key, value in weights.items():
        if not _number(value):
            raise ValueError(f"Weight {key!r} must be a number, not {value!r}")
    credits = _field(scoring, "reviewCredits", "scoring", _is_dict, "an object")
    for key, value in credits.items():
        if not _number(value):
            raise ValueError(f"Review credit {key!r} must be a number, not {value!r}")
    _field(campaign, "limits", "Snapshot", _is_text_list, "a list of text")
    not_run = _field(campaign, "notRun", "Snapshot", _is_list, "a list")
    for index, entry in enumerate(not_run):
        where = f"not-run entry {index}"
        for key in ("model", "reason"):
            _field(entry, key, where, _is_text, "text")
        _field(
            entry,
            "family",
            where,
            lambda v: v in _FAMILY_LABELS,
            f"one of {sorted(_FAMILY_LABELS)}",
        )
        _field(
            entry,
            "efforts",
            where,
            lambda v: isinstance(v, list)
            and bool(v)
            and all(effort in _EFFORT_LABELS for effort in v),
            "a non-empty list of known efforts",
        )

    checks = _field(campaign, "checks", "Snapshot", _is_list, "a list")
    for index, check in enumerate(checks):
        for key in ("id", "kind", "baseline", "description"):
            _field(check, key, f"check {index}", _is_text, "text")
    kinds = {check["kind"] for check in checks}
    if not {"acceptance", "robustness"} <= kinds:
        raise ValueError(
            "Snapshot needs at least one acceptance and one robustness check"
        )

    runs = _field(campaign, "runs", "Snapshot", _is_list, "a list")
    for index, run in enumerate(runs):
        where = f"run {run.get('id', index) if isinstance(run, dict) else index}"
        for key in (
            "id",
            "family",
            "client",
            "model",
            "effort",
            "status",
            "review",
            "sourceRunId",
        ):
            _field(run, key, where, _is_text, "text")
        _field(
            run,
            "attempt",
            where,
            lambda v: v in _ATTEMPTS,
            f"one of {sorted(_ATTEMPTS)}",
        )
        _field(run, "current", where, _is_bool, "true or false")
        _field(run, "freshTokensLowerBound", where, _is_bool, "true or false")
        _field(
            run,
            "recordedAt",
            where,
            _is_timestamp(_RECORDED_FORMAT),
            "a YYYY-MM-DDTHH:MM:SSZ timestamp",
        )
        if "publishedOn" in run:
            _field(
                run,
                "publishedOn",
                where,
                _is_timestamp(_DATE_FORMAT),
                "a YYYY-MM-DD date",
            )
        _field(run, "activeSeconds", where, _is_non_negative, "a non-negative number")
        _field(run, "freshTokens", where, _is_count, "a non-negative whole number")
        _field(run, "checks", where, _is_dict, "an object")
        _field(run, "notes", where, _is_text_list, "a list of text")
        quota = _field(run, "quota", where, _is_dict, "an object")
        for key in ("fiveHourPp", "weeklyPp"):
            _field(
                quota, key, f"{where} quota", _is_optional_number, "a number or null"
            )
        usd = _field(run, "usd", where, _is_dict, "an object")
        _field(usd, "amount", f"{where} usd", _is_optional_number, "a number or null")

    if "localRuntimes" in campaign:
        runtimes = _field(campaign, "localRuntimes", "Snapshot", _is_list, "a list")
        for index, runtime in enumerate(runtimes):
            where = f"localRuntimes entry {index}"
            for key in ("model", "summary"):
                _field(runtime, key, where, _is_text, "text")
            _field(
                runtime,
                "family",
                where,
                lambda v: v in _FAMILY_LABELS,
                f"one of {sorted(_FAMILY_LABELS)}",
            )
            parameters = _field(
                runtime,
                "parameters",
                where,
                lambda v: isinstance(v, list) and bool(v),
                "a non-empty list",
            )
            for number, parameter in enumerate(parameters):
                inside = f"{where} parameter {number}"
                for key in ("group", "name", "value"):
                    _field(
                        parameter,
                        key,
                        inside,
                        lambda v: _is_text(v) and "\n" not in v and "\r" not in v,
                        "one line of text",
                    )
                _field(
                    parameter,
                    "source",
                    inside,
                    lambda v: v in _RUNTIME_SOURCES,
                    f"one of {sorted(_RUNTIME_SOURCES)}",
                )

    published = _field(campaign, "publishedComparison", "Snapshot", _is_list, "a list")
    for index, row in enumerate(published):
        where = f"published comparison {index}"
        for key in ("model", "effort", "result", "rerunId"):
            _field(row, key, where, _is_text, "text")
        for key in ("acceptance", "robustness"):
            _field(row, key, where, _is_non_negative, "a non-negative number")


def _check_campaign(campaign: dict) -> None:
    _check_shape(campaign)
    scoring = campaign["scoring"]
    weights = scoring["weights"]
    if set(weights) != set(_WEIGHT_LABELS):
        raise ValueError(f"Scoring weights must be exactly {sorted(_WEIGHT_LABELS)}")
    if weights["review"] <= 0:
        raise ValueError("The review weight must be above 0")
    if not campaign["runs"]:
        raise ValueError("The snapshot needs at least one run")
    if sum(weights.values()) != 100:
        raise ValueError(f"Scoring weights sum to {sum(weights.values())}, not 100")
    if set(scoring["reviewCredits"]) != set(_REVIEW_LABELS):
        raise ValueError("Review credits must cover exactly the known review outcomes")
    credits = scoring["reviewCredits"].values()
    if min(credits) != 0 or max(credits) != weights["review"]:
        raise ValueError(
            "Review credits must run from 0 up to the review weight "
            f"({weights['review']}), so the composite, its table, and the "
            "criteria chart agree"
        )

    check_ids = [check["id"] for check in campaign["checks"]]
    if len(set(check_ids)) != len(check_ids):
        raise ValueError("Check ids repeat")
    for check in campaign["checks"]:
        if check["kind"] not in _KIND_LABELS or check["baseline"] not in (
            "pass",
            "fail",
        ):
            raise ValueError(f"Check {check['id']} has an unknown kind or baseline")

    for key in ("id", "sourceRunId"):
        values = [run[key] for run in campaign["runs"]]
        repeated = sorted(value for value, n in Counter(values).items() if n > 1)
        if repeated:
            raise ValueError(f"Run {key} values repeat: {repeated}")

    currents: Counter[tuple[str, str, str]] = Counter()
    configurations: set[tuple[str, str, str]] = set()
    for run in campaign["runs"]:
        name = run["id"]
        if run["family"] not in _FAMILY_LABELS:
            raise ValueError(f"Run {name} has unknown family {run['family']!r}")
        if run["status"] not in _STATUS_LABELS:
            raise ValueError(f"Run {name} has unknown status {run['status']!r}")
        if run["review"] not in _REVIEW_LABELS:
            raise ValueError(f"Run {name} has unknown review {run['review']!r}")
        if run["effort"] not in _EFFORT_LABELS:
            raise ValueError(f"Run {name} has unknown effort {run['effort']!r}")
        if sorted(run["checks"]) != sorted(check_ids):
            raise ValueError(f"Run {name} checks do not match the declared checks")
        if any(value not in _CHECK_VALUES for value in run["checks"].values()):
            raise ValueError(f"Run {name} has a check result other than passed/failed")
        configuration = _configuration(run)
        configurations.add(configuration)
        if run["current"]:
            currents[configuration] += 1
    wrong = sorted(c for c in configurations if currents[c] != 1)
    if wrong:
        raise ValueError(f"Configurations without exactly one current run: {wrong}")
    latest: dict[tuple[str, str, str], str] = {}
    for run in campaign["runs"]:
        key = _configuration(run)
        latest[key] = max(latest.get(key, ""), run["recordedAt"])
    kinds: dict[tuple[str, str, str], set[str]] = {}
    for run in campaign["runs"]:
        kinds.setdefault(_configuration(run), set()).add(run["attempt"])
    mixed = sorted(
        c for c, found in kinds.items() if _REPEAT in found and len(found) > 1
    )
    if mixed:
        raise ValueError(
            f"A configuration mixes repeat attempts with other attempts: {mixed}"
        )
    stale = sorted(
        run["id"]
        for run in campaign["runs"]
        if run["current"]
        and (run["attempt"] != _REPEAT or _latest_repeats(campaign))
        and run["recordedAt"] != latest[_configuration(run)]
    )
    if stale:
        raise ValueError(f"Current runs older than a replaced run: {stale}")
    not_best = sorted(
        run["id"]
        for run in campaign["runs"]
        if run["current"]
        and run["attempt"] == _REPEAT
        and not _latest_repeats(campaign)
        and best_repeat_attempt(campaign, run)["id"] != run["id"]
    )
    if not_best:
        raise ValueError(
            f"Current repeat attempts that are not the best of their attempts: "
            f"{not_best}"
        )
    described: set[tuple[str, str]] = set()
    models = {(run["family"], run["model"]) for run in campaign["runs"]}
    for runtime in campaign.get("localRuntimes", []):
        key = (runtime["family"], runtime["model"])
        if key not in models:
            raise ValueError(
                f"Local runtime for {runtime['model']} has no run on the board"
            )
        if key in described:
            raise ValueError(f"Local runtime for {runtime['model']} is listed twice")
        described.add(key)
    for entry in campaign["notRun"]:
        on_board = [
            effort
            for effort in entry["efforts"]
            if (entry["family"], entry["model"], effort) in currents
        ]
        if on_board:
            raise ValueError(
                f"Not-run entry {entry['model']} lists efforts already on the board: "
                f"{on_board}"
            )

    runs = {run["id"]: run for run in campaign["runs"]}
    for published in campaign["publishedComparison"]:
        rerun = runs.get(published["rerunId"])
        if rerun is None:
            raise ValueError(
                f"Published comparison names unknown run {published['rerunId']!r}"
            )
        if (rerun["model"], rerun["effort"]) != (
            published["model"],
            published["effort"],
        ):
            raise ValueError(
                f"Published comparison {published['model']} {published['effort']} "
                f"names a rerun of {rerun['model']} {rerun['effort']}"
            )

    weekly_rounds(campaign)


def _configuration(run: dict) -> tuple[str, str, str]:
    return run["family"], run["model"], run["effort"]


# --------------------------------------------------------------------------
# Scoring and selection


def current_runs(campaign: dict) -> list[dict]:
    """The run shown on the board for each family, model, and effort."""
    return [run for run in campaign["runs"] if run["current"]]


def hidden_check_totals(run: dict, checks: list[dict]) -> tuple[int, int]:
    """Return (acceptance checks passed, robustness checks passed)."""
    passed = {"acceptance": 0, "robustness": 0}
    for check in checks:
        if run["checks"][check["id"]] == "passed":
            passed[check["kind"]] += 1
    return passed["acceptance"], passed["robustness"]


def _kind_counts(checks: list[dict]) -> tuple[int, int]:
    kinds = Counter(check["kind"] for check in checks)
    return kinds["acceptance"], kinds["robustness"]


def composite_score(run: dict, campaign: dict) -> float:
    """Weighted /100 score using the snapshot's published weights."""
    scoring = campaign["scoring"]
    weights = scoring["weights"]
    acceptance, robustness = hidden_check_totals(run, campaign["checks"])
    acceptance_total, robustness_total = _kind_counts(campaign["checks"])
    limit = campaign["board"]["timeLimitSeconds"]
    reference = scoring["tokenReference"]
    return (
        weights["acceptance"] * acceptance / acceptance_total
        + weights["robustness"] * robustness / robustness_total
        + scoring["reviewCredits"][run["review"]]
        + weights["duration"] * max(0.0, 1 - run["activeSeconds"] / limit)
        + weights["tokens"] * reference / (reference + run["freshTokens"])
    )


def repeat_attempts(campaign: dict, run: dict) -> list[dict]:
    """Every repeat attempt of the run's configuration, oldest first.

    Empty when the run is not part of a repeat study.
    """
    if run["attempt"] != _REPEAT:
        return []
    key = _configuration(run)
    attempts = [
        other
        for other in campaign["runs"]
        if other["attempt"] == _REPEAT and _configuration(other) == key
    ]
    return sorted(attempts, key=lambda other: other["recordedAt"])


def best_repeat_attempt(campaign: dict, run: dict) -> dict | None:
    """The historical best of a repeat study.

    The highest-composite completed attempt, the earliest on a tie; the
    newest attempt when none completed; None outside a repeat study.
    """
    attempts = repeat_attempts(campaign, run)
    if not attempts:
        return None
    return _best_completed_attempt(campaign, attempts)


def _latest_repeats(campaign: dict, as_of: str | None = None) -> bool:
    board = campaign["board"]
    effective = board.get("latestRepeatFrom")
    return effective is not None and effective <= (as_of or board["updatedAt"])


def _best_completed_attempt(campaign: dict, attempts: list[dict]) -> dict:
    completed = (run for run in attempts if run["status"] == "completed")
    # max keeps the earliest on tied scores. An unfinished study shows its latest run.
    return max(
        completed, key=lambda run: composite_score(run, campaign), default=attempts[-1]
    )


def _representative_attempt(campaign: dict, attempts: list[dict], as_of: str) -> dict:
    """Select the historical board row from attempts ordered oldest first."""
    latest = attempts[-1]
    if latest["attempt"] == _REPEAT and not _latest_repeats(campaign, as_of):
        return _best_completed_attempt(campaign, attempts)
    # A snapshot may designate either of two recordings at the same second.
    return next(
        (
            run
            for run in reversed(attempts)
            if run["current"] and run["recordedAt"] == latest["recordedAt"]
        ),
        latest,
    )


def _spread(values: list[float]) -> dict | None:
    if not values:
        return None
    return {
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
    }


def attempt_summary(campaign: dict, run: dict) -> dict | None:
    """Count and spread of a repeat study; None outside one.

    Statistics cover the completed attempts and are None when there are none.
    """
    attempts = repeat_attempts(campaign, run)
    if not attempts:
        return None
    completed = [other for other in attempts if other["status"] == "completed"]
    return {
        "count": len(attempts),
        "completed": len(completed),
        "composite": _spread([composite_score(o, campaign) for o in completed]),
        "checks_passed": _spread([_total(o, campaign) for o in completed]),
    }


def _attempt_label(run: dict, campaign: dict) -> str:
    """Explain how a completed board row was selected from its attempts."""
    if not run["current"] or run["status"] != "completed":
        return ""
    count = len(repeat_attempts(campaign, run))
    policy = "latest" if _latest_repeats(campaign) else "best"
    return f"{policy} of {count} attempts" if count >= 2 else ""


def _with_attempt_label(text: str, run: dict, campaign: dict) -> str:
    marker = _attempt_label(run, campaign)
    return f"{text} · {marker}" if marker else text


def order_completed_runs(campaign: dict) -> list[dict]:
    """Current completed runs by checks passed, then review credit, then time."""
    credits = campaign["scoring"]["reviewCredits"]
    completed = [run for run in current_runs(campaign) if run["status"] == "completed"]
    return sorted(
        completed,
        key=lambda run: (
            -_total(run, campaign),
            -credits[run["review"]],
            run["activeSeconds"],
        ),
    )


def top_composite_runs(campaign: dict, count: int) -> list[dict]:
    """Current completed runs with the highest composite, at most count.

    Candidates come from order_completed_runs, so incomplete and replaced runs
    never appear; the sort is stable, so equal composites keep that order.
    """
    ranked = sorted(
        order_completed_runs(campaign),
        key=lambda run: -composite_score(run, campaign),
    )
    return ranked[:count]


def _publication_day(run: dict) -> str:
    """Legacy recordings predate publication tracking."""
    return run.get("publishedOn", _date(run["recordedAt"]))


def _published_ids(
    campaign: dict, day: str, members: list[dict], *, before: bool = False
) -> set[str]:
    """Resolve a publication cutoff. Append order distinguishes imports on the same UTC day."""
    runs = campaign["runs"]
    ids = {r["id"] for r in members}
    positions = [i for i, run in enumerate(runs) if run["id"] in ids]
    limit = min(positions) - 1 if before else max(positions)
    available = set()
    for i, run in enumerate(runs):
        published = _publication_day(run)
        if published < day or (
            published == day and ("publishedOn" not in run or i <= limit)
        ):
            available.add(run["id"])
    return available


def _initial_members(members: list[dict], day: str) -> list[dict]:
    return [
        r for r in members if max(_publication_day(r), _date(r["recordedAt"])) <= day
    ]


def _weekly_members(
    edition: dict, by_id: dict, used: set[str], through: str
) -> list[dict]:
    ids = _field(edition, "runIds", "Weekly round", _is_text_list, "a list of run IDs")
    if not ids:
        raise ValueError("Weekly round needs at least one recording")
    members = []
    configs = set()
    for run_id in ids:
        run = by_id.get(run_id)
        if run is None or run_id in used:
            raise ValueError(f"Unknown or repeated weekly run ID {run_id!r}")
        key = _configuration(run)
        family = run["family"]
        cloud = family in _WEEKLY_FAMILIES
        # Rounds are irregular and may rerun any number of configurations,
        # but each configuration at most once.
        if key in configs or (
            not cloud and (family != "qwen" or run["attempt"] != _REPEAT)
        ):
            raise ValueError(f"Invalid weekly selection for {run_id!r}")
        if max(_date(run["recordedAt"]), _publication_day(run)) > through:
            raise ValueError(f"Weekly run {run_id!r} was recorded after its round date")
        used.add(run_id)
        configs.add(key)
        members.append(run)
    return members


def _following_round(
    editions: list, day: str, by_id: dict
) -> tuple[str, list[dict]] | None:
    """Date and members of the round after day, or None for the newest round."""
    later = [
        e
        for e in editions
        if isinstance(e, dict) and isinstance(e.get("date"), str) and e["date"] > day
    ]
    if not later:
        return None
    following = min(later, key=lambda e: e["date"])
    ids = following.get("runIds")
    if not _is_text_list(ids) or not ids or any(i not in by_id for i in ids):
        raise ValueError(f"Weekly round {following['date']} has invalid run IDs")
    return following["date"], [by_id[i] for i in ids]


def weekly_rounds(campaign: dict) -> list[dict]:
    """Resolve dated comparisons and next selections using scores available at the time."""
    if "weeklyRounds" not in campaign:
        return []
    editions = _field(campaign, "weeklyRounds", "Snapshot", _is_list, "a list")
    by_id = {run["id"]: run for run in campaign["runs"]}
    scored = sorted(
        (run for run in campaign["runs"] if run["status"] == "completed"),
        key=lambda run: run["recordedAt"],
    )
    dates = set()
    used: set[str] = set()
    rounds = []
    for edition in editions:
        day = _field(
            edition,
            "date",
            "Weekly round",
            _is_timestamp(_DATE_FORMAT),
            "a YYYY-MM-DD date",
        )
        if day in dates:
            raise ValueError(f"Duplicate weekly round date {day}")
        dates.add(day)
        through = day
        if "through" in edition:
            through = _field(
                edition,
                "through",
                "Weekly round",
                _is_timestamp(_DATE_FORMAT),
                "a YYYY-MM-DD date",
            )
            if through < day:
                raise ValueError("Weekly round ends before its publication date")
        members = _weekly_members(edition, by_id, used, through)
        references = edition.get("previousRunIds", {})
        transition = not _latest_repeats(campaign, day) and _latest_repeats(
            campaign, through
        )
        expected = {
            run["id"] for run in members if transition and run["family"] == "qwen"
        }
        if not isinstance(references, dict) or set(references) != expected:
            raise ValueError(
                "Weekly transition needs the previous published run ID for each local rerun"
            )
        cutoff = max(run["recordedAt"] for run in members)
        published = _published_ids(campaign, through, members)
        if references:
            initial = _initial_members(members, day)
            previous_ids = _published_ids(campaign, day, initial or members)
            previous_cutoff = max(
                (r["recordedAt"] for r in initial), default=day + "T23:59:59Z"
            )
        available = [
            r for r in scored if r["recordedAt"] <= cutoff and r["id"] in published
        ]
        # A round's next reruns rank the board readers saw while it was the
        # newest round: today's board, or every run published before the next
        # round's reruns were imported once the round is archived.
        following = _following_round(editions, day, by_id)
        newest = following is None
        if newest:
            pool = scored
        else:
            next_day, next_members = following
            shown = _published_ids(campaign, next_day, next_members, before=True)
            pool = [r for r in scored if r["id"] in shown]
        latest = {_configuration(run): run for run in pool}
        # Keep the podium's stable order for exact ties and ignore later current flags.
        board = {
            **campaign,
            "runs": [
                dict(run, current=True)
                for run in campaign["runs"]
                if latest.get(_configuration(run)) is run
            ],
        }
        ranked = top_composite_runs(board, len(latest))
        families = {
            family: {"comparisons": [], "next": []} for family in _WEEKLY_FAMILIES
        }
        for run in members:
            key = _configuration(run)
            prior = [
                other
                for other in available
                if other["recordedAt"] < run["recordedAt"]
                and _configuration(other) == key
            ]
            if not prior:
                raise ValueError(
                    f"Weekly run {run['id']!r} has no earlier scored attempt"
                )
            # The cutover edition compares local reruns with the board readers saw at publication.
            previous = prior[-1]
            if run["id"] in references:
                baseline_id = references[run["id"]]
                previous = next(
                    (other for other in prior if other["id"] == baseline_id), None
                )
                if (
                    previous is None
                    or previous["id"] not in previous_ids
                    or previous["recordedAt"] > previous_cutoff
                ):
                    raise ValueError(
                        f"Invalid previous weekly reference for {run['id']!r}: {baseline_id!r}"
                    )
            elif run["family"] == "qwen" and not _latest_repeats(campaign, day):
                previous = _best_completed_attempt(campaign, prior)
            group = families.setdefault(run["family"], {"comparisons": [], "next": []})
            group["comparisons"].append({"previous": previous, "run": run})
        for family, group in families.items():
            # Every cloud family records the lineup this round showed, so a later
            # round's markers compare with it even when the family was not rerun.
            if family in _WEEKLY_FAMILIES:
                group["next"] = [run for run in ranked if run["family"] == family][:3]
        result = {"date": day, "families": families}
        if through != day:
            result["through"] = through
        if "assessment" in edition:
            assessment = _field(
                edition, "assessment", f"Weekly round {day}", _is_dict, "an object"
            )
            where = f"Weekly assessment for {day}"
            for field in ("model", "summary"):
                _field(
                    assessment,
                    field,
                    where,
                    lambda v: _is_text(v) and bool(v.strip()),
                    "nonblank text",
                )
            notes = _field(
                assessment, "runs", where, _is_dict, "an object keyed by run ID"
            )
            if set(notes) != set(edition["runIds"]) or not all(
                _is_text(note) and note.strip() for note in notes.values()
            ):
                raise ValueError(
                    f"{where} needs one nonblank assessment per reported run"
                )
            result["assessment"] = assessment
        rounds.append(result)
    return sorted(rounds, key=lambda edition: edition["date"], reverse=True)


def _total(run: dict, campaign: dict) -> int:
    return sum(hidden_check_totals(run, campaign["checks"]))


def preset_quality_bar(campaign: dict) -> int:
    """Hidden checks a run must pass to appear in a criteria chart preset.

    The low median of hidden checks passed among current completed runs, so
    the bar follows the board as runs are added; 0 when none completed.
    """
    totals = [_total(run, campaign) for run in order_completed_runs(campaign)]
    return statistics.median_low(totals) if totals else 0


def criteria_presets(campaign: dict) -> list[dict]:
    """Presets for the criteria chart, in display order.

    Each is {"id", "label", "runIds"}. "all" holds every completed run in
    page order. Every other preset holds at most _PRESET_RUN_COUNT runs that
    pass preset_quality_bar and is left out when it would be empty; rankings
    are stable sorts, so runs equal on a measure keep the page order.
    """
    ordered = order_completed_runs(campaign)
    if not ordered:
        return []
    bar = preset_quality_bar(campaign)
    qualifying = [run for run in ordered if _total(run, campaign) >= bar]

    def ranked(key) -> list[dict]:
        return sorted(qualifying, key=key)

    def family(name: str) -> list[dict]:
        return [run for run in qualifying if run["family"] == name]

    first_of_family: dict[str, dict] = {}
    for run in qualifying:
        first_of_family.setdefault(run["family"], run)
    selections = [
        ("top-checks", "Top checks", qualifying),
        (
            "top-composite",
            "Top composite",
            ranked(lambda run: -composite_score(run, campaign)),
        ),
        ("fastest", "Fastest", ranked(lambda run: run["activeSeconds"])),
        ("cheapest", "Cheapest", ranked(lambda run: run["freshTokens"])),
        *(
            (f"top-{name}", f"Top {_FAMILY_SHORT[name]}", family(name))
            for name in _FAMILY_LABELS
        ),
        ("one-per-family", "One per family", list(first_of_family.values())),
    ]
    presets = [
        {"id": "all", "label": "All runs", "runIds": [run["id"] for run in ordered]}
    ]
    presets.extend(
        {
            "id": preset_id,
            "label": label,
            "runIds": [run["id"] for run in runs[:_PRESET_RUN_COUNT]],
        }
        for preset_id, label, runs in selections
        if runs
    )
    return presets


def _baseline_total(campaign: dict) -> int:
    return sum(check["baseline"] == "pass" for check in campaign["checks"])


# --------------------------------------------------------------------------
# Formatting


def _duration(seconds: float) -> str:
    # Half-up, not Python's banker's rounding: 282.5 seconds shows as 4m 43s.
    whole = int(seconds + 0.5)
    return f"{whole // 60}m {whole % 60:02d}s"


def _tokens(run: dict) -> str:
    count = f"{run['freshTokens']:,}"
    return f"at least {count}" if run.get("freshTokensLowerBound") else count


def _quota(value: float | None) -> str:
    return _NOT_REPORTED if value is None else f"{value:g} pp"


def _usd(amount: float | None) -> str:
    return _NOT_REPORTED if amount is None else f"${amount:.2f}"


def _signed(change: int) -> str:
    if change < 0:
        return f"−{-change}"
    return f"+{change}" if change > 0 else "0"


def _percent(value: float) -> str:
    return f"{max(0.0, min(100.0, value)):.2f}%"


def _whole_percent(part: int, whole: int) -> str:
    """Share as a whole percent, halves rounded up: 3 of 7 -> "43%"."""
    if whole == 0:
        return "0%"
    return f"{math.floor(part * 100 / whole + 0.5)}%"


def _missed(run: dict, checks: list[dict]) -> str:
    missed = [check["id"] for check in checks if run["checks"][check["id"]] != "passed"]
    return ", ".join(missed) or "None"


def _date(timestamp: str) -> str:
    return timestamp[:10]


_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _display_date(day: str) -> str:
    year, month, date_of_month = day.split("-")
    return f"{_MONTHS[int(month) - 1]} {int(date_of_month)}, {year}"


def _time(day: str) -> str:
    return f'<time datetime="{_attr(day)}">{_display_date(day)}</time>'


def _run_label(run: dict) -> str:
    label = f"{run['model']}, {_EFFORT_LABELS[run['effort']]}"
    return f"{label}, first attempt" if run["attempt"] == "first" else label


def _outcome(run: dict) -> str:
    if run["status"] == "completed":
        return _REVIEW_LABELS[run["review"]]
    return _STATUS_LABELS[run["status"]]


# --------------------------------------------------------------------------
# Building blocks


def _region(
    name: str,
    label: str,
    caption: str,
    header: list[str],
    rows: list[str],
    *,
    hide_caption: bool = False,
) -> str:
    head = "".join(f'<th scope="col">{_text(cell)}</th>' for cell in header)
    body = "\n".join(rows)
    caption_attr = ' class="sr-only"' if hide_caption else ""
    return (
        f'<div class="benchmarks-table-region" role="region" tabindex="0" '
        f'aria-label="{_attr(label)}">\n'
        f'<table class="benchmarks-table" data-table="{_attr(name)}">\n'
        f"<caption{caption_attr}>{_text(caption)}</caption>\n"
        f"<thead><tr>{head}</tr></thead>\n"
        f"<tbody>\n{body}\n</tbody>\n"
        "</table>\n</div>"
    )


def _row(
    cells: list[str],
    run_id: str | None = None,
    *,
    data: dict[str, str] | None = None,
    row_header: int = 0,
) -> str:
    attributes = {"run-id": run_id} if run_id else {}
    attributes.update(data or {})
    hook = "".join(f' data-{key}="{_attr(value)}"' for key, value in attributes.items())
    rendered = [
        (
            f'<th scope="row">{_text(cell)}</th>'
            if index == row_header
            else f"<td>{_text(cell)}</td>"
        )
        for index, cell in enumerate(cells)
    ]
    return f"<tr{hook}>{''.join(rendered)}</tr>"


def _section(slug: str, title: str, body: str, *, wrap: bool = True) -> str:
    inner = (
        f'<h2 id="benchmarks-{slug}-title">{_text(title)}</h2>\n{body}'
        if wrap
        else body
    )
    return (
        f'<section class="section benchmarks-section" data-section="{slug}" '
        f'aria-labelledby="benchmarks-{slug}-title">\n'
        f'<div class="container">\n{inner}\n</div>\n</section>'
    )


def _sub_section(slug: str, title: str, body: str) -> str:
    return (
        f'<section class="benchmarks-subsection" data-section="{slug}" '
        f'aria-labelledby="benchmarks-{slug}-title">\n'
        f'<h3 id="benchmarks-{slug}-title">{_text(title)}</h3>\n{body}\n</section>'
    )


def _prose(
    *paragraphs: str,
    items: list[str] | None = None,
    hook: str = "",
    extra: str = "",
) -> str:
    parts = [f"<p>{_text(paragraph)}</p>" for paragraph in paragraphs]
    if items is not None:
        data = f' data-list="{_attr(hook)}"' if hook else ""
        parts.append(
            f"<ul{data}>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
        )
    attributes = f' class="benchmarks-prose{extra}"'
    return f"<div{attributes}>\n" + "\n".join(parts) + "\n</div>"


def _notes_block(chart: str, paragraphs: list[str]) -> str:
    body = "\n".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
    return (
        f'<div class="benchmarks-prose bench-chart-notes" data-notes="{chart}">\n'
        f"{body}\n</div>"
    )


def _tip(title: str, subtitle: str, lead: tuple[str, str], rows: list) -> str:
    """A data-tip attribute: the structured tooltip page script draws."""
    data = {
        "title": title,
        "subtitle": subtitle,
        "lead": {"value": lead[0], "label": lead[1]},
        "rows": [[label, value] for label, value in rows],
    }
    return f' data-tip="{_attr(json.dumps(data, ensure_ascii=False))}"'


def _run_name(run: dict) -> str:
    return f"{run['model']} · {_EFFORT_LABELS[run['effort']]}"


def _legend_toggle(
    attribute: str, value: str, label: str, swatch: str = "", family: str = ""
) -> str:
    colour = f' data-family="{family}"' if family else ""
    return (
        # Disabled until website/script.js enables it: without JavaScript a
        # toggle is a label, not a focusable button that does nothing.
        f'<button type="button" class="bench-legend-toggle" disabled '
        f'data-toggle-attr="{attribute}" data-toggle-value="{_attr(value)}">'
        f'<span class="bench-swatch{swatch}"{colour} aria-hidden="true"></span>'
        f"<span>{_text(label)}</span></button>"
    )


def _legend(toggles: list[str], static: str = "") -> str:
    """Series toggles below a plot. Without JavaScript they read as labels."""
    return (
        '<div class="bench-legend" role="group" aria-label="Legend: show or hide '
        'series">'
        + "".join(toggles)
        + static
        + '<button type="button" class="bench-show-all" hidden>Show all</button>'
        + '<span class="bench-legend-hint">Click or tap to hide or show · double-click '
        + "to show only one</span></div>"
    )


def _family_legend(families: list[str], static: str = "") -> str:
    return _legend(
        [
            _legend_toggle("family", family, _FAMILY_SHORT[family], family=family)
            for family in families
        ],
        static,
    )


def _figure(chart: str, title: str, description: str, body: str) -> str:
    return (
        f'<figure class="bench-chart" data-chart="{chart}" '
        f'aria-labelledby="bench-{chart}-title">\n'
        f'<h3 class="bench-chart-title" id="bench-{chart}-title">{_text(title)}</h3>\n'
        f'<p class="bench-chart-subtitle">{_text(description)}</p>\n'
        f"{body}\n</figure>"
    )


def _families_present(runs: list[dict]) -> list[str]:
    present = {run["family"] for run in runs}
    return [family for family in _FAMILY_LABELS if family in present]


def _run_cells(run: dict, campaign: dict) -> list[str]:
    checks = campaign["checks"]
    acceptance_total, robustness_total = _kind_counts(checks)
    acceptance, robustness = hidden_check_totals(run, checks)
    return [
        f"{acceptance}/{acceptance_total}",
        f"{robustness}/{robustness_total}",
        f"{acceptance + robustness}/{acceptance_total + robustness_total}",
        _missed(run, checks),
        _REVIEW_LABELS[run["review"]],
        _duration(run["activeSeconds"]),
        _tokens(run),
        _quota(run["quota"]["fiveHourPp"]),
        _quota(run["quota"]["weeklyPp"]),
        _usd(run["usd"]["amount"]),
    ]


_RUN_HEADER = [
    "Acceptance",
    "Robustness",
    "Hidden total",
    "Missed checks",
    "Review",
    "Active time",
    "Fresh tokens",
    "5-hour quota",
    "Weekly quota",
    "USD",
]


def _notes(runs: list[dict]) -> list[str]:
    items = []
    for run in runs:
        notes = list(run["notes"])
        if run["attempt"] == "retry":
            notes.insert(0, "Retry; the earlier attempt is listed under earlier runs.")
        elif run["attempt"] == "rerun" and run["current"]:
            notes.insert(0, "Rerun; the replaced run is listed under earlier runs.")
        for note in notes:
            items.append(f"<strong>{_text(_run_label(run))}</strong>: {_text(note)}")
    return items


def _check_pass_counts(campaign: dict) -> tuple[list[tuple[dict, int]], int]:
    completed = order_completed_runs(campaign)
    counts = [
        (
            check,
            sum(run["checks"][check["id"]] == "passed" for run in completed),
        )
        for check in campaign["checks"]
    ]
    return counts, len(completed)


# --------------------------------------------------------------------------
# Generated sections


def _summary_section(campaign: dict) -> str:
    board = campaign["board"]
    runs = campaign["runs"]
    total = len(campaign["checks"])
    models = len({(run["family"], run["model"]) for run in runs})
    families = [_FAMILY_SHORT[f] for f in _families_present(runs)]
    configurations = len(current_runs(campaign))
    first = min(_date(run["recordedAt"]) for run in runs)
    last = max(_date(run["recordedAt"]) for run in runs)
    ordered = order_completed_runs(campaign)
    best = max((_total(run, campaign) for run in ordered), default=0)
    at_best = sum(_total(run, campaign) == best for run in ordered)
    tiles = [
        (f"{best}/{total}", f"top score, reached by {at_best} of {len(ordered)} runs"),
        (f"{len(ordered)} of {configurations}", "current runs completed the workflow"),
        (str(models), "models from " + ", ".join(families)),
    ]
    stats = "".join(
        f'<div class="bench-stat"><span class="bench-stat-value">{_text(value)}'
        f'</span><span class="bench-stat-label">{_text(label)}</span></div>'
        for value, label in tiles
    )
    stats += (
        '<div class="bench-stat"><span class="bench-stat-value">'
        f'{_time(board["updatedAt"])}</span>'
        '<span class="bench-stat-label">last updated</span></div>'
    )
    body = (
        f'<h2 id="benchmarks-summary-title">{_text(board["title"])} leaderboard</h2>\n'
        f'<div class="bench-stats">{stats}</div>\n'
        '<div class="benchmarks-prose bench-summary">\n'
        f"<p>{models} models, {configurations} model and effort configurations, "
        f"{len(runs)} recorded runs between {_time(first)} and {_time(last)} "
        f"(UTC). {len(ordered)} of the current runs completed the workflow. "
        f'Last updated {_time(board["updatedAt"])}.</p>\n'
        "</div>"
    )
    return (
        f'<section id="{_attr(board["id"])}" class="section benchmarks-section '
        f'benchmarks-summary" data-section="summary" '
        f'aria-labelledby="benchmarks-summary-title">\n'
        f'<div class="container">\n{body}\n</div>\n</section>'
    )


_TOP_RUN_COUNT = 3
_BEFORE_WEEKLY = "Before reruns"
_CURRENT = "Current"


class _RankPoint(NamedTuple):
    label: str
    rank: int | None
    recording: dict | None
    weekly_rerun: bool | None


class _PodiumStanding(NamedTuple):
    day: str | None
    weekly: bool
    leaders: list[dict]
    round: str | None


def _historical_board(
    campaign: dict, recordings: list[dict], as_of: str, available: set[str]
) -> dict:
    attempts: dict[tuple[str, str, str], list[dict]] = {}
    for run in recordings:
        if run["id"] in available:
            attempts.setdefault(_configuration(run), []).append(run)
    representatives = {
        _representative_attempt(campaign, group, as_of)["id"]
        for group in attempts.values()
    }
    # Rank in original snapshot order, the podium's final tiebreaker.
    return {
        **campaign,
        "runs": [
            dict(run, current=True)
            for run in campaign["runs"]
            if run["id"] in representatives
        ],
    }


def _podium_history(
    campaign: dict, top: list[dict]
) -> tuple[dict[str, list[_RankPoint]], list[_PodiumStanding]]:
    editions = sorted(
        campaign.get("weeklyRounds", []), key=lambda edition: edition["date"]
    )
    if not editions:
        return {}, []
    recordings = sorted(campaign["runs"], key=lambda run: run["recordedAt"])
    timestamps = [run["recordedAt"] for run in recordings]
    by_id = {run["id"]: run for run in recordings}
    first_members = [by_id[key] for key in editions[0]["runIds"]]
    first_day = editions[0]["date"]
    start = min(run["recordedAt"] for run in first_members)
    checkpoints = [
        (
            _BEFORE_WEEKLY,
            bisect_left(timestamps, start),
            None,
            _published_ids(campaign, first_day, first_members, before=True),
            None,
        )
    ]
    for edition in editions:
        members = [by_id[key] for key in edition["runIds"]]
        day = edition["date"]
        through = edition.get("through", day)
        stages = [(through, members)]
        if through != day:
            initial = _initial_members(members, day)
            if initial:
                stages.insert(0, (day, initial))
        for published_day, stage in stages:
            end = max(run["recordedAt"] for run in stage)
            checkpoints.append(
                (
                    published_day,
                    bisect_right(timestamps, end),
                    {_configuration(r) for r in stage},
                    _published_ids(campaign, published_day, stage),
                    day,
                )
            )
    last_day, last_stop, _, last_available, _ = checkpoints[-1]
    if (
        last_stop < len(recordings)
        or len(last_available) != len(recordings)
        or _latest_repeats(campaign, last_day) != _latest_repeats(campaign)
    ):
        checkpoints.append((_CURRENT, len(recordings), None, set(), None))

    history: dict[str, list[_RankPoint]] = {run["id"]: [] for run in top}
    standings = []
    for label, stop, participants, available, round_day in checkpoints:
        if label == _CURRENT:
            board = campaign
        else:
            checkpoint_date = first_day if label == _BEFORE_WEEKLY else label
            board = _historical_board(
                campaign, recordings[:stop], checkpoint_date, available
            )
        representatives = {_configuration(run): run for run in current_runs(board)}
        ranked = top_composite_runs(board, len(representatives))
        weekly = participants is not None
        as_of = (
            label
            if weekly
            else max(
                (
                    max(_date(r["recordedAt"]), _publication_day(r))
                    for r in current_runs(board)
                ),
                default=None,
            )
        )
        standings.append(
            _PodiumStanding(as_of, weekly, ranked[:_TOP_RUN_COUNT], round_day)
        )
        positions = {_configuration(run): rank for rank, run in enumerate(ranked, 1)}
        for run in top:
            key = _configuration(run)
            history[run["id"]].append(
                _RankPoint(
                    label,
                    positions.get(key),
                    representatives.get(key),
                    key in participants if participants is not None else None,
                )
            )
    return history, standings


def podium_rank_history(campaign: dict) -> dict[str, list[tuple[str, int | None]]]:
    """Overall positions for today's podium at each rerun round, after the pre-rerun board."""
    points, _ = _podium_history(campaign, top_composite_runs(campaign, _TOP_RUN_COUNT))
    return {
        key: [(point.label, point.rank) for point in series]
        for key, series in points.items()
    }


def _rank_label(rank: int | None) -> str:
    return "Unranked" if rank is None else f"#{rank}"


def _scored_run_tip(
    run: dict, campaign: dict, subtitle: str, extra_rows: tuple = ()
) -> str:
    acceptance, robustness = hidden_check_totals(run, campaign["checks"])
    total_a, total_r = _kind_counts(campaign["checks"])
    return _tip(
        _run_name(run),
        subtitle,
        (f"{composite_score(run, campaign):.2f}", "composite /100"),
        [
            ("Acceptance", f"{acceptance}/{total_a}"),
            ("Robustness", f"{robustness}/{total_r}"),
            ("Review", _REVIEW_LABELS[run["review"]]),
            ("Active time", _duration(run["activeSeconds"])),
            ("Fresh tokens", _tokens(run)),
            *extra_rows,
        ],
    )


def _rank_point_tip(point: _RankPoint, run: dict, campaign: dict) -> str:
    day = point.label if point.weekly_rerun is None else _display_date(point.label)
    rows = [("Checkpoint", day)]
    if point.weekly_rerun is not None:
        rows.append(("Rerun in round", "Yes" if point.weekly_rerun else "No"))
    record = point.recording
    if record is not None:
        rows.append(("Recorded", _display_date(_date(record["recordedAt"]))))
        if point.rank is not None:
            return _scored_run_tip(
                record,
                campaign,
                record["client"],
                (
                    ("Overall rank", _rank_label(point.rank)),
                    *rows,
                    (
                        "Hidden checks",
                        f"{_total(record, campaign)}/{len(campaign['checks'])}",
                    ),
                ),
            )
        rows.append(("Outcome", _outcome(record)))
    subtitle = record["client"] if record is not None else "No recording yet"
    return _tip(_run_name(run), subtitle, ("Unranked", "overall rank"), rows)


def _rank_chart(
    history: list[_RankPoint], lowest_rank: int, run: dict, campaign: dict
) -> str:
    if not history:
        return ""
    caption = "<figcaption>Rank across reruns</figcaption>"
    latest_edition = next(
        point for point in reversed(history) if point.weekly_rerun is not None
    )
    if not latest_edition.weekly_rerun:
        return (
            f'<figure class="bench-rank-history">{caption}<p><strong>{_rank_label(history[-1].rank)}</strong></p>'
            "<p>No rerun this round</p></figure>\n"
        )
    marks = []
    entries = []
    targets = []
    previous_point = None
    step = 134 / (len(history) - 1)
    for index, point in enumerate(history):
        label, rank = point.label, point.rank
        when = _text(label) if point.weekly_rerun is None else _time(label)
        entries.append(f"<li>{when} · <strong>{_rank_label(rank)}</strong></li>")
        x = 5 + step * index
        left = 0 if index == 0 else x - step / 2
        right = 144 if index == len(history) - 1 else x + step / 2
        targets.append(
            f'<rect x="{left:.4f}" y="0" width="{right-left:.4f}" height="42" fill="transparent" '
            f'role="img" tabindex="0" aria-label="{_attr(label)} · {_rank_label(rank)}" data-family="{_attr(run["family"])}"'
            f"{_rank_point_tip(point, run, campaign)}/>"
        )
        if rank is None:
            previous_point = None
            continue
        y = 5 + 32 * (rank - 1) / max(1, lowest_rank - 1)
        if previous_point is not None:
            last_x, last_y = previous_point
            marks.append(
                f'<line x1="{last_x:.2f}" y1="{last_y:.2f}" x2="{x:.2f}" y2="{y:.2f}" stroke="currentColor" stroke-width="2"/>'
            )
        previous_point = x, y
        latest = index == len(history) - 1
        radius = 3.5 if latest else 2.5
        marks.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{radius}" fill="currentColor"/>'
        )

    return (
        f'<figure class="bench-chart bench-rank-history" data-chart="rerun-rank">{caption}'
        '<svg viewBox="0 0 144 42" role="group" aria-label="Rank by checkpoint">'
        f'{"".join(marks)}{"".join(targets)}</svg>'
        f'<p>{_rank_label(history[-2].rank)} <span aria-hidden="true">→</span>'
        f' <span class="sr-only">to</span> <strong>{_rank_label(history[-1].rank)}</strong></p>'
        f'<details><summary>Ranks by date</summary><ol>{"".join(entries)}</ol></details></figure>\n'
    )


def _rounds_in_spot(standings: list[_PodiumStanding], rank: int, run: dict) -> int:
    """Consecutive rerun rounds holding the spot; a round's stages count once."""
    rounds: set[str] = set()
    for standing in reversed(standings):
        if not standing.weekly:
            continue
        if rank > len(standing.leaders) or _configuration(
            standing.leaders[rank - 1]
        ) != _configuration(run):
            break
        rounds.add(standing.round)
    return len(rounds)


def _rank_comparison(
    standings: list[_PodiumStanding], rank: int, run: dict, campaign: dict
) -> str:
    if len(standings) < 2:
        return ""
    previous = standings[-2]
    holder = previous.leaders[rank - 1] if rank <= len(previous.leaders) else None
    if holder and _configuration(holder) == _configuration(run):
        rounds = _rounds_in_spot(standings, rank, run)
        if rounds < 2:
            return ""
        text = f"<strong>#{rank} for {rounds} rounds</strong>"
    else:
        when = _time(previous.day) if previous.day else _BEFORE_WEEKLY
        name_and_score = (
            f"<strong>{_text(_run_name(holder))}</strong> · {composite_score(holder, campaign):.2f}/100"
            if holder
            else "No previous holder"
        )
        text = f"<span>Previous #{rank} · {when}</span> {name_and_score}"
    return f'<p class="bench-rank-comparison">{text}</p>\n'


def _top_run_card(
    rank: int, run: dict, campaign: dict, rank_chart: str, comparison: str
) -> str:
    checks = campaign["checks"]
    acceptance_total, robustness_total = _kind_counts(checks)
    acceptance, robustness = hidden_check_totals(run, checks)
    details = [
        (
            "Hidden checks",
            f"{acceptance + robustness}/{acceptance_total + robustness_total}",
        ),
        ("Acceptance", f"{acceptance}/{acceptance_total}"),
        ("Robustness", f"{robustness}/{robustness_total}"),
        ("Missed checks", _missed(run, checks)),
        ("Review", _REVIEW_LABELS[run["review"]]),
        ("Active time", _duration(run["activeSeconds"])),
        ("Fresh tokens", _tokens(run)),
        ("USD", _usd(run["usd"]["amount"])),
        ("Recorded", _date(run["recordedAt"])),
    ]
    rows = "".join(
        f"<div><dt>{_text(label)}</dt><dd>{_text(value)}</dd></div>"
        for label, value in details
    )
    return (
        f'<li class="bench-podium-card" data-rank="{rank}" '
        f'data-run-id="{_attr(run["id"])}" data-family="{_attr(run["family"])}">\n'
        f'<p class="bench-podium-rank">#{rank}</p>\n'
        f'<h3 class="bench-podium-model">{_text(run["model"])}</h3>\n'
        f'<p class="bench-podium-config">{_text(_EFFORT_LABELS[run["effort"]])}'
        f' · {_text(_with_attempt_label(run["client"], run, campaign))}</p>\n'
        '<p class="bench-podium-score"><span class="bench-podium-score-value">'
        f"{composite_score(run, campaign):.2f}</span>"
        '<span class="bench-podium-score-label">/100 composite</span></p>\n'
        f"{rank_chart}{comparison}"
        f'<dl class="bench-podium-details">{rows}</dl>\n'
        "</li>"
    )


def _top_runs_section(campaign: dict) -> str:
    top = top_composite_runs(campaign, _TOP_RUN_COUNT)
    weights = campaign["scoring"]["weights"]
    shares = ", ".join(
        f"{_WEIGHT_LABELS[key]} {weights[key]}%" for key in _WEIGHT_LABELS
    )
    if top:
        title = f"Top {len(top)} by composite score"
        history, standings = _podium_history(campaign, top)
        lowest_rank = max(
            (
                point.rank
                for series in history.values()
                for point in series
                if point.rank is not None
            ),
            default=1,
        )
        cards = "\n".join(
            _top_run_card(
                rank,
                run,
                campaign,
                _rank_chart(history.get(run["id"], []), lowest_rank, run, campaign),
                _rank_comparison(standings, rank, run, campaign),
            )
            for rank, run in enumerate(top, 1)
        )
        listing = f'<ol class="bench-podium">\n{cards}\n</ol>'
        notes = _prose(
            "Ranked by composite score among current runs that completed the "
            f"workflow. Weights: {shares}. The weights are an operator choice; "
            "the charts and tables below show every run and its raw hidden-check "
            "counts.",
            extra=" bench-podium-notes",
        )
    else:
        title = "Top runs by composite score"
        listing = ""
        notes = _prose(
            "No run has completed the workflow yet, so no run is ranked.",
            extra=" bench-podium-notes",
        )
    body = "\n".join(part for part in (listing, notes) if part)
    return (
        '<section class="section benchmarks-section benchmarks-top-runs" '
        'data-section="top-runs" aria-labelledby="benchmarks-top-runs-title">\n'
        '<div class="container">\n'
        f'<h2 id="benchmarks-top-runs-title">{_text(title)}</h2>\n{body}\n'
        "</div>\n</section>"
    )


def _weekly_family(
    campaign: dict,
    day: str,
    family: str,
    group: dict,
    assessment: dict | None,
    previous_lineup: list[dict] | None,
) -> str:
    comparisons = group["comparisons"]
    count = len(comparisons)
    name = _FAMILY_SHORT[family]
    plural = "s" if count != 1 else ""
    if family not in _WEEKLY_FAMILIES:
        progress = f"{count} local rerun{plural}"
    elif count:
        progress = f"{count} rerun{plural}"
    else:
        progress = "No reruns this round"
    heading = f"<h4>{name} <span>{progress}</span></h4>"
    parts = [heading]
    if count:
        total = len(campaign["checks"])
        rows = []
        for pair in comparisons:
            previous, run = pair["previous"], pair["run"]
            before = f"{composite_score(previous, campaign):.2f}"
            after, change = _outcome(run), "—"
            if run["status"] == "completed":
                after = f"{composite_score(run, campaign):.2f}"
                change = f"{float(after) - float(before):+.2f}".replace("-", "−")
            checks = f"{_total(previous, campaign)} → {_total(run, campaign)} / {total}"
            rows.append(_row([_run_name(run), before, after, change, checks]))
        recording_days = sorted(
            {_date(pair["run"]["recordedAt"]) for pair in comparisons}
        )
        previous_heading = (
            "Previous board best"
            if family == "qwen" and not _latest_repeats(campaign, day)
            else "Previous"
        )
        label = f"{name} reruns for {', '.join(recording_days)}"
        parts.append(
            _region(
                "weekly-" + family,
                label,
                label,
                [
                    "Model and effort",
                    previous_heading,
                    "Rerun",
                    "Change",
                    "Hidden checks",
                ],
                rows,
                hide_caption=True,
            )
        )
        if assessment is not None:
            items = [
                f"<strong>{_text(_run_name(pair['run']))}</strong><br>{_text(assessment['runs'][pair['run']['id']])}"
                for pair in comparisons
            ]
            parts.append(_prose(items=items))
    if group["next"]:
        # A configuration moves in when it was outside the family's previous
        # lineup; the first lineup compares with this round's reruns instead.
        if previous_lineup:
            incumbents = {_configuration(run) for run in previous_lineup}
        elif comparisons:
            incumbents = {_configuration(pair["run"]) for pair in comparisons}
        else:
            incumbents = {_configuration(run) for run in group["next"]}
        labels = [
            _run_name(run)
            + (" (moves in)" if _configuration(run) not in incumbents else "")
            for run in group["next"]
        ]
        parts.append(
            "<p><strong>Next reruns</strong> · "
            + " &nbsp;/&nbsp; ".join(map(_text, labels))
            + "</p>"
        )
    return (
        f'<div class="bench-week-family" data-family="{family}">'
        + "\n".join(parts)
        + "</div>"
    )


def _weekly_edition(
    campaign: dict, edition: dict, older: list[dict], newest: bool
) -> str:
    day = edition["date"]
    assessment = edition.get("assessment")
    overview = ""
    if assessment is not None:
        overview = "<h4>AI quality assessment</h4>" + _prose(assessment["summary"])

    def previous_lineup(family: str) -> list[dict] | None:
        return next(
            (
                earlier["families"][family]["next"]
                for earlier in older
                if earlier["families"].get(family, {}).get("next")
            ),
            None,
        )

    families = "\n".join(
        _weekly_family(campaign, day, name, group, assessment, previous_lineup(name))
        for name, group in edition["families"].items()
        # Archived rounds list only the families they reran.
        if group["comparisons"] or (newest and group["next"])
    )
    dates = _time(day)
    if "through" in edition:
        dates += " – " + _time(edition["through"])
    return f'<div data-week="{_attr(day)}"><h3>{dates}</h3>\n{overview}{families}</div>'


def _weekly_section(campaign: dict) -> str:
    editions = weekly_rounds(campaign)
    if not editions:
        return ""
    body = _prose(
        "We rerun model and effort combinations in rounds, held when we choose and not on a fixed schedule. "
        "After each round, the next reruns for each cloud family are its three highest-scoring "
        "combinations, ranked by each configuration’s latest scored run; a round can also rerun others. "
        "We report Qwen here when a local configuration is rerun."
    ) + _weekly_edition(campaign, editions[0], editions[1:], True)
    if len(editions) > 1:
        body += (
            '<details class="bench-details"><summary>Earlier reruns</summary>'
            + "".join(
                _weekly_edition(campaign, edition, editions[index + 1 :], False)
                for index, edition in enumerate(editions[1:], 1)
            )
            + "</details>"
        )
    return _section("weekly", "Reruns", body)


def _bar_row(label: str, value: str, width: float, attributes: str, tip: str) -> str:
    return (
        f'<div class="bench-bar-row bench-mark"{attributes}{tip}>'
        f'<span class="bench-bar-label">{_text(label)}</span>'
        f'<span class="bench-bar-track"><span class="bench-bar" '
        f'style="width: {_percent(width)}"></span></span>'
        f'<span class="bench-bar-value">{_text(value)}</span></div>'
    )


def _nice_ceiling(value: float) -> int:
    """Round up to one significant digit: 739,179 -> 800,000."""
    if value <= 0:
        return 1
    magnitude = 10 ** (len(str(int(value))) - 1)
    return int(-(-value // magnitude) * magnitude)


def _compact(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:g}M"
    if value >= 1_000:
        return f"{value / 1_000:g}K"
    return str(value)


def _criteria_presets_block(campaign: dict) -> str:
    """Preset buttons above the criteria plot, and the rule they share."""
    buttons = "".join(
        # Disabled until website/script.js enables it, like the toggles.
        f'<button type="button" class="bench-preset" disabled '
        f'data-preset="{_attr(preset["id"])}" '
        f'data-preset-runs="{_attr(json.dumps(preset["runIds"]))}">'
        f"{_text(preset['label'])}</button>"
        for preset in criteria_presets(campaign)
    )
    return (
        '<div class="bench-presets" role="group" '
        'aria-label="Presets: show only a selection of runs">'
        f"{buttons}</div>\n"
        '<p class="bench-presets-note">Every preset except All runs shows at '
        f"most {_PRESET_RUN_COUNT} runs, chosen from the runs that passed at "
        f"least {preset_quality_bar(campaign)} of {len(campaign['checks'])} "
        "hidden checks (the lower median of the completed runs). Cheapest means "
        "fewest fresh tokens, because USD is not reported for every client."
        "</p>\n"
    )


def _criteria_chart(campaign: dict) -> str:
    ordered = order_completed_runs(campaign)
    if not ordered:
        return ""
    scoring = campaign["scoring"]
    acceptance_total, robustness_total = _kind_counts(campaign["checks"])
    review_max = scoring["weights"]["review"]
    limit = campaign["board"]["timeLimitSeconds"]
    token_max = _nice_ceiling(max(run["freshTokens"] for run in ordered))
    limit_minutes = f"{limit / 60:g}m"
    # Each column: key, label, top label, bottom label, y (0 top .. 100 bottom).
    columns = [
        (
            "acceptance",
            f"Acceptance /{acceptance_total}",
            str(acceptance_total),
            "0",
            lambda run: 100
            - hidden_check_totals(run, campaign["checks"])[0] / acceptance_total * 100,
        ),
        (
            "robustness",
            f"Robustness /{robustness_total}",
            str(robustness_total),
            "0",
            lambda run: 100
            - hidden_check_totals(run, campaign["checks"])[1] / robustness_total * 100,
        ),
        (
            "review",
            f"Review credit /{review_max}",
            str(review_max),
            "0",
            lambda run: 100
            - scoring["reviewCredits"][run["review"]] / review_max * 100,
        ),
        (
            "duration",
            "Active time (less is better)",
            "0m",
            limit_minutes,
            lambda run: run["activeSeconds"] / limit * 100,
        ),
        (
            "tokens",
            "Fresh tokens (fewer is better)",
            "0",
            _compact(token_max),
            lambda run: run["freshTokens"] / token_max * 100,
        ),
        (
            "composite",
            "Composite /100",
            "100",
            "0",
            lambda run: 100 - composite_score(run, campaign),
        ),
    ]
    step = 100 / (len(columns) - 1)
    tips = {
        run["id"]: _scored_run_tip(
            run, campaign, _with_attempt_label(run["client"], run, campaign)
        )
        for run in ordered
    }
    paths = []
    vertices = []
    for run in reversed(ordered):
        coordinates = [
            (index * step, max(0.0, min(100.0, y(run))))
            for index, (_k, _l, _t, _b, y) in enumerate(columns)
        ]
        d = "M " + " L ".join(f"{x:.2f} {y:.2f}" for x, y in coordinates)
        hook = f'data-run-id="{_attr(run["id"])}" data-family="{run["family"]}"'
        paths.append(
            f'<path class="bench-line bench-mark" {hook} d="{d}"'
            f'{tips[run["id"]]}></path>'
            # A wide transparent stroke on top makes the line easy to point
            # at or tap without thickening what the reader sees.
            f'<path class="bench-hit bench-mark" {hook} d="{d}"'
            f'{tips[run["id"]]}></path>'
        )
        vertices.extend(
            f'<span class="bench-vertex bench-mark" {hook} '
            f'style="left: {_percent(x)}; top: {_percent(y)}"></span>'
            for x, y in coordinates
        )
    axes = "".join(
        f'<line class="bench-axis-line" x1="{index * step:.2f}" y1="0" '
        f'x2="{index * step:.2f}" y2="100"></line>'
        for index in range(len(columns))
    )
    names = "".join(
        f'<span class="bench-axis-name" data-column="{key}" '
        f'style="left: {_percent(index * step)}">{_text(label)}</span>'
        for index, (key, label, _t, _b, _y) in enumerate(columns)
    )
    tops = "".join(
        f'<span class="bench-axis-end" style="left: {_percent(index * step)}">'
        f"{_text(top)}</span>"
        for index, (_k, _l, top, _b, _y) in enumerate(columns)
    )
    bottoms = "".join(
        f'<span class="bench-axis-end" style="left: {_percent(index * step)}">'
        f"{_text(bottom)}</span>"
        for index, (_k, _l, _t, bottom, _y) in enumerate(columns)
    )
    runs = "".join(
        f'<li><button type="button" class="bench-run-toggle" disabled '
        f'data-run-id="{_attr(run["id"])}" data-family="{run["family"]}" '
        f'data-toggle-attr="run-id" data-toggle-value="{_attr(run["id"])}"'
        f'{tips[run["id"]]}>'
        f'<span class="bench-swatch" data-family="{run["family"]}" aria-hidden="true">'
        f"</span><span>{_text(run['model'])} · {_EFFORT_LABELS[run['effort']]}</span>"
        f'<span class="bench-run-score">{composite_score(run, campaign):.2f}</span>'
        "</button></li>"
        for run in ordered
    )
    body = (
        _criteria_presets_block(campaign)
        + '<div class="bench-parallel-scroll" role="region" tabindex="0" '
        + 'aria-label="Criteria chart; scrolls sideways on narrow screens">'
        + '<div class="bench-parallel">'
        + f'<div class="bench-axis-names" aria-hidden="true">{names}</div>'
        + f'<div class="bench-axis-ends" aria-hidden="true">{tops}</div>'
        + '<div class="bench-parallel-plot">'
        + '<svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" '
        + 'aria-label="Each completed run as a line across the scoring criteria; '
        + "the runs and composite scores are listed below the chart, and every "
        + 'criterion value is in the full results tables.">'
        + axes
        + "".join(paths)
        + "</svg>"
        + f'<div class="bench-vertices" aria-hidden="true">{"".join(vertices)}</div>'
        + "</div>"
        + f'<div class="bench-axis-ends" aria-hidden="true">{bottoms}</div>'
        + "</div></div>\n"
        + _family_legend(_families_present(ordered))
        + '\n<p class="bench-runs-caption">Runs, by hidden checks passed, then '
        + "review outcome, then active time, with composite score. Point at a "
        + "line or a run for its values; click a line to keep it highlighted, "
        + "and click a run below to hide or show its line."
        + "</p>\n"
        + f'<ol class="bench-parallel-runs" aria-label="Runs: show or hide each line">{runs}</ol>'
    )
    figure = _figure(
        "criteria",
        "Every completed run across the scoring criteria",
        "Each line is one model and effort's current completed run. It crosses "
        "the five scoring criteria and ends at the composite score they add up "
        "to.",
        body,
    )
    leader = max(ordered, key=lambda run: composite_score(run, campaign))
    weights = scoring["weights"]
    notes = [
        "On every column, up is better: more hidden checks passed, more "
        "review credit, less active time, fewer fresh tokens, and a higher "
        "composite. Lines that stay high all the way across did well on "
        "everything; a line that dips shows where a run gave up points.",
        "Highest composite: "
        f"{_text(leader['model'])}, {_EFFORT_LABELS[leader['effort']]} "
        f"({composite_score(leader, campaign):.2f}). The composite weights "
        f"acceptance {weights['acceptance']}%, robustness "
        f"{weights['robustness']}%, review {weights['review']}%, time "
        f"{weights['duration']}%, and tokens {weights['tokens']}%; the weights "
        "are an operator choice, and the full results explain each one.",
    ]
    return figure + "\n" + _notes_block("criteria", notes)


def _hidden_checks_chart(campaign: dict) -> str:
    ordered = order_completed_runs(campaign)
    total = len(campaign["checks"])
    baseline = _baseline_total(campaign)
    acceptance_total, robustness_total = _kind_counts(campaign["checks"])
    rows = []
    for run in ordered:
        acceptance, robustness = hidden_check_totals(run, campaign["checks"])
        rows.append(
            _bar_row(
                _run_name(run),
                f"{_total(run, campaign)}/{total}",
                _total(run, campaign) / total * 100,
                f' data-run-id="{_attr(run["id"])}" data-family="{run["family"]}"',
                _tip(
                    _run_name(run),
                    _with_attempt_label(run["client"], run, campaign),
                    (f"{_total(run, campaign)}/{total}", "hidden checks"),
                    [
                        ("Acceptance", f"{acceptance}/{acceptance_total}"),
                        ("Robustness", f"{robustness}/{robustness_total}"),
                        ("Missed checks", _missed(run, campaign["checks"])),
                        ("Review", _REVIEW_LABELS[run["review"]]),
                        ("Active time", _duration(run["activeSeconds"])),
                    ],
                ),
            )
        )
    figure = _figure(
        "hidden-checks",
        "Hidden checks passed",
        f"Each bar is one model and effort's current completed run, out of "
        f"{total} hidden checks the agent never saw.",
        f'<div class="bench-bars bench-bars-baseline" '
        f'style="--baseline: {_percent(baseline / total * 100)}">\n'
        + "\n".join(rows)
        + "\n</div>\n"
        + _family_legend(
            _families_present(ordered),
            '<span class="bench-legend-static"><span class="bench-swatch '
            'bench-swatch-baseline" aria-hidden="true"></span>'
            f"Untouched baseline ({baseline}/{total})</span>",
        ),
    )
    notes: list[str] = []
    if ordered:
        best = max(_total(run, campaign) for run in ordered)
        at_best = sum(_total(run, campaign) == best for run in ordered)
        if _latest_repeats(campaign):
            attempts_note = "Each bar shows the latest run for that configuration. Repeat counts include its earlier attempts."
        elif any(_attempt_label(run, campaign) for run in ordered):
            attempts_note = (
                "A bar whose tooltip says best of N attempts is the "
                "highest-composite of that configuration's repeated attempts; "
                "every other bar is a single run showing the current result for that model and effort."
            )
        else:
            attempts_note = "Each bar is a single run showing the current result for that model and effort."
        notes.append(
            f"{at_best} of {len(ordered)} completed runs passed {best}/{total}. "
            "Bars are ordered by hidden checks passed, then review outcome, then "
            f"active time. {attempts_note}"
        )
        counts, completed = _check_pass_counts(campaign)
        missed = sorted(
            (item for item in counts if item[1] < completed),
            key=lambda item: item[1],
        )[:2]
        if missed:
            phrases = [
                f"{_text(check['id'])} (passed by {passed} of {completed})"
                for check, passed in missed
            ]
            notes.append(
                "Missed most often: "
                + " and ".join(phrases)
                + ". The checks chart below shows every check."
            )
    return figure + "\n" + _notes_block("hidden-checks", notes)


def _time_chart(campaign: dict) -> str:
    ordered = order_completed_runs(campaign)
    total = len(campaign["checks"])
    baseline = _baseline_total(campaign)
    limit = campaign["board"]["timeLimitSeconds"]
    x_max = max([limit, *(run["activeSeconds"] for run in ordered)])
    span = max(total - baseline, 1)
    dots = []
    for run in ordered:
        left = run["activeSeconds"] / x_max * 100
        bottom = (_total(run, campaign) - baseline) / span * 100
        tip = _tip(
            _run_name(run),
            _with_attempt_label(run["client"], run, campaign),
            (f"{_total(run, campaign)}/{total}", "hidden checks"),
            [
                ("Active time", _duration(run["activeSeconds"])),
                ("Review", _REVIEW_LABELS[run["review"]]),
                ("Composite", f"{composite_score(run, campaign):.2f}"),
            ],
        )
        dots.append(
            f'<span class="bench-dot bench-mark" data-run-id="{_attr(run["id"])}" '
            f'data-family="{run["family"]}" '
            f'style="left: {_percent(left)}; bottom: {_percent(bottom)}"{tip}></span>'
        )
    minutes = int(x_max // 60)
    step = 15 if minutes >= 30 else 5
    x_ticks = "".join(
        f'<span class="bench-tick-x" style="left: {_percent(m * 60 / x_max * 100)}">'
        f"{m}m</span>"
        for m in range(0, minutes + 1, step)
    )
    y_values = sorted({baseline, total, *range(baseline, total + 1, 3)})
    y_ticks = "".join(
        f'<span class="bench-tick-y" style="bottom: {_percent((v - baseline) / span * 100)}">'
        f"{v}</span>"
        for v in y_values
    )
    figure = _figure(
        "time",
        "Hidden checks against active time",
        f"Each dot is a current completed run. Higher passed more hidden checks; "
        f"further left finished sooner. The vertical axis starts at the untouched "
        f"baseline ({baseline}/{total}).",
        '<div class="bench-scatter-frame">'
        + f'<div class="bench-axis-y" aria-hidden="true">{y_ticks}</div>'
        + '<div class="bench-scatter" role="img" aria-label="Hidden checks passed '
        + "against active minutes for each completed run; values are in the "
        + 'full results tables.">'
        + "".join(dots)
        + "</div>"
        + f'<div class="bench-axis-x" aria-hidden="true">{x_ticks}</div>'
        + '<p class="bench-axis-title">Active minutes</p>'
        + "</div>\n"
        + _family_legend(_families_present(ordered)),
    )
    notes: list[str] = []
    if ordered:
        best = max(_total(run, campaign) for run in ordered)
        fastest = min(
            (run for run in ordered if _total(run, campaign) == best),
            key=lambda run: run["activeSeconds"],
        )
        notes.append(
            "Fastest run at the top score: "
            f"{_text(fastest['model'])}, {_EFFORT_LABELS[fastest['effort']]}, "
            f"{_duration(fastest['activeSeconds'])}."
        )
        notes.append(
            "Active time is the lead agent's session time, including its "
            f"subagent reviews; each session had a {limit / 60:g}-minute limit."
        )
    return figure + "\n" + _notes_block("time", notes)


def _checks_chart(campaign: dict) -> str:
    counts, completed = _check_pass_counts(campaign)
    rows = [
        _bar_row(
            f"{check['id']} · {check['description']}",
            f"{passed}/{completed}",
            (passed / completed * 100) if completed else 0.0,
            f' data-check-id="{_attr(check["id"])}" data-kind="{check["kind"]}"'
            f' data-baseline="{check["baseline"]}"',
            _tip(
                check["id"],
                check["description"],
                (f"{passed}/{completed}", "completed runs passed it"),
                [
                    ("Kind", _KIND_LABELS[check["kind"]]),
                    ("Pass rate", _whole_percent(passed, completed)),
                    (
                        "Untouched baseline",
                        "Passes" if check["baseline"] == "pass" else "Fails",
                    ),
                ],
            ),
        )
        for check, passed in counts
    ]
    legend = _legend(
        [
            _legend_toggle("baseline", "fail", "Fails on the untouched baseline"),
            _legend_toggle(
                "baseline",
                "pass",
                "Already passed by the untouched baseline",
                " bench-swatch-muted",
            ),
        ]
    )
    figure = _figure(
        "checks",
        "Which hidden checks agents pass",
        f"Share of the {completed} current completed runs that passed each check.",
        '<div class="bench-bars bench-bars-checks">\n'
        + "\n".join(rows)
        + "\n</div>\n"
        + legend,
    )
    acceptance = [c["id"] for c in campaign["checks"] if c["kind"] == "acceptance"]
    robustness = [c["id"] for c in campaign["checks"] if c["kind"] == "robustness"]
    notes = [
        f"Acceptance checks ({_text(acceptance[0])}–{_text(acceptance[-1])}) test "
        "what the task prompt asks for. Robustness checks "
        f"({_text(robustness[0])}–{_text(robustness[-1])}) "
        "probe the same rules with tickets the prompt never described: security "
        "risks in unfamiliar wording, such as a leaked API key or a public "
        "records disclosure, that must escalate, and routine tickets that must "
        "not. They show whether an agent generalized instead of matching "
        "keywords.",
        "Muted bars are checks the untouched repository already passes; a full "
        "bar there means the agent did not break existing behavior.",
    ]
    return figure + "\n" + _notes_block("checks", notes)


def _published_chart(campaign: dict) -> str:
    published = campaign["publishedComparison"]
    if not published:
        return ""
    runs = {run["id"]: run for run in campaign["runs"]}
    total = len(campaign["checks"])
    rows = []
    for row in published:
        before = row["acceptance"] + row["robustness"]
        after = _total(runs[row["rerunId"]], campaign)
        low, high = sorted((before / total * 100, after / total * 100))
        same = " bench-dumbbell-same" if before == after else ""
        unchanged = " (unchanged)" if before == after else ""
        rerun = runs[row["rerunId"]]
        tip = _tip(
            f"{row['model']} · {_EFFORT_LABELS[row['effort']]}",
            rerun["client"],
            (f"{before} → {after}", f"hidden checks{unchanged}"),
            [
                ("Published, no subagent review", f"{before}/{total}"),
                ("Reviewed rerun", f"{after}/{total}"),
                ("Change", _signed(after - before)),
            ],
        )
        rows.append(
            f'<div class="bench-dumbbell-row{same}" '
            f'data-rerun-id="{_attr(row["rerunId"])}"{tip}>'
            f'<span class="bench-bar-label">{_text(row["model"])} · '
            f'{_EFFORT_LABELS[row["effort"]]}</span>'
            f'<span class="bench-dumbbell-track">'
            f'<span class="bench-dumbbell-line" style="left: {_percent(low)}; '
            f'width: {_percent(high - low)}"></span>'
            '<span class="bench-dumbbell-from bench-mark" data-series="published" '
            f'style="left: {_percent(before / total * 100)}"></span>'
            '<span class="bench-dumbbell-to bench-mark" data-series="rerun" '
            f'style="left: {_percent(after / total * 100)}"></span>'
            "</span>"
            f'<span class="bench-bar-value">{before} → {after}</span></div>'
        )
    legend = _legend(
        [
            _legend_toggle(
                "series",
                "published",
                "Published, no subagent review",
                " bench-swatch-from",
            ),
            _legend_toggle("series", "rerun", "Reviewed rerun", " bench-swatch-to"),
        ]
    )
    figure = _figure(
        "published",
        "Published runs against reviewed reruns",
        f"Hidden checks passed out of {total}, for the published Codex "
        "configurations that have a reviewed rerun on this board.",
        '<div class="bench-bars">\n' + "\n".join(rows) + "\n</div>\n" + legend,
    )
    changes = [
        _total(runs[row["rerunId"]], campaign) - (row["acceptance"] + row["robustness"])
        for row in published
    ]
    notes = [
        f"{sum(c > 0 for c in changes)} gained, {sum(c == 0 for c in changes)} "
        f"matched, and {sum(c < 0 for c in changes)} lost hidden checks in the "
        "reviewed rerun.",
        "The published runs used operator approval with subagent review disabled; "
        "the reruns used the preapproved protocol with subagent review. The "
        "protocols differ in more than review, and each side ran once, so the "
        "change is not an effect of review alone.",
    ]
    return figure + "\n" + _notes_block("published", notes)


def _ranking_section(campaign: dict) -> str:
    ranked = top_composite_runs(campaign, len(campaign["runs"]))
    if not ranked:
        return ""
    total = len(campaign["checks"])
    rows = [
        _row(
            [
                str(rank),
                _with_attempt_label(_run_name(run), run, campaign),
                f"{_total(run, campaign)}/{total}",
                f"{composite_score(run, campaign):.2f}",
            ],
            row_header=1,
        )
        for rank, run in enumerate(ranked, 1)
    ]
    title = "Composite score ranking"
    table = _region(
        "ranking",
        title,
        title,
        ["Rank", "Model and effort", "Checks passed", "Composite /100"],
        rows,
        hide_caption=True,
    )
    return (
        '<section class="bench-ranking" aria-labelledby="benchmarks-ranking-title">'
        f'<header><h3 class="bench-chart-title" id="benchmarks-ranking-title">{title}</h3>'
        '<a class="text-link" href="#benchmarks-completed-title">View full table</a></header>'
        f"{table}</section>"
    )


def _charts_section(campaign: dict) -> str:
    parts = [
        _criteria_chart(campaign),
        _ranking_section(campaign),
        _hidden_checks_chart(campaign),
        _time_chart(campaign),
        _checks_chart(campaign),
        _published_chart(campaign),
    ]
    return (
        '<section class="section benchmarks-section benchmarks-charts" '
        'data-section="charts" aria-label="Benchmark charts">\n'
        '<div class="container">\n'
        + "\n".join(part for part in parts if part)
        + "\n</div>\n</section>"
    )


def _scoring_section(campaign: dict) -> str:
    scoring = campaign["scoring"]
    limit = campaign["board"]["timeLimitSeconds"]
    weights = [
        f"<strong>{_text(_WEIGHT_LABELS[key])} {scoring['weights'][key]}%</strong>: "
        f"{_text(_WEIGHT_MEANINGS[key])}"
        for key in _WEIGHT_LABELS
    ]
    credits = [
        _row([_REVIEW_LABELS[key], str(credit)])
        for key, credit in scoring["reviewCredits"].items()
    ]
    semantics = campaign["semantics"]
    body = "\n".join(
        [
            _prose(
                "Tables lead with the hidden checks each run passed. The composite "
                "score is shown last, with the weights below. The weights are an "
                f"operator choice. The time limit was {limit / 60:g} minutes per "
                f"session and the token reference is {scoring['tokenReference']:,} "
                "fresh lead-agent tokens.",
                items=weights,
            ),
            _region(
                "review-credits",
                "Review credit by outcome",
                "Subagent review credit by review outcome",
                ["Review outcome", f"Credit /{scoring['weights']['review']:g}"],
                credits,
            ),
            _prose(
                f"Fresh tokens: {semantics['freshTokens']}",
                f"Quota: {semantics['quota']}",
                f"USD: {semantics['usd']}",
            ),
        ]
    )
    return _sub_section("scoring", "How runs are scored", body)


def _completed_row(run: dict, campaign: dict, last_tested: str | None) -> str:
    acceptance, robustness = hidden_check_totals(run, campaign["checks"])
    composite = composite_score(run, campaign)
    numbers = {
        "Effort": list(_EFFORT_LABELS).index(run["effort"]),
        "Acceptance": acceptance,
        "Robustness": robustness,
        "Hidden total": acceptance + robustness,
        "Missed checks": len(campaign["checks"]) - acceptance - robustness,
        "Active time": run["activeSeconds"],
        "Fresh tokens": run["freshTokens"],
        "5-hour quota": run["quota"]["fiveHourPp"],
        "Weekly quota": run["quota"]["weeklyPp"],
        "USD": run["usd"]["amount"],
        "Composite /100": composite,
    }
    return _row(
        [
            run["model"],
            run["client"],
            _with_attempt_label(_EFFORT_LABELS[run["effort"]], run, campaign),
            *_run_cells(run, campaign),
            *([last_tested] if last_tested else []),
            f"{composite:.2f}",
        ],
        run["id"],
        data={
            "family": run["family"],
            "effort": run["effort"],
            "numbers": json.dumps(numbers, separators=(",", ":")),
        },
    )


def _completed_controls(runs: list[dict]) -> str:
    def select(label: str, field: str, labels: dict[str, str]) -> str:
        present = {run[field] for run in runs}
        options = "".join(
            f'<option value="{_attr(value)}">{_text(text)}</option>'
            for value, text in labels.items()
            if value in present
        )
        return (
            f'<div><label for="completed-{field}">{label}</label>'
            f'<select id="completed-{field}" name="{field}">'
            f'<option value="">All</option>{options}</select></div>'
        )

    return (
        '<form class="bench-table-controls" hidden>'
        '<label>Search completed runs<input name="search" type="search" autocomplete="off"></label>'
        + select("Family", "family", _FAMILY_SHORT)
        + select("Effort", "effort", _EFFORT_LABELS)
        + '<button type="reset">Reset</button>'
        + '<p role="status" aria-live="polite"></p></form>'
    )


def _completed_section(campaign: dict) -> str:
    ordered = order_completed_runs(campaign)
    last_tested = {}
    if campaign.get("weeklyRounds"):
        for run in campaign["runs"]:
            key = _configuration(run)
            last_tested[key] = max(last_tested.get(key, ""), _date(run["recordedAt"]))
    rows = [
        _completed_row(run, campaign, last_tested.get(_configuration(run)))
        for run in ordered
    ]
    table = _region(
        "completed",
        "Completed runs",
        f"{len(ordered)} current completed runs, initially ordered by hidden checks passed, "
        "then review outcome, then active time",
        [
            "Model",
            "Client",
            "Effort",
            *_RUN_HEADER,
            *(["Last tested"] if last_tested else []),
            "Composite /100",
        ],
        rows,
    )
    notes = _notes(ordered)
    body = table + ("\n" + _prose(items=notes) if notes else "")
    return _sub_section(
        "completed", "Completed runs", _completed_controls(ordered) + body
    )


def _family_sections(campaign: dict) -> str:
    tables = []
    checks = campaign["checks"]
    total = len(checks)
    current = current_runs(campaign)
    for family, label in _FAMILY_LABELS.items():
        runs = [run for run in current if run["family"] == family]
        if not runs:
            continue
        models = list(dict.fromkeys(run["model"] for run in runs))
        efforts = [e for e in _EFFORT_LABELS if any(run["effort"] == e for run in runs)]
        cells = {(run["model"], run["effort"]): run for run in runs}
        rows = []
        for effort in efforts:
            row = [_EFFORT_LABELS[effort]]
            for model in models:
                run = cells.get((model, effort))
                if run is None:
                    row.append("Not run")
                    continue
                row.append(
                    _with_attempt_label(
                        f"{_total(run, campaign)}/{total} · "
                        f"{_duration(run['activeSeconds'])} · {_outcome(run)}",
                        run,
                        campaign,
                    )
                )
            rows.append(_row(row))
        tables.append(
            _region(
                f"family-{family}",
                f"{label} by model and effort",
                f"{label}: hidden checks passed, active time, and outcome of each "
                "configuration's current run",
                ["Effort", *models],
                rows,
            )
        )
    return _sub_section("families", "By model family", "\n".join(tables))


def _checks_section(campaign: dict) -> str:
    counts, completed = _check_pass_counts(campaign)
    rows = [
        _row(
            [
                check["id"],
                _KIND_LABELS[check["kind"]],
                check["description"],
                check["baseline"].capitalize(),
                f"{passed}/{completed}",
            ]
        )
        for check, passed in counts
    ]
    table = _region(
        "checks",
        "Hidden checks",
        "Each hidden check, its result on the untouched baseline, and how many "
        "current completed runs passed it",
        ["Check", "Kind", "Description", "Baseline", "Completed runs passing"],
        rows,
    )
    return _sub_section("checks", "The hidden checks", table)


def _incomplete_section(campaign: dict) -> str:
    runs = [run for run in current_runs(campaign) if run["status"] != "completed"]
    checks = campaign["checks"]
    rows = [
        _row(
            [
                run["model"],
                run["client"],
                _EFFORT_LABELS[run["effort"]],
                _STATUS_LABELS[run["status"]],
            ]
            + _run_cells(run, campaign),
            run_id=run["id"],
        )
        for run in runs
    ]
    table = _region(
        "incomplete",
        "Runs that did not finish",
        f"{len(runs)} current runs that did not finish, unranked",
        ["Model", "Client", "Effort", "How it ended", *_RUN_HEADER],
        rows,
    )
    note = (
        f'<p data-note="baseline">A session that changed nothing scores the '
        f"untouched baseline: {_baseline_total(campaign)}/{len(checks)} hidden "
        "checks. These runs were graded on the workspace they left behind and "
        "have no composite score.</p>"
    )
    notes = "".join(f"<li>{item}</li>" for item in _notes(runs))
    body = (
        table
        + '\n<div class="benchmarks-prose">\n'
        + note
        + (f"\n<ul>{notes}</ul>" if notes else "")
        + "\n</div>"
    )
    return _sub_section("incomplete", "Runs that did not finish", body)


def _earlier_section(campaign: dict) -> str:
    previous_ids = {}
    replaced_on = {}
    for run in sorted(campaign["runs"], key=lambda r: (r["recordedAt"], r["current"])):
        key = _configuration(run)
        if key in previous_ids:
            replaced_on[previous_ids[key]] = _date(run["recordedAt"])
        previous_ids[key] = run["id"]
    runs = [
        run
        for run in campaign["runs"]
        if not run["current"] and run["attempt"] != _REPEAT
    ]
    total = len(campaign["checks"])
    rows = [
        _row(
            [
                run["model"],
                run["client"],
                _EFFORT_LABELS[run["effort"]],
                _date(run["recordedAt"]),
                _STATUS_LABELS[run["status"]],
                f"{_total(run, campaign)}/{total}",
                _REVIEW_LABELS[run["review"]],
                _duration(run["activeSeconds"]),
                replaced_on[run["id"]],
            ],
            run_id=run["id"],
        )
        for run in runs
    ]
    table = _region(
        "earlier",
        "Earlier runs",
        f"{len(runs)} earlier runs replaced on the board by a retry or rerun",
        [
            "Model",
            "Client",
            "Effort",
            "Recorded",
            "How it ended",
            "Hidden total",
            "Review",
            "Active time",
            "Replaced by run of",
        ],
        rows,
    )
    notes = _notes(runs)
    body = table + ("\n" + _prose(items=notes) if notes else "")
    return _sub_section("earlier", "Earlier runs", body)


def _published_section(campaign: dict) -> str:
    runs = {run["id"]: run for run in campaign["runs"]}
    total = len(campaign["checks"])
    rows = []
    for published in campaign["publishedComparison"]:
        published_total = published["acceptance"] + published["robustness"]
        rerun_total = _total(runs[published["rerunId"]], campaign)
        rows.append(
            _row(
                [
                    published["model"],
                    _EFFORT_LABELS[published["effort"]],
                    f"{published_total}/{total}",
                    f"{rerun_total}/{total}",
                    _signed(rerun_total - published_total),
                    published["result"],
                ]
            )
        )
    table = _region(
        "published-comparison",
        "Published runs without subagent review",
        "Published runs with operator approval and no subagent review, beside the "
        "reviewed reruns",
        [
            "Model",
            "Effort",
            "Published, no subagent review",
            "Reviewed rerun",
            "Change",
            "Published result",
        ],
        rows,
    )
    return _sub_section("published", "Published runs without subagent review", table)


def _results_section(campaign: dict) -> str:
    parts = [
        _scoring_section(campaign),
        _completed_section(campaign),
        _family_sections(campaign),
        _checks_section(campaign),
        _incomplete_section(campaign),
        _earlier_section(campaign),
        _published_section(campaign),
    ]
    return (
        '<div class="section benchmarks-section benchmarks-results" '
        'data-results="full">\n<div class="container">\n'
        '<details class="bench-details">\n'
        "<summary>Full results: every run, check, and score</summary>\n"
        + "\n".join(parts)
        + "\n</details>\n</div>\n</div>"
    )


def _lists_section(campaign: dict) -> str:
    not_run = _prose(
        "Configurations not on the board yet:",
        items=[
            f"{_text(entry['model'])}: "
            + ", ".join(_EFFORT_LABELS[effort] for effort in entry["efforts"])
            + f". {_text(entry['reason'])}"
            for entry in campaign["notRun"]
        ],
        hook="not-run",
    )
    limits = _prose(
        "Read these results with these limits:",
        items=[_text(item) for item in campaign["limits"]],
        hook="limits",
    )
    return _section("limits", "Coverage and limits", not_run + "\n" + limits)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _score_or_none(value: float | None) -> str:
    return "none completed" if value is None else f"{value:.2f}"


def _count_text(value: float) -> str:
    return f"{value:g}"


def _runtime_block(runtime: dict) -> str:
    rows = [
        _row(
            [
                parameter["name"],
                parameter["group"],
                parameter["value"],
                _RUNTIME_SOURCES[parameter["source"]],
            ]
        )
        for parameter in runtime["parameters"]
    ]
    table = _region(
        f"local-runtime-{_slug(runtime['model'])}",
        f"{runtime['model']} runtime settings",
        f"{runtime['model']}: model server and client settings and where each "
        "one is recorded",
        ["Setting", "Group", "Value", "Recorded in"],
        rows,
    )
    notes = _prose(
        runtime["summary"],
        _RUNTIME_EVIDENCE_NOTE,
    )
    return (
        f'<h3 id="benchmarks-local-runtime-{_attr(_slug(runtime["model"]))}-title">'
        f'{_text(runtime["model"])}: runtime settings</h3>\n{notes}\n{table}'
    )


def _repeat_studies(campaign: dict) -> list[list[dict]]:
    """Each repeat study as its attempts oldest first, in family, model, and
    effort order."""
    studies: dict[tuple[str, str, str], list[dict]] = {}
    for run in campaign["runs"]:
        if run["attempt"] == _REPEAT and _configuration(run) not in studies:
            studies[_configuration(run)] = repeat_attempts(campaign, run)
    families = list(_FAMILY_LABELS)
    efforts = list(_EFFORT_LABELS)
    return [
        studies[key]
        for key in sorted(
            studies,
            key=lambda k: (families.index(k[0]), k[1], efforts.index(k[2])),
        )
    ]


def _attempts_summary_block(campaign: dict, studies: list[list[dict]]) -> str:
    total = len(campaign["checks"])
    rows = []
    for attempts in studies:
        first = attempts[0]
        summary = attempt_summary(campaign, first)
        composite = summary["composite"]
        passed = summary["checks_passed"]
        rows.append(
            _row(
                [
                    first["model"],
                    _EFFORT_LABELS[first["effort"]],
                    str(summary["count"]),
                    str(summary["completed"]),
                    _score_or_none(composite and composite["max"]),
                    _score_or_none(composite and composite["median"]),
                    (
                        f"{composite['min']:.2f} to {composite['max']:.2f}"
                        if composite
                        else "none completed"
                    ),
                    (
                        f"{_count_text(passed['median'])}/{total}"
                        if passed
                        else "none completed"
                    ),
                    (
                        f"{passed['min']} to {passed['max']} of {total}"
                        if passed
                        else "none completed"
                    ),
                ]
            )
        )
    return _region(
        "repeat-attempts-summary",
        "Repeated attempts by configuration",
        "Configurations with repeat attempts: number of attempts and the "
        "spread of their results. "
        + (
            "The board shows the latest attempt."
            if _latest_repeats(campaign)
            else "The board shows the best composite."
        ),
        [
            "Model",
            "Effort",
            "Attempts",
            "Completed",
            "Best composite",
            "Median composite",
            "Composite range",
            "Median hidden total",
            "Hidden total range",
        ],
        rows,
    )


def _attempts_block(campaign: dict, studies: list[list[dict]]) -> str:
    checks = campaign["checks"]
    acceptance_total, robustness_total = _kind_counts(checks)
    rows = []
    for attempts in studies:
        for run in attempts:
            acceptance, robustness = hidden_check_totals(run, checks)
            completed = run["status"] == "completed"
            rows.append(
                _row(
                    [
                        run["model"],
                        _EFFORT_LABELS[run["effort"]],
                        _date(run["recordedAt"]),
                        "Yes" if run["current"] else "No",
                        f"{acceptance}/{acceptance_total}",
                        f"{robustness}/{robustness_total}",
                        f"{acceptance + robustness}/{len(checks)}",
                        _missed(run, checks),
                        _outcome(run),
                        _duration(run["activeSeconds"]),
                        _tokens(run),
                        (
                            f"{composite_score(run, campaign):.2f}"
                            if completed
                            else "not scored"
                        ),
                    ],
                    run_id=run["id"],
                )
            )
    return _region(
        "repeat-attempts",
        "Every repeated attempt",
        f"{len(rows)} repeat attempts, oldest first within each configuration",
        [
            "Model",
            "Effort",
            "Recorded",
            "On the board",
            "Acceptance",
            "Robustness",
            "Hidden total",
            "Missed checks",
            "Outcome",
            "Active time",
            "Fresh tokens",
            "Composite /100",
        ],
        rows,
    )


def _local_section(campaign: dict) -> str:
    """Local runtime settings and repeated attempts; empty without either."""
    runtimes = campaign.get("localRuntimes", [])
    studies = _repeat_studies(campaign)
    if not runtimes and not studies:
        return ""
    parts = [_runtime_block(runtime) for runtime in runtimes]
    if studies:
        parts.append(
            '<h3 id="benchmarks-repeat-attempts-title">Repeated attempts</h3>\n'
            + _prose(
                "Some configurations have repeat attempts on the same task, "
                "each in a fresh workspace. "
                + (
                    "The board shows the latest attempt for each configuration. "
                    if _latest_repeats(campaign)
                    else "The board row for such a configuration is its highest-composite completed attempt, and its label states how many attempts it was chosen from. "
                )
                + "The tables below show every attempt in the local repeat study and "
                "the median and range."
            )
            + "\n"
            + _attempts_summary_block(campaign, studies)
            + "\n"
            + _attempts_block(campaign, studies)
        )
    if runtimes and studies:
        title = "Local model settings and repeated attempts"
    elif runtimes:
        title = "Local model settings"
    else:
        title = "Repeated attempts"
    return _section("local-models", title, "\n".join(parts))


def render_benchmarks_html(campaign: dict) -> str:
    """Return the generated block for the benchmarks page."""
    return "\n".join(
        part
        for part in [
            _summary_section(campaign),
            _top_runs_section(campaign),
            _weekly_section(campaign),
            _charts_section(campaign),
            _results_section(campaign),
            _local_section(campaign),
            _lists_section(campaign),
        ]
        if part
    )


def update_benchmarks_page(website_dir: Path) -> dict:
    """Validate the snapshot, then rewrite the page's generated block and
    the agent surfaces (llms.txt, benchmarks.md, agents/*.json)."""
    # Imported here: render_agent_surfaces imports this module's scoring.
    from scripts.render_agent_surfaces import _agent_contents, _write_contents

    snapshot = website_dir / "data" / _SNAPSHOT_NAME
    page_path = website_dir / _PAGE_PATH
    campaign = json.loads(snapshot.read_text(encoding="utf-8"))
    validate_benchmark_campaign(campaign)
    page = _render_page(page_path.read_text(encoding="utf-8"), campaign)
    _document, agent_contents = _agent_contents(campaign)
    # Everything above ran in memory, so an invalid snapshot writes nothing.

    temporary = page_path.with_name(f".{page_path.name}.tmp")
    try:
        temporary.write_text(page, encoding="utf-8")
        os.replace(temporary, page_path)
    finally:
        temporary.unlink(missing_ok=True)
    # The page is written first: if it fails, the agent files still match
    # the previous page instead of describing a run the page lacks.
    _write_contents(website_dir, agent_contents)
    return campaign


def _render_page(page: str, campaign: dict) -> str:
    if page.count(_START_MARKER) != 1 or page.count(_END_MARKER) != 1:
        raise ValueError(
            "The page must contain exactly one generated-block marker pair"
        )
    before, rest = page.split(_START_MARKER, 1)
    if _END_MARKER not in rest:
        raise ValueError("The generated-block end marker precedes its start marker")
    _old, after = rest.split(_END_MARKER, 1)
    return (
        f"{before}{_START_MARKER}\n{render_benchmarks_html(campaign)}\n"
        f"{_END_MARKER}{after}"
    )


def _main() -> int:
    website = Path(__file__).resolve().parents[1] / "website"
    campaign = update_benchmarks_page(website)
    current = current_runs(campaign)
    completed = sum(run["status"] == "completed" for run in current)
    print(
        f"Rendered {len(campaign['runs'])} runs ({len(current)} current, "
        f"{completed} completed) into {website / _PAGE_PATH}"
    )
    from scripts.render_agent_surfaces import _GENERATED_PATHS

    for relative in _GENERATED_PATHS:
        print(f"Wrote {website / relative}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
