"""Behavioral tests for importing local-model runs onto the benchmarks board.

A local run is recorded by maid-bench as a run.json (not the summary.json of
the cloud recordings). The importer turns it into a board run, and repeated
attempts of one configuration join a repeat study whose board row is the
highest-composite attempt.
"""

import copy
import json
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

SNAPSHOT_NAME = "benchmarks-support-triage.json"
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"
TODAY = date(2026, 12, 7)
CHECK_IDS = ("H1", "H2", "R1", "R2")
MODEL = "Local Q"


def _record(
    stamp: str = "20261206T233753Z",
    *,
    effort: str = "low",
    failed: tuple[str, ...] = (),
    status: str = "completed",
    review_category: str | None = "ready",
    client: str = "OpenCode",
    seconds: float = 479.056,
    tokens: int = 218571,
) -> dict:
    """The fields of a maid-bench local run.json that the board uses."""
    # maid-bench stamps the run id just before the run starts, so the two
    # can differ by a second; the board date comes from started_at.
    begun = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ") + timedelta(seconds=1)
    started = begun.strftime("%Y-%m-%dT%H:%M:%S") + ".008173+00:00"
    record = {
        "run_id": f"support-triage__opencode-recorded-maid__{effort}__{stamp}",
        "client": client,
        "client_version": "opencode v2.4.1",
        "model": "local-q-long",
        "effort": effort,
        "status": status,
        "started_at": started,
        "baseline_commit": "0" * 40,
        "timeout_seconds": 3600,
        "active_seconds": seconds,
        "fresh_tokens": tokens,
        "grade": {
            "status": "graded",
            "results": {
                check: ("failed" if check in failed else "passed")
                for check in CHECK_IDS
            },
        },
    }
    if review_category is not None:
        record["review_category"] = review_category
    return record


def _board(runs: list[dict] | None = None) -> dict:
    return {
        "semantics": {
            "source": "Synthetic snapshot for local import tests.",
            "refresh": "Not refreshed.",
            "freshTokens": "Lead-agent uncached input plus output.",
            "quota": "Meters differ by provider.",
            "usd": "A missing amount is shown as not reported.",
        },
        "board": {
            "id": "synthetic",
            "title": "Synthetic",
            "updatedAt": "2026-12-01",
            "taskPrompt": "Do the synthetic task.",
            "baselineCommit": "0" * 40,
            "timeLimitSeconds": 3600,
            "videoUrl": "https://example.com/video",
        },
        "checks": [
            {
                "id": check,
                "kind": "acceptance" if check.startswith("H") else "robustness",
                "baseline": "fail",
                "description": f"Check {check}.",
            }
            for check in CHECK_IDS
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
        "runs": runs
        or [
            {
                "id": "cloud-c-high",
                "family": "claude",
                "client": "Claude Code",
                "model": "Cloud C",
                "effort": "high",
                "attempt": "single",
                "current": True,
                "recordedAt": "2026-12-01T10:00:00Z",
                "status": "completed",
                "review": "ready",
                "checks": {check: "passed" for check in CHECK_IDS},
                "activeSeconds": 600.0,
                "freshTokens": 100000,
                "freshTokensLowerBound": False,
                "quota": {"fiveHourPp": 10, "weeklyPp": 1},
                "usd": {"amount": 1.0, "source": "claude-cli-list-cost"},
                "notes": [],
                "sourceRunId": "source-cloud-c-high",
            }
        ],
        "publishedComparison": [],
        "notRun": [],
        "limits": ["Synthetic limit."],
    }


def _local(record: dict) -> dict:
    from scripts.import_benchmark_run import run_from_local_record

    return run_from_local_record(record, MODEL)


def _qwen(campaign: dict) -> list[dict]:
    return [run for run in campaign["runs"] if run["family"] == "qwen"]


def _current(campaign: dict) -> list[dict]:
    return [run for run in _qwen(campaign) if run["current"]]


# --------------------------------------------------------------------------
# Reading a local run record


def test_local_record_becomes_a_qwen_opencode_run() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()

    run = run_from_local_record(record, MODEL)

    assert run["family"] == "qwen"
    assert run["client"] == "OpenCode"
    assert run["model"] == MODEL
    assert run["effort"] == "low"
    assert run["sourceRunId"] == record["run_id"]
    assert run["recordedAt"] == "2026-12-06T23:37:54Z"


def test_local_record_keeps_its_checks_time_tokens_and_review() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record(failed=("R2",), review_category="ready-invalid-journal")

    run = run_from_local_record(record, MODEL)

    assert run["status"] == "completed"
    assert run["review"] == "ready-invalid-journal"
    assert run["checks"] == {
        "H1": "passed",
        "H2": "passed",
        "R1": "passed",
        "R2": "failed",
    }
    assert run["activeSeconds"] == 479.056
    assert run["freshTokens"] == 218571
    assert run["freshTokensLowerBound"] is False


def test_local_record_reports_no_quota_and_no_cost() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    run = run_from_local_record(_record(), MODEL)

    assert run["quota"] == {"fiveHourPp": None, "weeklyPp": None}
    assert run["usd"] == {"amount": None, "source": None}


def test_local_record_carries_notes() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    run = run_from_local_record(_record(), MODEL, notes=["Thinking closed."])

    assert run["notes"] == ["Thinking closed."]


def test_local_record_from_an_unknown_client_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    with pytest.raises(ValueError, match="Aider"):
        run_from_local_record(_record(client="Aider"), MODEL)


def test_local_record_with_an_unknown_review_category_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    with pytest.raises(ValueError, match="review"):
        run_from_local_record(_record(review_category="looked-fine"), MODEL)


def test_local_record_without_a_review_category_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    with pytest.raises(ValueError, match="review"):
        run_from_local_record(_record(review_category=None), MODEL)


def test_local_record_that_did_not_complete_needs_an_explicit_outcome() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record(status="agent-incomplete", review_category=None)

    with pytest.raises(ValueError, match="agent-incomplete"):
        run_from_local_record(record, MODEL)

    run = run_from_local_record(record, MODEL, status="timed-out", review="none")
    assert (run["status"], run["review"]) == ("timed-out", "none")


def test_local_record_without_a_token_count_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()
    del record["fresh_tokens"]

    with pytest.raises(ValueError, match="fresh_tokens"):
        run_from_local_record(record, MODEL)


def test_local_record_needs_a_display_model_name() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    with pytest.raises(ValueError, match="model-name"):
        run_from_local_record(_record(), "  ")


@pytest.mark.parametrize("field", ["fresh_tokens", "active_seconds", "grade"])
def test_local_record_still_in_progress_is_rejected_even_with_an_outcome(
    field: str,
) -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record(status="started", review_category=None)
    record[field] = None

    with pytest.raises(ValueError, match=field):
        run_from_local_record(record, MODEL, status="timed-out", review="none")


def test_local_record_still_in_progress_is_not_told_to_pass_an_outcome() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record(status="started", review_category=None)
    record["grade"] = None
    record["active_seconds"] = None
    record["fresh_tokens"] = None

    with pytest.raises(ValueError, match="in progress") as raised:
        run_from_local_record(record, MODEL)

    assert "--status" not in str(raised.value)


def test_local_record_with_an_unreadable_start_time_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()
    record["started_at"] = "yesterday"

    with pytest.raises(ValueError, match="started_at"):
        run_from_local_record(record, MODEL)


def test_local_record_with_a_start_time_without_an_offset_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()
    record["started_at"] = "2026-12-07T00:58:32"

    with pytest.raises(ValueError, match="started_at"):
        run_from_local_record(record, MODEL)


def test_local_record_converts_a_start_time_from_another_offset_to_utc() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()
    record["started_at"] = "2026-12-07T08:58:32.5+08:00"

    run = run_from_local_record(record, MODEL)

    assert run["recordedAt"] == "2026-12-07T00:58:32Z"


def test_local_record_whose_grading_failed_is_rejected() -> None:
    from scripts.import_benchmark_run import run_from_local_record

    record = _record()
    record["grade"]["status"] = "error"

    with pytest.raises(ValueError, match="grade"):
        run_from_local_record(record, MODEL)


# --------------------------------------------------------------------------
# Repeat attempts


def test_first_attempt_of_a_new_configuration_is_the_board_row() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    updated = add_repeat_attempt(_board(), _local(_record()), TODAY)

    assert [(run["attempt"], run["current"]) for run in _qwen(updated)] == [
        ("repeat", True)
    ]
    assert updated["board"]["updatedAt"] == "2026-12-07"


def test_repeat_turns_a_single_run_into_a_repeat_study() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt, add_run

    board = add_run(_board(), _local(_record("20261206T233753Z")), TODAY)
    assert _qwen(board)[0]["attempt"] == "single"

    updated = add_repeat_attempt(
        board, _local(_record("20261207T014100Z", failed=("R1",))), TODAY
    )

    assert [run["attempt"] for run in _qwen(updated)] == ["repeat", "repeat"]
    assert len(_current(updated)) == 1


def test_repeat_with_a_lower_composite_leaves_the_board_row() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    first = _local(_record("20261206T233753Z"))
    board = add_repeat_attempt(_board(), first, TODAY)

    updated = add_repeat_attempt(
        board, _local(_record("20261207T014100Z", failed=("R1", "R2"))), TODAY
    )

    assert [run["sourceRunId"] for run in _current(updated)] == [first["sourceRunId"]]


def test_repeat_with_a_higher_composite_becomes_the_board_row() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    board = add_repeat_attempt(
        _board(), _local(_record("20261206T233753Z", failed=("R1", "R2"))), TODAY
    )
    better = _local(_record("20261207T014100Z"))

    updated = add_repeat_attempt(board, better, TODAY)

    assert [run["sourceRunId"] for run in _current(updated)] == [better["sourceRunId"]]


def test_an_older_better_repeat_can_be_added_after_a_newer_one() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    board = add_repeat_attempt(
        _board(), _local(_record("20261207T014100Z", failed=("R1",))), TODAY
    )
    older = _local(_record("20261206T233753Z"))

    updated = add_repeat_attempt(board, older, TODAY)

    assert [run["sourceRunId"] for run in _current(updated)] == [older["sourceRunId"]]


def test_repeats_of_one_effort_leave_other_efforts_alone() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt, add_run

    board = add_run(_board(), _local(_record("20261206T220000Z", effort="high")), TODAY)

    updated = add_repeat_attempt(board, _local(_record("20261206T233753Z")), TODAY)

    by_effort = {run["effort"]: run for run in _qwen(updated)}
    assert by_effort["high"]["attempt"] == "single"
    assert by_effort["high"]["current"] is True
    assert by_effort["low"]["attempt"] == "repeat"


def test_repeat_gives_the_attempt_a_board_id() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    updated = add_repeat_attempt(_board(), _local(_record()), TODAY)

    assert _qwen(updated)[0]["id"] == "local-q-low-20261206t233753z"


def test_repeat_does_not_change_the_board_it_was_given() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    board = _board()
    before = copy.deepcopy(board)

    add_repeat_attempt(board, _local(_record()), TODAY)

    assert board == before


def test_repeat_of_a_record_already_on_the_board_is_rejected() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    board = add_repeat_attempt(_board(), _local(_record()), TODAY)

    with pytest.raises(ValueError, match="already on the board"):
        add_repeat_attempt(board, _local(_record()), TODAY)


def test_repeat_on_a_configuration_with_a_replaced_run_is_rejected() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt, add_run

    board = add_run(_board(), _local(_record("20261206T233753Z")), TODAY)
    board = add_run(board, _local(_record("20261207T014100Z")), TODAY)
    assert sorted(run["attempt"] for run in _qwen(board)) == ["rerun", "single"]

    with pytest.raises(ValueError, match="rerun"):
        add_repeat_attempt(board, _local(_record("20261207T030000Z")), TODAY)


def test_plain_import_onto_a_repeat_study_asks_for_the_repeat_flag() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt, add_run

    board = add_repeat_attempt(_board(), _local(_record("20261206T233753Z")), TODAY)

    with pytest.raises(ValueError, match="--repeat"):
        add_run(board, _local(_record("20261207T014100Z")), TODAY)


def test_repeat_removes_the_configuration_from_the_not_run_list() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    board = _board()
    board["notRun"] = [
        {
            "family": "qwen",
            "model": MODEL,
            "efforts": ["low", "high"],
            "reason": "Not run yet.",
        }
    ]

    updated = add_repeat_attempt(board, _local(_record()), TODAY)

    assert updated["notRun"][0]["efforts"] == ["high"]


def test_repeat_rejects_a_model_name_that_differs_only_in_spelling() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt, run_from_local_record

    board = add_repeat_attempt(_board(), _local(_record()), TODAY)
    respelled = run_from_local_record(_record("20261207T014100Z"), "local q")

    with pytest.raises(ValueError, match="spelling"):
        add_repeat_attempt(board, respelled, TODAY)


def test_repeat_rejects_a_run_the_board_cannot_hold() -> None:
    from scripts.import_benchmark_run import add_repeat_attempt

    run = _local(_record())
    del run["checks"]["R2"]

    with pytest.raises(ValueError):
        add_repeat_attempt(_board(), run, TODAY)


# --------------------------------------------------------------------------
# Importing from a run folder


def _site(tmp_path: Path) -> tuple[Path, Path, Path]:
    website = tmp_path / "website"
    (website / "data").mkdir(parents=True)
    (website / "benchmarks").mkdir()
    snapshot = website / "data" / SNAPSHOT_NAME
    snapshot.write_text(json.dumps(_board(), indent=2) + "\n", encoding="utf-8")
    page = website / "benchmarks" / "index.html"
    page.write_text(f"<main>{START}\n<p>old</p>\n{END}</main>\n", encoding="utf-8")
    return website, snapshot, page


def _run_folder(tmp_path: Path, record: dict, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
    return folder


def test_import_local_run_updates_the_snapshot_and_the_page(tmp_path: Path) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run
    from scripts.render_benchmarks_page import render_benchmarks_html

    website, snapshot, page = _site(tmp_path)
    folder = _run_folder(tmp_path, _record(), "low")

    updated = import_local_benchmark_run(website, folder, MODEL, TODAY)
    stored = json.loads(snapshot.read_text(encoding="utf-8"))
    block = page.read_text(encoding="utf-8").split(START, 1)[1].split(END, 1)[0]

    assert stored == updated
    assert _qwen(stored)[0]["attempt"] == "single"
    assert block.strip() == render_benchmarks_html(stored).strip()
    assert MODEL in block


def test_import_local_repeats_show_the_best_attempt_on_the_page(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, page = _site(tmp_path)
    original = _run_folder(tmp_path, _record("20261206T233753Z"), "low")
    repeat = _run_folder(
        tmp_path, _record("20261207T014100Z", failed=("R1",)), "repeat-01"
    )

    import_local_benchmark_run(website, original, MODEL, TODAY)
    import_local_benchmark_run(website, repeat, MODEL, TODAY, repeat=True)
    stored = json.loads(snapshot.read_text(encoding="utf-8"))

    assert [run["attempt"] for run in _qwen(stored)] == ["repeat", "repeat"]
    assert _current(stored)[0]["recordedAt"] == "2026-12-06T23:37:54Z"
    assert "best of 2 attempts" in page.read_text(encoding="utf-8")


def test_import_local_second_attempt_without_the_repeat_flag_is_rejected(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    first = _run_folder(tmp_path, _record("20261206T233753Z"), "low")
    second = _run_folder(tmp_path, _record("20261207T014100Z"), "repeat-01")
    import_local_benchmark_run(website, first, MODEL, TODAY)
    before = snapshot.read_bytes()

    with pytest.raises(ValueError, match="--repeat"):
        import_local_benchmark_run(website, second, MODEL, TODAY)

    assert snapshot.read_bytes() == before


def test_import_local_run_passes_notes_and_an_explicit_outcome(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    record = _record(status="agent-incomplete", review_category=None)
    folder = _run_folder(tmp_path, record, "stopped")

    import_local_benchmark_run(
        website,
        folder,
        MODEL,
        TODAY,
        notes=["Stopped at the limit."],
        status="timed-out",
        review="none",
    )
    stored = json.loads(snapshot.read_text(encoding="utf-8"))

    assert _qwen(stored)[0]["status"] == "timed-out"
    assert _qwen(stored)[0]["notes"] == ["Stopped at the limit."]


def test_import_local_run_leaves_files_untouched_on_a_bad_record(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, page = _site(tmp_path)
    before = (snapshot.read_bytes(), page.read_bytes())
    folder = _run_folder(tmp_path, _record(review_category="looked-fine"), "bad")

    with pytest.raises(ValueError):
        import_local_benchmark_run(website, folder, MODEL, TODAY)

    assert (snapshot.read_bytes(), page.read_bytes()) == before


def test_import_local_run_restores_the_snapshot_when_the_page_cannot_render(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, page = _site(tmp_path)
    page.write_text("<main>no markers</main>\n", encoding="utf-8")
    before = snapshot.read_bytes()
    folder = _run_folder(tmp_path, _record(), "low")

    with pytest.raises(ValueError):
        import_local_benchmark_run(website, folder, MODEL, TODAY)

    assert snapshot.read_bytes() == before


def test_import_local_run_without_a_run_record_is_rejected(tmp_path: Path) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    before = snapshot.read_bytes()
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(FileNotFoundError):
        import_local_benchmark_run(website, empty, MODEL, TODAY)

    assert snapshot.read_bytes() == before


@pytest.mark.parametrize(
    ("field", "value"),
    [("baseline_commit", "1" * 40), ("timeout_seconds", 7200)],
)
def test_import_local_run_rejects_a_record_from_a_different_protocol(
    tmp_path: Path, field: str, value: object
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    before = snapshot.read_bytes()
    record = _record()
    record[field] = value
    folder = _run_folder(tmp_path, record, "other")

    with pytest.raises(ValueError, match=field):
        import_local_benchmark_run(website, folder, MODEL, TODAY)

    assert snapshot.read_bytes() == before


def test_import_local_run_rejects_a_run_file_that_is_not_a_record(
    tmp_path: Path,
) -> None:
    from scripts.import_benchmark_run import import_local_benchmark_run

    website, snapshot, _page = _site(tmp_path)
    before = snapshot.read_bytes()
    folder = tmp_path / "list"
    folder.mkdir()
    (folder / "run.json").write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="run record"):
        import_local_benchmark_run(website, folder, MODEL, TODAY)

    assert snapshot.read_bytes() == before


def test_importer_help_lists_the_local_record_flags() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "import_benchmark_run.py"

    completed = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert completed.returncode == 0, completed.stderr
    assert "--local-record" in completed.stdout
    assert "--repeat" in completed.stdout
