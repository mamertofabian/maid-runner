"""Publication and historical selection for the December 10 local reruns."""

import json
import subprocess
from datetime import date
from pathlib import Path

import jsonschema
import pytest

from scripts.import_benchmark_run import add_repeat_attempt, add_run
from scripts.render_agent_surfaces import (
    agent_benchmarks_schema,
    build_agent_benchmarks,
)
from scripts.render_benchmarks_page import (
    composite_score,
    hidden_check_totals,
    podium_rank_history,
    render_benchmarks_html,
    validate_benchmark_campaign,
    weekly_rounds,
)

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "website"
DAY = date(2026, 12, 10)
LOW = "qwen4-35b-a3b-low-20261210t020831z"
XHIGH = "qwen4-35b-a3b-xhigh-20261210t031203z"
OLD_LOW = "qwen4-35b-a3b-low-20261206t233753z"
OLD_XHIGH = "qwen4-35b-a3b-xhigh-20261207t050330z"


def snapshot():
    return json.loads((SITE / "data/benchmarks-support-triage.json").read_text())


def small_board():
    board = snapshot()
    first = next(run for run in board["runs"] if run["id"] == OLD_LOW)
    board.update(
        runs=[dict(first, current=True)],
        weeklyRounds=[],
        publishedComparison=[],
        notRun=[],
    )
    board["board"].update(latestRepeatFrom=DAY.isoformat(), updatedAt=DAY.isoformat())
    return board


def add(board, stamp, status="completed"):
    run = dict(
        board["runs"][0],
        sourceRunId=f"source__{stamp}",
        recordedAt=stamp,
        checks={cid: "failed" for cid in board["runs"][0]["checks"]},
        status=status,
    )
    return add_repeat_attempt(board, run, DAY)


@pytest.mark.parametrize("status", ["completed", "timed-out"])
def test_latest_attempt_survives_a_backfill_even_if_worse_or_unscored(status):
    board = add(small_board(), "2026-12-10T02:00:00Z", status)
    board = add(board, "2026-12-08T00:00:00Z")
    validate_benchmark_campaign(board)
    (current,) = [r for r in board["runs"] if r["current"]]
    assert current["recordedAt"] == "2026-12-10T02:00:00Z"
    doc = build_agent_benchmarks(board)
    (row,) = doc["runs"]
    assert row["id"] == current["id"]
    assert row["attempts"]["selection"] == "latest"
    assert row["attempts"]["count"] == 3
    assert row["attempts"]["composite_max"] == 90.11
    assert (row["composite_score"] is None) == (status == "timed-out")
    jsonschema.validate(doc, agent_benchmarks_schema())
    for r in board["runs"]:
        r["current"] = r["id"] == OLD_LOW
    with pytest.raises(ValueError, match="(?i)(latest|newest|older|stale)"):
        validate_benchmark_campaign(board)


def test_this_weeks_qwen_scores_match_the_two_recordings():
    board = snapshot()
    validate_benchmark_campaign(board)
    (edition,) = [w for w in weekly_rounds(board) if w["date"] == "2026-12-09"]
    local = edition["families"]["qwen"]
    assert not local["next"]
    assert len(local["comparisons"]) == 2
    recordings = {
        LOW: (OLD_LOW, 90.11, 65.28, (5, 4), 1337.916, 1032356),
        XHIGH: (OLD_XHIGH, 80.79, 71.12, (6, 3), 1476.234, 1033281),
    }
    assert {p["run"]["id"] for p in local["comparisons"]} == set(recordings)
    for pair in local["comparisons"]:
        prior, run = pair["previous"], pair["run"]
        assert run["sourceRunId"].endswith(run["id"].rsplit("-", 1)[1].upper())
        assert run["review"] == "ready-invalid-journal"
        missed = {cid for cid, verdict in run["checks"].items() if verdict == "failed"}
        assert (
            missed
            == {
                LOW: {"H2", "H3", "R1", "R2", "R3", "R5"},
                XHIGH: {"H2", "R1", "R2", "R3", "R4", "R5"},
            }[run["id"]]
        )
        assert run["recordedAt"].startswith("2026-12-10")
        assert (
            prior["id"],
            round(composite_score(prior, board), 2),
            round(composite_score(run, board), 2),
            hidden_check_totals(run, board["checks"]),
            run["activeSeconds"],
            run["freshTokens"],
        ) == recordings[run["id"]]
    assert len(edition["assessment"]["runs"]) == 11
    for family in ("claude", "gemini", "gpt"):
        assert len(edition["families"][family]["next"]) == 3
    html = render_benchmarks_html(board)
    week = html.split('data-section="weekly"', 1)[1].split("</section>", 1)[0]
    assert 'data-table="weekly-qwen"' in week and "Dec 10, 2026" in week
    for expected in ("65.28", "71.12", "−24.83", "−9.67"):
        assert expected in week


def test_published_board_and_recommendations_use_latest_across_efforts():
    board = snapshot()
    doc = build_agent_benchmarks(board)
    rows = {r["effort"]: r for r in doc["runs"] if r["family"] == "qwen"}
    scores_on_dec_10 = {"off": 73.01, "low": 65.28, "high": 68.32, "xhigh": 71.12}
    published_ids = {r["id"] for r in december_publication()["runs"]}
    for effort, score in scores_on_dec_10.items():
        actual = sorted(
            (
                r
                for r in board["runs"]
                if r["family"] == "qwen" and r["effort"] == effort
            ),
            key=lambda r: r["recordedAt"],
        )
        latest_on_dec_10 = next(r for r in reversed(actual) if r["id"] in published_ids)
        assert round(composite_score(latest_on_dec_10, board), 2) == score
        assert rows[effort]["id"] == actual[-1]["id"]
    assert rows["low"]["attempts"]["composite_max"] >= 90.11
    assert rows["low"]["attempts"]["count"] >= 7
    assert doc == json.loads((SITE / "agents/benchmarks.json").read_text())
    output = subprocess.run(
        ["node", str(ROOT / "tests/support/agent_tools_harness.cjs")],
        cwd=ROOT,
        input=json.dumps(
            {
                "benchmarks": doc,
                "calls": [
                    {
                        "name": "recommend_benchmark_config",
                        "input": {"family": "qwen", "priority": "speed"},
                    }
                ],
            }
        ),
        text=True,
        check=True,
        capture_output=True,
    )
    result = json.loads(output.stdout)["results"][0]["result"]
    fastest = min(
        (r for r in rows.values() if r["completed"]), key=lambda r: r["active_seconds"]
    )
    assert result["recommendation"]["id"] == fastest["id"]
    if fastest["attempts"]:
        assert "latest" in result["reason"].lower()


def test_prior_podium_keeps_the_as_published_local_winner_after_the_cutover():
    board = small_board()
    local = board["runs"][0]
    cloud = next(r for r in snapshot()["runs"] if r["id"] == "gpt-6-2-astra-xhigh")
    board["runs"].extend(
        [
            dict(
                local,
                current=False,
                id="weak",
                sourceRunId="weak",
                recordedAt="2026-12-07T12:00:00Z",
                checks={cid: "failed" for cid in local["checks"]},
            ),
            dict(cloud, current=False),
            dict(
                cloud,
                current=True,
                id="cloud-rerun",
                sourceRunId="cloud-rerun",
                attempt="rerun",
                recordedAt="2026-12-09T02:00:00Z",
            ),
        ]
    )
    board["weeklyRounds"] = [{"date": "2026-12-09", "runIds": ["cloud-rerun"]}]
    board = add(board, "2026-12-10T02:00:00Z")
    (current,) = [r for r in board["runs"] if r["family"] == "qwen" and r["current"]]
    positions = dict(podium_rank_history(board)[current["id"]])
    assert positions["2026-12-09"] == 1
    assert positions["Current"] == 2


def test_a_later_local_run_cannot_be_reported_beyond_the_edition_cutoff():
    board = snapshot()
    edition = next(w for w in board["weeklyRounds"] if w["date"] == "2026-12-09")
    edition["through"] = "2026-12-09"
    with pytest.raises(ValueError, match="(?i)(weekly|after|cutoff)"):
        validate_benchmark_campaign(board)


def test_next_local_edition_compares_the_previous_scored_attempt_and_preserves_the_archive():
    board = december_publication()
    board["runs"] = [
        r
        for r in board["runs"]
        if r["family"] == "qwen"
        and r["effort"] in {"low", "xhigh"}
        and r["recordedAt"][:10] <= DAY.isoformat()
    ]
    for run in board["runs"]:
        run["current"] = run["id"] in {LOW, XHIGH}
    transition = next(w for w in board["weeklyRounds"] if w["date"] == "2026-12-09")
    board.update(
        weeklyRounds=[{**transition, "runIds": [LOW, XHIGH]}],
        publishedComparison=[],
        notRun=[],
    )
    board["weeklyRounds"][0].pop("assessment", None)
    board["board"].update(updatedAt=DAY.isoformat(), latestRepeatFrom=DAY.isoformat())
    template = next(r for r in board["runs"] if r["id"] == LOW)
    for day, status in [(16, "timed-out"), (17, "completed")]:
        recorded = date(2026, 12, day)
        run = dict(
            template,
            recordedAt=f"{recorded}T02:00:00Z",
            sourceRunId=f"future-local__{day}",
            status=status,
        )
        board = add_repeat_attempt(board, run, recorded)
        board["weeklyRounds"].append(
            {"date": recorded.isoformat(), "runIds": [board["runs"][-1]["id"]]}
        )
    weeks = {w["date"]: w["families"]["qwen"] for w in weekly_rounds(board)}
    assert weeks["2026-12-17"]["comparisons"][0]["previous"]["id"] == LOW
    assert weeks["2026-12-17"]["next"] == []
    archived = {
        p["run"]["id"]: p["previous"]["id"] for p in weeks["2026-12-09"]["comparisons"]
    }
    assert archived == {LOW: OLD_LOW, XHIGH: OLD_XHIGH}


def december_publication():
    board = snapshot()
    board["weeklyRounds"] = [
        w for w in board["weeklyRounds"] if w["date"] == "2026-12-09"
    ]
    # The importer appends immutable recordings. Recreate this edition up to its final member.
    last = next(i for i, run in enumerate(board["runs"]) if run["id"] == XHIGH)
    board["runs"] = board["runs"][: last + 1]
    latest = {
        (r["family"], r["model"], r["effort"]): r
        for r in sorted(board["runs"], key=lambda r: r["recordedAt"])
    }
    for run in board["runs"]:
        run["current"] = latest[run["family"], run["model"], run["effort"]] is run
    board["board"]["updatedAt"] = DAY.isoformat()
    return board


def test_extended_edition_preserves_the_december_9_podium_and_previous_holder():
    board = december_publication()
    sonnet = next(
        r
        for r in board["runs"]
        if r["model"] == "Claude Sonnet 5.5" and r["effort"] == "high" and r["current"]
    )
    positions = dict(podium_rank_history(board)[sonnet["id"]])
    assert positions["2026-12-09"] == 3 and positions["2026-12-10"] == 2
    html = render_benchmarks_html(board)
    card = html.split('<li class="bench-podium-card" data-rank="2"', 1)[1].split(
        '<li class="bench-podium-card"', 1
    )[0]
    assert (
        "Previous #2" in card and "Qwen4-35B-A3B · Low" in card and "90.11/100" in card
    )
    assert "Dec 9, 2026" in card


def test_higher_backfill_cannot_rewrite_the_recorded_weekly_reference():
    board = december_publication()
    original = next(r for r in board["runs"] if r["id"] == OLD_LOW)
    backfill = dict(
        original,
        sourceRunId="backfill__20261208T020000Z",
        recordedAt="2026-12-08T02:00:00Z",
        checks={c: "passed" for c in original["checks"]},
        review="ready",
        activeSeconds=1,
        freshTokens=1,
    )
    updated = add_repeat_attempt(board, backfill, DAY)
    report = weekly_rounds(updated)[0]
    pair = next(
        p for p in report["families"]["qwen"]["comparisons"] if p["run"]["id"] == LOW
    )
    assert pair["previous"]["id"] == OLD_LOW
    assert round(composite_score(pair["previous"], updated), 2) == 90.11
    assert report["assessment"] == board["weeklyRounds"][0]["assessment"]


def test_published_comparison_rejects_a_reference_to_another_effort():
    board = december_publication()
    board["weeklyRounds"][0]["previousRunIds"] = {LOW: OLD_XHIGH, XHIGH: OLD_XHIGH}
    with pytest.raises(ValueError, match="(?i)(weekly|previous|baseline|reference)"):
        validate_benchmark_campaign(board)


def test_december_sampler_settings_match_recorded_server_defaults_and_request_receipts():
    board = snapshot()
    (runtime,) = [rt for rt in board["localRuntimes"] if rt["family"] == "qwen"]
    sampling = {
        p["name"]: p
        for p in runtime["parameters"]
        if p["group"] == "Sampling (server default)"
    }
    for key, value in {
        "Temperature": "1.0",
        "Top-p": "0.95",
        "Top-k": "20",
        "Min-p": "0.0",
        "Repeat penalty": "1.0",
        "Presence penalty": "0.0",
    }.items():
        assert sampling[key]["value"].split()[0] == value
        assert sampling[key]["source"] == "run-record"
    assert "139 Low" in runtime["summary"] and "151 XHigh" in runtime["summary"]
    assert "no sampler overrides" in runtime["summary"]


@pytest.mark.parametrize("family", ["qwen", "gpt"])
@pytest.mark.parametrize("published", [DAY, date(2026, 12, 11)])
def test_late_publication_preserves_all_previously_published_rankings(
    family, published
):
    board = december_publication()
    previous = podium_rank_history(board)
    sonnet = next(r for r in board["runs"] if r["id"] == "claude-sonnet-high")
    template = next(
        r for r in board["runs"] if r["family"] == family and r["effort"] == "high"
    )
    backfill = dict(
        template,
        sourceRunId=f"backfill-{family}__20261208T050000Z",
        recordedAt="2026-12-08T05:00:00Z",
        activeSeconds=1,
        freshTokens=1,
        checks={cid: "passed" for cid in template["checks"]},
        review="ready",
        status="completed",
    )
    if family == "gpt":
        backfill["model"] = "New cloud model"
        updated = add_run(board, backfill, published)
    else:
        updated = add_repeat_attempt(board, backfill, published)
    archived = dict(podium_rank_history(updated)[sonnet["id"]])
    for day, rank in previous[sonnet["id"]]:
        assert archived[day] == rank
    old_round = weekly_rounds(board)[0]
    new_round = weekly_rounds(updated)[0]
    # The newest round's next lineups follow the current board, so a late cloud
    # entrant joins its own family's lineup; every other lineup is unchanged.
    for family_key, group in old_round["families"].items():
        lineup = [r["id"] for r in new_round["families"][family_key]["next"]]
        if family_key == family == "gpt":
            assert updated["runs"][-1]["id"] in lineup
        else:
            assert lineup == [r["id"] for r in group["next"]]


def test_runtime_provenance_legend_on_every_surface_supports_batch_specific_evidence():
    from scripts.render_agent_surfaces import render_benchmarks_markdown

    board = december_publication()
    for surface in (
        render_benchmarks_html(board),
        render_benchmarks_markdown(build_agent_benchmarks(board)),
        agent_benchmarks_schema()["properties"]["local_runtimes"]["description"],
        (SITE / "README.md").read_text(),
    ):
        prose = " ".join(surface.split()).lower()
        assert "evidence of each run" not in prose
        assert "batch" in prose and "run record" in prose


def test_transition_rejects_a_matching_reference_first_published_after_the_original_podium():
    board = december_publication()
    original = next(r for r in board["runs"] if r["id"] == OLD_LOW)
    late = dict(
        original,
        sourceRunId="late-baseline__20261208T050000Z",
        recordedAt="2026-12-08T05:00:00Z",
    )
    board = add_repeat_attempt(board, late, DAY)
    board["weeklyRounds"][0]["previousRunIds"][LOW] = board["runs"][-1]["id"]
    with pytest.raises(ValueError, match="(?i)(previous|baseline|reference)"):
        validate_benchmark_campaign(board)


def test_pre_weekly_board_includes_a_run_published_between_recordings():
    board = december_publication()
    run = dict(
        next(r for r in board["runs"] if r["family"] == "gpt"),
        model="Early publication",
        sourceRunId="prior__20261206T050000Z",
        recordedAt="2026-12-06T05:00:00Z",
        checks={c["id"]: "passed" for c in board["checks"]},
        activeSeconds=1,
        freshTokens=1,
        review="ready",
        status="completed",
    )
    updated = add_run(board, run, date(2026, 12, 8))
    points = dict(podium_rank_history(updated)[updated["runs"][-1]["id"]])
    assert points["Before reruns"] == 1
    assert points["2026-12-09"] == 1
