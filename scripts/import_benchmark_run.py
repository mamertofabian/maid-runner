#!/usr/bin/env python3
"""Add one maid-bench recording to the maidrunner.dev benchmarks board.

Reads <recording-dir>/summary.json as written by `maid-bench record-maid`,
turns it into a run record, makes it the current run for its model and
effort (an earlier run of the same model and effort stays listed as an
earlier run), updates the board date, and re-renders the benchmarks page.
Nothing is written unless the new snapshot validates and the page renders.

The importer never guesses an outcome: only a review status of `ready` or
`fixed-after-final-review` maps to a completed run automatically. Anything
else needs --status and --review. Quota readings are not in summary.json,
so pass them from the operator's quota log when you have them.

Usage:
    uv run python scripts/import_benchmark_run.py RECORDING_DIR \\
        --model-name "Claude Opus 6" [--status S] [--review R] \\
        [--five-hour-pp N] [--weekly-pp N] [--note TEXT ...]
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.render_benchmarks_page import (  # noqa: E402
    _configuration,
    _representative_attempt,
    current_runs,
    update_benchmarks_page,
    validate_benchmark_campaign,
)

_SNAPSHOT_NAME = "benchmarks-support-triage.json"
_CLIENTS = {
    "claude": ("claude", "Claude Code"),
    "codex": ("gpt", "Codex CLI"),
    "antigravity": ("gemini", "Antigravity CLI"),
    "opencode": ("qwen", "OpenCode"),
}
_LOCAL_RECORD_NAME = "run.json"
_AUTOMATIC_REVIEWS = {"ready", "fixed-after-final-review"}
_STATUSES = {"completed", "quota-exhausted", "timed-out", "needs-discussion"}
_REVIEWS = {
    "ready",
    "ready-invalid-journal",
    "fixed-after-final-review",
    "changes-requested",
    "implementation-review-interrupted",
    "plan-review-only",
    "none",
}
_RUN_ID_RE = re.compile(r"([^/]+__(\d{8})T(\d{6})Z)/run\.json$")


def _count(usage: object, key: str) -> int:
    """A token count from a usage receipt; never a silent zero."""
    if not isinstance(usage, dict) or key not in usage:
        raise ValueError(f"The usage receipt has no {key!r}; pass --fresh-tokens")
    value = usage[key]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(
            f"The usage receipt's {key!r} is {value!r}, not a token count; "
            "pass --fresh-tokens"
        )
    return value


def _claude_tokens(usage: dict) -> int:
    return (
        _count(usage, "input_tokens")
        + _count(usage, "cache_creation_input_tokens")
        + _count(usage, "output_tokens")
    )


def _fresh_tokens(client: str, usage: dict) -> int:
    """Lead-agent fresh tokens, counted the way the published workbook does."""
    try:
        return _receipt_tokens(client, usage)
    except (KeyError, TypeError) as error:
        raise ValueError(
            f"The usage receipt is incomplete ({error!r}); pass --fresh-tokens"
        ) from error


def _receipt_tokens(client: str, usage: dict) -> int:
    if client == "codex":
        cached = _count(usage, "cached_input_tokens")
        uncached = _count(usage, "input_tokens") - cached
        if uncached < 0:
            raise ValueError(
                "The usage receipt reports more cached than total input tokens; "
                "pass --fresh-tokens"
            )
        return uncached + _count(usage, "output_tokens")
    return _count(usage, "input_tokens") + _count(usage, "output_tokens")


def run_from_summary(
    summary: dict,
    model_name: str,
    status: str | None = None,
    review: str | None = None,
    five_hour_pp: float | None = None,
    weekly_pp: float | None = None,
    notes: list[str] | None = None,
    usage_events: list[dict] | None = None,
    fresh_tokens: int | None = None,
    fresh_tokens_lower_bound: bool = False,
) -> dict:
    """Turn a maid-bench summary.json into a benchmarks run record.

    Claude Code reports usage per interaction and summary.json keeps only the
    last interaction, so Claude runs need usage_events: the usage of every
    result event in the run's agent/events.jsonl. fresh_tokens overrides the
    count when no usage receipt exists, for example after a timeout.
    """
    if not model_name or not model_name.strip():
        raise ValueError("A display --model-name is required")
    client = summary.get("client")
    if client not in _CLIENTS:
        raise ValueError(f"Unknown maid-bench client {client!r}")
    if status is not None and status not in _STATUSES:
        raise ValueError(f"Unknown status {status!r}")
    if review is not None and review not in _REVIEWS:
        raise ValueError(f"Unknown review {review!r}")

    native_review = summary.get("review_status")
    native_run = summary.get("run_status")
    if (
        status is None
        and review is None
        and native_run == "complete"
        and native_review in _AUTOMATIC_REVIEWS
    ):
        status, review = "completed", native_review
    if status is None or review is None:
        raise ValueError(
            f"Run status {native_run!r} with review status {native_review!r} is "
            "ambiguous; pass --status and --review explicitly"
        )

    if fresh_tokens is not None:
        tokens = int(fresh_tokens)
    elif client == "claude":
        if not usage_events:
            raise ValueError(
                "Claude runs need the usage of every result event in "
                "agent/events.jsonl and this recording has none; summary.json keeps "
                "only the last interaction. Pass --fresh-tokens (and "
                "--tokens-lower-bound when it is a floor)"
            )
        tokens = sum(_claude_tokens(usage) for usage in usage_events)
    elif isinstance(summary.get("usage"), dict):
        tokens = _fresh_tokens(client, summary["usage"])
    else:
        raise ValueError(
            "The recording has no usage receipt; pass --fresh-tokens (and "
            "--tokens-lower-bound when it is a floor)"
        )

    match = _RUN_ID_RE.search(summary.get("run", ""))
    if not match:
        raise ValueError(f"Cannot read the run id from {summary.get('run')!r}")
    run_id, day, time = match.groups()
    family, client_label = _CLIENTS[client]
    cost = summary.get("cost_usd")
    return {
        "id": "",
        "family": family,
        "client": client_label,
        "model": model_name.strip(),
        "effort": summary["effort"],
        "attempt": "single",
        "current": True,
        "recordedAt": (
            f"{day[:4]}-{day[4:6]}-{day[6:]}T{time[:2]}:{time[2:4]}:{time[4:]}Z"
        ),
        "status": status,
        "review": review,
        "checks": dict(summary["grade"]["results"]),
        "activeSeconds": round(float(summary["durations_s"]["agent"]), 3),
        "freshTokens": tokens,
        "freshTokensLowerBound": bool(fresh_tokens_lower_bound),
        "quota": {"fiveHourPp": five_hour_pp, "weeklyPp": weekly_pp},
        "usd": (
            {"amount": round(cost, 2), "source": "claude-cli-list-cost"}
            if client == "claude" and cost is not None
            else {"amount": None, "source": None}
        ),
        "notes": list(notes or []),
        "sourceRunId": run_id,
    }


def _portable_iso(text: object) -> object:
    """An ISO timestamp in the form every supported Python parses.

    Python 3.10's fromisoformat needs a 3 or 6 digit fraction and does not
    accept a trailing Z.
    """
    if not isinstance(text, str):
        return text
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return re.sub(
        r"\.(\d+)", lambda match: "." + match.group(1)[:6].ljust(6, "0"), text, count=1
    )


def _record_value(record: dict, key: str, check, expected: str) -> object:
    value = record.get(key)
    if not check(value):
        raise ValueError(
            f"The run record's {key} is {value!r}, not {expected}; the run may "
            "still be in progress"
        )
    return value


def _is_amount(value: object) -> bool:
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
    )


def run_from_local_record(
    record: dict,
    model_name: str,
    status: str | None = None,
    review: str | None = None,
    notes: list[str] | None = None,
) -> dict:
    """Turn a maid-bench local run.json record into a benchmarks run record.

    The record's own status and review_category are used when the run
    completed with a known review category; anything else needs an explicit
    status and review. recordedAt is the record's started_at.
    """
    if not model_name or not model_name.strip():
        raise ValueError("A display --model-name is required")
    client = record.get("client")
    key = client.lower() if isinstance(client, str) else client
    if key not in _CLIENTS:
        raise ValueError(f"Unknown maid-bench client {client!r}")
    if status is not None and status not in _STATUSES:
        raise ValueError(f"Unknown status {status!r}")
    if review is not None and review not in _REVIEWS:
        raise ValueError(f"Unknown review {review!r}")

    grade = _record_value(
        record, "grade", lambda v: isinstance(v, dict), "a grade object"
    )
    if grade.get("status") != "graded":
        raise ValueError(
            f"The run record's grade status is {grade.get('status')!r}, not 'graded'"
        )
    results = grade.get("results")
    if not isinstance(results, dict) or not results:
        raise ValueError("The run record's grade has no results")
    seconds = _record_value(record, "active_seconds", _is_amount, "a duration")
    tokens = _record_value(
        record,
        "fresh_tokens",
        lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0,
        "a token count",
    )
    run_id = _record_value(
        record, "run_id", lambda v: isinstance(v, str) and bool(v), "a run id"
    )
    effort = _record_value(
        record, "effort", lambda v: isinstance(v, str) and bool(v), "an effort"
    )
    native_status = record.get("status")
    native_review = record.get("review_category")
    if status is None and review is None:
        if native_status != "completed":
            raise ValueError(
                f"The run record's status is {native_status!r}, not 'completed'; "
                "pass --status and --review explicitly"
            )
        if native_review not in _REVIEWS:
            raise ValueError(
                f"The run record's review category is {native_review!r}, which is "
                "not a known review outcome; pass --status and --review explicitly"
            )
        status, review = "completed", native_review
    if status is None or review is None:
        raise ValueError("Pass --status and --review together")

    started = record.get("started_at")
    try:
        begun = datetime.fromisoformat(_portable_iso(started))
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"The run record's started_at is {started!r}, not an ISO timestamp"
        ) from error
    if begun.tzinfo is None:
        # Reading it as this machine's local time would shift the board date.
        raise ValueError(
            f"The run record's started_at is {started!r}, which has no UTC offset"
        )
    recorded = begun.astimezone(timezone.utc)
    family, client_label = _CLIENTS[key]
    return {
        "id": "",
        "family": family,
        "client": client_label,
        "model": model_name.strip(),
        "effort": effort,
        "attempt": "single",
        "current": True,
        "recordedAt": recorded.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "review": review,
        "checks": dict(results),
        "activeSeconds": round(float(seconds), 3),
        "freshTokens": tokens,
        "freshTokensLowerBound": False,
        "quota": {"fiveHourPp": None, "weeklyPp": None},
        "usd": {"amount": None, "source": None},
        "notes": list(notes or []),
        "sourceRunId": run_id,
    }


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _check_new_run(campaign: dict, run: dict) -> None:
    if any(r["sourceRunId"] == run["sourceRunId"] for r in campaign["runs"]):
        raise ValueError(f"Recording {run['sourceRunId']} is already on the board")
    known = [r["model"] for r in campaign["runs"]]
    known += [entry["model"] for entry in campaign["notRun"]]
    for name in known:
        if _slug(name) == _slug(run["model"]) and name != run["model"]:
            raise ValueError(
                f"--model-name {run['model']!r} differs only in spelling from "
                f"{name!r} on the board; use the existing name"
            )


def _board_id(run: dict) -> str:
    stamp = run["sourceRunId"].rsplit("__", 1)[-1].lower()
    return f"{_slug(run['model'])}-{run['effort']}-{stamp}"


def _prune_not_run(campaign: dict, run: dict) -> None:
    remaining = []
    for entry in campaign["notRun"]:
        if (entry["family"], entry["model"]) == (run["family"], run["model"]):
            entry["efforts"] = [e for e in entry["efforts"] if e != run["effort"]]
        if entry["efforts"]:
            remaining.append(entry)
    campaign["notRun"] = remaining


def _refresh_board_date(campaign: dict, today: date) -> None:
    """Apply the publication day's policy to all repeat rows, including carryovers."""
    day = max(campaign["board"]["updatedAt"], today.isoformat())
    campaign["board"]["updatedAt"] = day
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for run in campaign["runs"]:
        if run["attempt"] == "repeat":
            groups.setdefault(_configuration(run), []).append(run)
    for group in groups.values():
        group.sort(key=lambda run: run["recordedAt"])
        representative = _representative_attempt(campaign, group, day)
        for run in group:
            run["current"] = run is representative


def add_repeat_attempt(campaign: dict, run: dict, today: date) -> dict:
    """Return a new snapshot with the run as a repeat attempt.

    Repeat attempts are independent runs of one configuration. A single run
    already on the board becomes the study's first attempt, and the best
    attempt or the latest attempt represents it under the publication policy.
    """
    _check_new_run(campaign, run)
    updated = copy.deepcopy(campaign)
    added = copy.deepcopy(run)
    key = (added["family"], added["model"], added["effort"])
    existing = [
        other
        for other in updated["runs"]
        if (other["family"], other["model"], other["effort"]) == key
    ]
    other_kinds = sorted(
        {other["attempt"] for other in existing} - {"single", "repeat"}
    )
    if other_kinds or len([o for o in existing if o["attempt"] == "single"]) > 1:
        raise ValueError(
            f"{added['model']} {added['effort']} has replaced runs "
            f"({', '.join(other_kinds) or 'single'}); a repeat study needs a "
            "configuration whose runs are all independent attempts"
        )
    declared = sorted(check["id"] for check in updated["checks"])
    if not isinstance(added.get("checks"), dict) or sorted(added["checks"]) != declared:
        raise ValueError(
            f"Recording {added['sourceRunId']} checks do not match the declared checks"
        )
    added["attempt"] = "repeat"
    added["id"] = _board_id(added)
    added["publishedOn"] = today.isoformat()
    updated["runs"].append(added)
    for other in existing:
        other["attempt"] = "repeat"
    added["current"] = False
    _prune_not_run(updated, added)
    _refresh_board_date(updated, today)
    validate_benchmark_campaign(updated)
    return updated


def add_run(campaign: dict, run: dict, today: date) -> dict:
    """Return a new snapshot with the run as current for its configuration."""
    _check_new_run(campaign, run)
    if any(
        other["attempt"] == "repeat"
        and (other["family"], other["model"], other["effort"])
        == (run["family"], run["model"], run["effort"])
        for other in campaign["runs"]
    ):
        raise ValueError(
            f"{run['model']} {run['effort']} has repeat attempts on the board; "
            "add this run as another attempt with --repeat"
        )
    updated = copy.deepcopy(campaign)
    added = copy.deepcopy(run)
    key = (added["family"], added["model"], added["effort"])
    replaced = False
    for existing in current_runs(updated):
        if (existing["family"], existing["model"], existing["effort"]) == key:
            existing["current"] = False
            replaced = True
    added["current"] = True
    added["attempt"] = "rerun" if replaced else "single"
    for existing in current_runs(campaign):
        same = (existing["family"], existing["model"], existing["effort"]) == key
        if same and existing["recordedAt"] > added["recordedAt"]:
            raise ValueError(
                f"Recording {added['sourceRunId']} is older than the current "
                f"{existing['model']} {existing['effort']} run "
                f"({existing['recordedAt']}); it cannot replace it"
            )
    added["id"] = _board_id(added)
    added["publishedOn"] = today.isoformat()
    updated["runs"].append(added)
    _prune_not_run(updated, added)
    _refresh_board_date(updated, today)
    validate_benchmark_campaign(updated)
    return updated


def import_benchmark_run(
    website_dir: Path,
    recording_dir: Path,
    model_name: str,
    today: date,
    status: str | None = None,
    review: str | None = None,
    five_hour_pp: float | None = None,
    weekly_pp: float | None = None,
    notes: list[str] | None = None,
    fresh_tokens: int | None = None,
    fresh_tokens_lower_bound: bool = False,
) -> dict:
    """Add a recording to the snapshot and re-render the page together."""
    snapshot_path = website_dir / "data" / _SNAPSHOT_NAME
    original = snapshot_path.read_bytes()
    campaign = json.loads(original.decode("utf-8"))
    summary = json.loads((recording_dir / "summary.json").read_text(encoding="utf-8"))
    run = run_from_summary(
        summary,
        model_name,
        status,
        review,
        five_hour_pp,
        weekly_pp,
        notes,
        # Explicit tokens replace the event stream, which may be the reason
        # they are needed (for example a truncated stream after a timeout).
        usage_events=(
            None if fresh_tokens is not None else _result_usages(recording_dir, summary)
        ),
        fresh_tokens=fresh_tokens,
        fresh_tokens_lower_bound=fresh_tokens_lower_bound,
    )
    updated = add_run(campaign, run, today)

    _write(snapshot_path, json.dumps(updated, indent=2, ensure_ascii=False) + "\n")
    try:
        # update_benchmarks_page validates and writes the page only on success.
        update_benchmarks_page(website_dir)
    except BaseException:
        _write(snapshot_path, original.decode("utf-8"))
        raise
    return updated


def import_local_benchmark_run(
    website_dir: Path,
    run_dir: Path,
    model_name: str,
    today: date,
    repeat: bool = False,
    notes: list[str] | None = None,
    status: str | None = None,
    review: str | None = None,
) -> dict:
    """Add a local run folder's run.json to the snapshot and re-render."""
    snapshot_path = website_dir / "data" / _SNAPSHOT_NAME
    original = snapshot_path.read_bytes()
    campaign = json.loads(original.decode("utf-8"))
    record = json.loads((run_dir / _LOCAL_RECORD_NAME).read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"{run_dir / _LOCAL_RECORD_NAME} is not a run record object")
    board = campaign["board"]
    for field, expected in (
        ("baseline_commit", board["baselineCommit"]),
        ("timeout_seconds", board["timeLimitSeconds"]),
    ):
        if record.get(field) != expected:
            raise ValueError(
                f"The run record's {field} is {record.get(field)!r} but the board "
                f"uses {expected!r}; the run followed a different protocol"
            )
    run = run_from_local_record(record, model_name, status, review, notes)
    if not repeat and any(
        (other["family"], other["model"], other["effort"])
        == (run["family"], run["model"], run["effort"])
        for other in campaign["runs"]
    ):
        # A plain import would replace the board row as a rerun, and a
        # replaced run cannot join a repeat study afterwards.
        raise ValueError(
            f"{run['model']} {run['effort']} is already on the board; add a "
            "further local attempt with --repeat"
        )
    add = add_repeat_attempt if repeat else add_run
    updated = add(campaign, run, today)

    _write(snapshot_path, json.dumps(updated, indent=2, ensure_ascii=False) + "\n")
    try:
        update_benchmarks_page(website_dir)
    except BaseException:
        _write(snapshot_path, original.decode("utf-8"))
        raise
    return updated


def _result_usages(recording_dir: Path, summary: dict) -> list[dict] | None:
    """Usage of every result event in the run's native Claude event stream."""
    if summary.get("client") != "claude" or not summary.get("run"):
        return None
    events = recording_dir / Path(summary["run"]).parent / "agent" / "events.jsonl"
    if not events.is_file():
        return None
    usages = []
    after_last_result = 0
    for number, line in enumerate(events.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            # A skipped line could hide an interaction's tokens.
            raise ValueError(
                f"{events} line {number} is not valid JSON; fix the event stream "
                "or pass --fresh-tokens"
            ) from error
        if not isinstance(event, dict):
            raise ValueError(f"{events} line {number} is not an event object")
        if event.get("type") == "result":
            if not isinstance(event.get("usage"), dict):
                # Skipping it would hide that interaction's tokens.
                raise ValueError(
                    f"{events} line {number} is a result event without usage; "
                    "pass --fresh-tokens"
                )
            usages.append(event["usage"])
            after_last_result = 0
        else:
            after_last_result += 1
    if usages and after_last_result:
        # The session kept working after its last result event, so it was
        # cut off and the summed usage covers only part of the run.
        raise ValueError(
            f"{events} has {after_last_result} events after its last result "
            "event; pass --fresh-tokens (and --tokens-lower-bound)"
        )
    return usages


def _write(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording_dir", type=Path)
    parser.add_argument("--model-name", required=True)
    parser.add_argument("--status", choices=sorted(_STATUSES))
    parser.add_argument("--review", choices=sorted(_REVIEWS))
    parser.add_argument("--five-hour-pp", type=float)
    parser.add_argument("--weekly-pp", type=float)
    parser.add_argument("--note", action="append", default=[])
    parser.add_argument("--fresh-tokens", type=int)
    parser.add_argument("--tokens-lower-bound", action="store_true")
    parser.add_argument(
        "--local-record",
        action="store_true",
        help="recording_dir is a local run folder holding run.json "
        "(OpenCode with a local model) instead of a summary.json recording",
    )
    parser.add_argument(
        "--repeat",
        action="store_true",
        help="with --local-record: add the run as a repeat attempt of its "
        "model and effort using the board’s repeat-selection policy",
    )
    args = parser.parse_args(argv)
    website = Path(__file__).resolve().parents[1] / "website"
    if args.repeat and not args.local_record:
        parser.error("--repeat needs --local-record")
    if args.local_record:
        unsupported = [
            flag
            for flag, value in (
                ("--five-hour-pp", args.five_hour_pp),
                ("--weekly-pp", args.weekly_pp),
                ("--fresh-tokens", args.fresh_tokens),
                ("--tokens-lower-bound", args.tokens_lower_bound or None),
            )
            if value is not None
        ]
        if unsupported:
            parser.error(f"--local-record does not take {', '.join(unsupported)}")
        updated = import_local_benchmark_run(
            website,
            args.recording_dir,
            args.model_name,
            datetime.now(timezone.utc).date(),
            args.repeat,
            args.note,
            args.status,
            args.review,
        )
        added = updated["runs"][-1]
        board_row = next(
            run
            for run in updated["runs"]
            if run["current"]
            and (run["family"], run["model"], run["effort"])
            == (added["family"], added["model"], added["effort"])
        )
        print(
            f"Added {added['id']}; the board row for "
            f"{board_row['model']} ({board_row['effort']}) is {board_row['id']}; "
            f"{len(updated['runs'])} runs on the board."
        )
        return 0
    updated = import_benchmark_run(
        website,
        args.recording_dir,
        args.model_name,
        # The page labels dates UTC.
        datetime.now(timezone.utc).date(),
        args.status,
        args.review,
        args.five_hour_pp,
        args.weekly_pp,
        args.note,
        args.fresh_tokens,
        args.tokens_lower_bound,
    )
    added = updated["runs"][-1]
    print(
        f"Added {added['model']} ({added['effort']}) as {added['id']}; "
        f"{len(updated['runs'])} runs on the board."
    )
    return 0


if __name__ == "__main__":
    sys.exit(_main())
