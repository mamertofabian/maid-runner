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
    current_runs,
    update_benchmarks_page,
    validate_benchmark_campaign,
)

_SNAPSHOT_NAME = "benchmarks-support-triage.json"
_CLIENTS = {
    "claude": ("claude", "Claude Code"),
    "codex": ("gpt", "Codex CLI"),
    "antigravity": ("gemini", "Antigravity CLI"),
}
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


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def add_run(campaign: dict, run: dict, today: date) -> dict:
    """Return a new snapshot with the run as current for its configuration."""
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
    stamp = added["sourceRunId"].rsplit("__", 1)[-1].lower()
    added["id"] = f"{_slug(added['model'])}-{added['effort']}-{stamp}"
    updated["runs"].append(added)
    remaining = []
    for entry in updated["notRun"]:
        if (entry["family"], entry["model"]) == (added["family"], added["model"]):
            entry["efforts"] = [e for e in entry["efforts"] if e != added["effort"]]
        if entry["efforts"]:
            remaining.append(entry)
    updated["notRun"] = remaining
    updated["board"]["updatedAt"] = today.isoformat()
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
    args = parser.parse_args(argv)
    website = Path(__file__).resolve().parents[1] / "website"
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
