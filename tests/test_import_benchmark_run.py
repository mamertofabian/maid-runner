"""Behavioral tests for scripts/import_benchmark_run.py.

The importer adds one maid-bench recording to the living benchmarks board:
it reads the recording's summary.json, turns it into a run record, marks it
as the current run for its model and effort, and re-renders the page. These
tests use small synthetic summaries in the shape maid-bench writes.
"""

import copy
import json
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_NAME = "benchmarks-support-triage.json"
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"
CHECKS = [f"H{n}" for n in range(1, 8)] + [f"R{n}" for n in range(1, 9)]
TODAY = date(2027, 1, 15)


def _summary(
    client: str = "claude",
    model: str = "claude-opus-6",
    effort: str = "high",
    *,
    review_status: str | None = "ready",
    failed: tuple[str, ...] = ("R5",),
    stamp: str = "20270114T101500Z",
    run_status: str = "complete",
) -> dict:
    usage = {
        "claude": {
            "input_tokens": 100,
            "cache_creation_input_tokens": 1000,
            "cache_read_input_tokens": 50000,
            "output_tokens": 400,
        },
        "codex": {
            "input_tokens": 9000,
            "cached_input_tokens": 7000,
            "cache_write_input_tokens": 0,
            "output_tokens": 500,
            "reasoning_output_tokens": 200,
        },
        "antigravity": {
            "input_tokens": 3000,
            "output_tokens": 700,
            "thinking_tokens": 300,
            "cache_read_tokens": 90000,
            "total_tokens": 3700,
        },
    }
    return {
        "client": client,
        "model": model,
        "effort": effort,
        "run": f"runs/support-triage-model-comparison__{client}-recorded-maid__r1__{stamp}/run.json",
        "run_status": run_status,
        "durations_s": {"agent": 1234.56789, "grade": 0.5},
        "grade": {
            "status": "graded",
            "results": {
                check: ("failed" if check in failed else "passed") for check in CHECKS
            },
        },
        "usage": usage.get(client, usage["claude"]),
        "cost_usd": 3.456 if client == "claude" else None,
        "review_status": review_status,
        "reviews": [],
    }


# Claude Code writes one result event per interaction; summary.json keeps only
# the last one, so fresh tokens must be summed over all of them.
CLAUDE_RESULTS = [
    {"input_tokens": 20, "cache_creation_input_tokens": 5000, "output_tokens": 900},
    {"input_tokens": 100, "cache_creation_input_tokens": 1000, "output_tokens": 400},
]


def _board() -> dict:
    snapshot = ROOT / "website" / "data" / SNAPSHOT_NAME
    return json.loads(snapshot.read_text(encoding="utf-8"))


def test_run_from_summary_maps_a_claude_recording() -> None:
    from scripts.import_benchmark_run import run_from_summary

    run = run_from_summary(
        _summary(),
        "Claude Opus 6",
        five_hour_pp=12,
        weekly_pp=2,
        usage_events=CLAUDE_RESULTS,
    )

    assert run["family"] == "claude"
    assert run["client"] == "Claude Code"
    assert run["model"] == "Claude Opus 6"
    assert run["effort"] == "high"
    assert run["status"] == "completed"
    assert run["review"] == "ready"
    assert run["current"] is True
    assert run["recordedAt"] == "2027-01-14T10:15:00Z"
    assert run["sourceRunId"] == (
        "support-triage-model-comparison__claude-recorded-maid__r1__20270114T101500Z"
    )
    assert run["checks"]["R5"] == "failed" and run["checks"]["H1"] == "passed"
    assert run["activeSeconds"] == 1234.568
    # Claude: uncached input + cache creation + output, summed over every
    # interaction's result event (5920 + 1500), not just the last.
    assert run["freshTokens"] == 7420
    assert run["freshTokensLowerBound"] is False
    assert run["quota"] == {"fiveHourPp": 12, "weeklyPp": 2}
    assert run["usd"] == {"amount": 3.46, "source": "claude-cli-list-cost"}


def test_run_from_summary_counts_fresh_tokens_per_client() -> None:
    from scripts.import_benchmark_run import run_from_summary

    codex = run_from_summary(
        _summary("codex", "gpt-7", "xhigh", review_status="fixed-after-final-review"),
        "GPT-7",
    )
    gemini = run_from_summary(
        _summary("antigravity", "gemini-5-neon-high"), "Gemini 5 Neon"
    )

    # Codex: input minus cached reads, plus output.
    assert codex["freshTokens"] == 2500
    assert codex["family"] == "gpt" and codex["client"] == "Codex CLI"
    assert codex["review"] == "fixed-after-final-review"
    assert codex["usd"] == {"amount": None, "source": None}
    # Antigravity: input plus output.
    assert gemini["freshTokens"] == 3700
    assert gemini["family"] == "gemini" and gemini["client"] == "Antigravity CLI"
    assert gemini["quota"] == {"fiveHourPp": None, "weeklyPp": None}


def test_run_from_summary_requires_explicit_outcome_when_review_is_ambiguous() -> None:
    from scripts.import_benchmark_run import run_from_summary

    ambiguous = _summary(review_status="incomplete")
    timed_out = _summary(review_status="ready", run_status="agent-timeout")

    with pytest.raises(ValueError):
        run_from_summary(ambiguous, "Claude Opus 6", usage_events=CLAUDE_RESULTS)
    # A ready review does not make a session that did not complete normally
    # a completed run.
    with pytest.raises(ValueError):
        run_from_summary(timed_out, "Claude Opus 6", usage_events=CLAUDE_RESULTS)
    run = run_from_summary(
        ambiguous,
        "Claude Opus 6",
        status="quota-exhausted",
        review="plan-review-only",
        notes=["The five-hour quota ran out during planning."],
        usage_events=CLAUDE_RESULTS,
    )

    assert run["status"] == "quota-exhausted"
    assert run["review"] == "plan-review-only"
    assert run["notes"] == ["The five-hour quota ran out during planning."]


def test_run_from_summary_rejects_unknown_clients_and_values() -> None:
    from scripts.import_benchmark_run import run_from_summary

    events = {"usage_events": CLAUDE_RESULTS}
    with pytest.raises(ValueError):
        run_from_summary(_summary("cursor"), "Some Model", **events)
    with pytest.raises(ValueError):
        run_from_summary(_summary(), "Claude Opus 6", status="abandoned", **events)
    with pytest.raises(ValueError):
        run_from_summary(_summary(), "Claude Opus 6", review="approved", **events)
    with pytest.raises(ValueError):
        run_from_summary(_summary(), "  ", **events)
    # Claude needs every interaction's usage, not the summary's last one.
    with pytest.raises(ValueError):
        run_from_summary(_summary(), "Claude Opus 6")


def test_run_from_summary_needs_explicit_tokens_without_a_usage_receipt() -> None:
    from scripts.import_benchmark_run import run_from_summary

    missing = _summary("codex", "gpt-7", "high")
    missing["usage"] = None

    with pytest.raises(ValueError):
        run_from_summary(missing, "GPT-7")
    run = run_from_summary(
        missing, "GPT-7", fresh_tokens=4200, fresh_tokens_lower_bound=True
    )

    assert run["freshTokens"] == 4200
    assert run["freshTokensLowerBound"] is True


def test_add_run_appends_a_new_model_and_updates_the_board_date() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary
    from scripts.render_benchmarks_page import current_runs

    board = _board()
    original = copy.deepcopy(board)
    run = run_from_summary(_summary(), "Claude Opus 6", usage_events=CLAUDE_RESULTS)

    updated = add_run(board, run, TODAY)

    assert board == original
    assert len(updated["runs"]) == len(board["runs"]) + 1
    assert updated["runs"][-1]["model"] == "Claude Opus 6"
    assert updated["runs"][-1]["attempt"] == "single"
    assert updated["board"]["updatedAt"] == "2027-01-15"
    assert updated["runs"][-1]["id"] in {r["id"] for r in current_runs(updated)}


def test_add_run_replaces_the_current_run_of_the_same_model_and_effort() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary
    from scripts.render_benchmarks_page import current_runs

    board = _board()
    rerun = run_from_summary(
        _summary(model="claude-opus-5-5", effort="medium"),
        "Claude Opus 5.5",
        usage_events=CLAUDE_RESULTS,
    )

    updated = add_run(board, rerun, TODAY)
    by_id = {run["id"]: run for run in updated["runs"]}
    current = [
        run
        for run in current_runs(updated)
        if (run["model"], run["effort"]) == ("Claude Opus 5.5", "medium")
    ]

    assert by_id["claude-opus-medium"]["current"] is False
    assert [run["id"] for run in current] == [updated["runs"][-1]["id"]]
    assert updated["runs"][-1]["attempt"] == "rerun"


def test_add_run_rejects_a_recording_already_on_the_board() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary

    board = _board()
    run = run_from_summary(_summary(), "Claude Opus 6", usage_events=CLAUDE_RESULTS)
    once = add_run(board, run, TODAY)

    with pytest.raises(ValueError):
        add_run(once, run, TODAY)


def test_add_run_rejects_a_recording_older_than_the_current_run() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary

    # claude-opus-medium on the board was recorded 2026-11-28T23:21:02Z.
    older = run_from_summary(
        _summary(model="claude-opus-5-5", effort="medium", stamp="20261127T090000Z"),
        "Claude Opus 5.5",
        usage_events=CLAUDE_RESULTS,
    )

    with pytest.raises(ValueError):
        add_run(_board(), older, TODAY)


def test_add_run_rejects_a_differently_spelled_existing_model() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary

    # "claude opus 5.5" would silently start a second board entry next to
    # "Claude Opus 5.5" instead of replacing it.
    run = run_from_summary(
        _summary(model="claude-opus-5-5", effort="medium"),
        "claude opus 5.5",
        usage_events=CLAUDE_RESULTS,
    )

    with pytest.raises(ValueError):
        add_run(_board(), run, TODAY)

    # The same applies to names that only appear in the not-run list.
    board = _board()
    board["notRun"] = [
        {
            "family": "claude",
            "model": "Claude Opus 6",
            "efforts": ["max"],
            "reason": "Not run yet.",
        }
    ]
    new = run_from_summary(
        _summary(model="claude-opus-6", effort="high"),
        "claude opus 6",
        usage_events=CLAUDE_RESULTS,
    )
    with pytest.raises(ValueError):
        add_run(board, new, TODAY)


def test_add_run_removes_the_configuration_from_the_not_run_list() -> None:
    from scripts.import_benchmark_run import add_run, run_from_summary

    # Models that are not on the live board, so their efforts stay unrun.
    board = _board()
    board["notRun"] = [
        {
            "family": "claude",
            "model": "Claude Opus 6",
            "efforts": ["max", "low"],
            "reason": "Not run yet.",
        },
        {
            "family": "claude",
            "model": "Claude Sonnet 6",
            "efforts": ["max"],
            "reason": "Not run yet.",
        },
    ]
    run = run_from_summary(
        _summary(model="claude-opus-6", effort="max"),
        "Claude Opus 6",
        usage_events=CLAUDE_RESULTS,
    )

    updated = add_run(board, run, TODAY)

    assert updated["notRun"] == [
        {
            "family": "claude",
            "model": "Claude Opus 6",
            "efforts": ["low"],
            "reason": "Not run yet.",
        },
        {
            "family": "claude",
            "model": "Claude Sonnet 6",
            "efforts": ["max"],
            "reason": "Not run yet.",
        },
    ]


def _site(tmp_path: Path) -> tuple[Path, Path, Path]:
    website = tmp_path / "website"
    (website / "data").mkdir(parents=True)
    (website / "benchmarks").mkdir()
    snapshot = website / "data" / SNAPSHOT_NAME
    snapshot.write_text(json.dumps(_board(), indent=2) + "\n", encoding="utf-8")
    page = website / "benchmarks" / "index.html"
    page.write_text(f"<main>{START}\n<p>old</p>\n{END}</main>\n", encoding="utf-8")
    return website, snapshot, page


def _recording(tmp_path: Path, summary: dict, name: str = "recording") -> Path:
    recording = tmp_path / name
    recording.mkdir()
    (recording / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    # maid-bench keeps the native event stream beside run.json.
    events = recording / Path(summary["run"]).parent / "agent" / "events.jsonl"
    events.parent.mkdir(parents=True)
    lines = [json.dumps({"type": "system"})]
    lines += [
        json.dumps({"type": "result", "usage": usage}) for usage in CLAUDE_RESULTS
    ]
    events.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return recording


def test_import_benchmark_run_updates_snapshot_and_page(tmp_path: Path) -> None:
    from scripts.import_benchmark_run import import_benchmark_run
    from scripts.render_benchmarks_page import render_benchmarks_html

    website, snapshot, page = _site(tmp_path)
    recording = _recording(tmp_path, _summary())

    updated = import_benchmark_run(
        website, recording, "Claude Opus 6", TODAY, five_hour_pp=9, weekly_pp=1
    )
    stored = json.loads(snapshot.read_text(encoding="utf-8"))
    block = page.read_text(encoding="utf-8").split(START, 1)[1].split(END, 1)[0]

    assert stored == updated
    assert stored["runs"][-1]["model"] == "Claude Opus 6"
    assert stored["runs"][-1]["quota"] == {"fiveHourPp": 9, "weeklyPp": 1}
    # Every interaction's result event counts, read from the recording.
    assert stored["runs"][-1]["freshTokens"] == 7420
    assert block.strip() == render_benchmarks_html(stored).strip()
    assert "Claude Opus 6" in block


def test_import_benchmark_run_leaves_files_untouched_on_failure(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_benchmark_run

    website, snapshot, page = _site(tmp_path)
    before = (snapshot.read_bytes(), page.read_bytes())
    ambiguous = _recording(tmp_path, _summary(review_status="incomplete"))

    with pytest.raises(ValueError):
        import_benchmark_run(website, ambiguous, "Claude Opus 6", TODAY)
    assert (snapshot.read_bytes(), page.read_bytes()) == before

    page.write_text("<main>no markers</main>\n", encoding="utf-8")
    before = (snapshot.read_bytes(), page.read_bytes())
    good = _recording(tmp_path, _summary(), name="good")
    with pytest.raises(ValueError):
        import_benchmark_run(website, good, "Claude Opus 6", TODAY)
    assert (snapshot.read_bytes(), page.read_bytes()) == before


def test_import_benchmark_run_rejects_unreadable_event_streams(tmp_path: Path) -> None:
    from scripts.import_benchmark_run import import_benchmark_run

    website, snapshot, page = _site(tmp_path)
    before = (snapshot.read_bytes(), page.read_bytes())
    recording = _recording(tmp_path, _summary())
    events = next(recording.rglob("events.jsonl"))
    events.write_text(
        events.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8"
    )

    # A skipped line could hide an interaction's tokens, so it stops loudly.
    with pytest.raises(ValueError):
        import_benchmark_run(website, recording, "Claude Opus 6", TODAY)
    assert (snapshot.read_bytes(), page.read_bytes()) == before


def test_import_benchmark_run_rejects_result_events_without_usage(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_benchmark_run

    website, snapshot, page = _site(tmp_path)
    before = (snapshot.read_bytes(), page.read_bytes())
    for name, extra in (
        ("no-usage", {"type": "result"}),
        ("not-object", ["result"]),
        # Work after the last result means the session was cut off, so the
        # summed result usage is only part of the run's tokens.
        ("cut-off", {"type": "assistant", "message": {"content": []}}),
    ):
        recording = _recording(tmp_path, _summary(), name=name)
        events = next(recording.rglob("events.jsonl"))
        events.write_text(
            events.read_text(encoding="utf-8") + json.dumps(extra) + "\n",
            encoding="utf-8",
        )

        with pytest.raises(ValueError):
            import_benchmark_run(website, recording, "Claude Opus 6", TODAY)
        assert (snapshot.read_bytes(), page.read_bytes()) == before


def test_import_benchmark_run_uses_explicit_tokens_without_reading_events(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    recording = _recording(tmp_path, _summary())
    next(recording.rglob("events.jsonl")).write_text("{truncated", encoding="utf-8")

    updated = import_benchmark_run(
        website,
        recording,
        "Claude Opus 6",
        TODAY,
        fresh_tokens=9000,
        fresh_tokens_lower_bound=True,
    )

    assert updated["runs"][-1]["freshTokens"] == 9000
    assert updated["runs"][-1]["freshTokensLowerBound"] is True


def test_run_from_summary_reports_incomplete_usage_as_a_value_error() -> None:
    from scripts.import_benchmark_run import run_from_summary

    partial = _summary("codex", "gpt-7", "high")
    del partial["usage"]["output_tokens"]
    flagged = _summary("codex", "gpt-7", "high")
    flagged["usage"]["input_tokens"] = True
    uncached = _summary("codex", "gpt-7", "high")
    del uncached["usage"]["cached_input_tokens"]
    overcached = _summary("codex", "gpt-7", "high")
    overcached["usage"]["cached_input_tokens"] = 99999

    for summary in (partial, flagged, uncached, overcached):
        with pytest.raises(ValueError):
            run_from_summary(summary, "GPT-7")
    # Claude result events with missing or non-numeric counts are not zeros.
    for usage in (
        {"output_tokens": 5},
        {"input_tokens": None, "cache_creation_input_tokens": 1, "output_tokens": 2},
        {"input_tokens": "7", "cache_creation_input_tokens": 1, "output_tokens": 2},
    ):
        with pytest.raises(ValueError):
            run_from_summary(_summary(), "Claude Opus 6", usage_events=[usage])
