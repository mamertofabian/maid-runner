"""Weekly overall ranks as seen by a visitor to the current benchmark podium."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from scripts.render_benchmarks_page import (
    render_benchmarks_html,
    validate_benchmark_campaign,
)

SITE = Path(__file__).resolve().parents[1] / "website"
BASELINE = "Before weekly reruns"
FIRST = "2026-12-09"
SECOND = "2026-12-16"


def _campaign():
    board = json.loads((SITE / "data/benchmarks-support-triage.json").read_text())
    template = next(r for r in board["runs"] if r["id"] == "claude-opus-medium")

    def recording(identifier, family, effort, seconds, when, **changes):
        return dict(
            template,
            **{
                "id": identifier,
                "sourceRunId": "source-" + identifier,
                "family": family,
                "client": {"gpt": "Codex CLI", "qwen": "OpenCode"}[family],
                "model": family.upper(),
                "effort": effort,
                "activeSeconds": seconds,
                "recordedAt": when,
                "current": True,
                **changes,
            },
        )

    first_day = "2026-12-02T09:00:00Z"
    # All other scoring inputs match. Shorter completed attempts rank higher.
    board["runs"] = [
        recording("original", "gpt", "high", 300, first_day, current=False),
        recording("steady", "gpt", "medium", 150, first_day),
        recording("tied", "gpt", "low", 150, first_day),
        recording("local-best", "qwen", "low", 100, first_day, attempt="repeat"),
        recording(
            "local-last",
            "qwen",
            "low",
            350,
            "2026-12-03T10:00:00Z",
            attempt="repeat",
            current=False,
        ),
        recording(
            "timeout",
            "gpt",
            "high",
            3600,
            FIRST + "T11:00:00Z",
            status="timed-out",
            current=False,
            attempt="rerun",
        ),
        recording("winner", "gpt", "high", 50, SECOND + "T11:00:00Z", attempt="rerun"),
    ]
    board.update(
        weeklyRounds=[
            {"date": SECOND, "runIds": ["winner"]},
            {"date": FIRST, "runIds": ["timeout"]},
        ],
        localRuntimes=[],
        notRun=[],
        publishedComparison=[],
    )
    board["board"]["updatedAt"] = SECOND
    validate_benchmark_campaign(board)
    return board


def test_positions_include_the_full_board_repeat_studies_ties_and_unranked_weeks():
    from scripts.render_benchmarks_page import podium_rank_history

    assert podium_rank_history(_campaign()) == {
        "winner": [(BASELINE, 4), (FIRST, None), (SECOND, 1)],
        "local-best": [(BASELINE, 1), (FIRST, 1), (SECOND, 2)],
        "steady": [(BASELINE, 2), (FIRST, 2), (SECOND, 3)],
    }


def test_same_second_ordinary_attempts_keep_the_known_board_representative():
    from scripts.render_benchmarks_page import podium_rank_history

    board = _campaign()
    steady = next(run for run in board["runs"] if run["id"] == "steady")
    board["runs"].append(
        dict(
            steady,
            id="also-steady",
            sourceRunId="also-steady",
            status="timed-out",
            current=False,
        )
    )
    validate_benchmark_campaign(board)

    assert podium_rank_history(board)["steady"] == [
        (BASELINE, 2),
        (FIRST, 2),
        (SECOND, 3),
    ]


def test_an_off_cycle_entrant_and_improved_repeat_preserve_the_weekly_positions():
    from scripts.render_benchmarks_page import podium_rank_history

    board = _campaign()
    by_id = {r["id"]: r for r in board["runs"]}
    by_id["local-best"]["current"] = False
    later = "2026-12-16T12:00:00Z"  # Same day, after the edition's last recording.
    board["runs"].extend(
        [
            dict(
                by_id["local-best"],
                id="local-new",
                sourceRunId="local-new",
                activeSeconds=40,
                recordedAt=later,
                current=True,
            ),
            dict(
                by_id["steady"],
                id="entrant",
                sourceRunId="entrant",
                effort="max",
                activeSeconds=35,
                recordedAt=later,
            ),
        ]
    )
    validate_benchmark_campaign(board)

    assert podium_rank_history(board) == {
        "entrant": [(BASELINE, None), (FIRST, None), (SECOND, None), ("Current", 1)],
        "local-new": [(BASELINE, 1), (FIRST, 1), (SECOND, 2), ("Current", 2)],
        "winner": [(BASELINE, 4), (FIRST, None), (SECOND, 1), ("Current", 3)],
    }


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as chromium:
            yield chromium


def test_podium_shows_the_change_and_exposes_weekly_gaps_without_javascript(browser):
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        cards = page.locator(".bench-podium-card")
        assert cards.locator("figure").count() == 3
        winner = cards.nth(0).locator("figure")
        assert "Unranked" in winner.inner_text() and "#1" in winner.inner_text()
        winner.locator("summary").click()
        entries = winner.get_by_role("listitem").all_inner_texts()
        assert len(entries) == 3 and BASELINE in entries[0] and "#4" in entries[0]
        assert "Unranked" in entries[1] and "#1" in entries[2]
        assert winner.locator("time").evaluate_all(
            "(dates) => dates.map(date => date.dateTime)"
        ) == [FIRST, SECOND]

        # The local study stays first, then drops to second. Rank #1 is higher.
        local = cards.nth(1).locator("figure")
        assert "#1" in local.inner_text() and "#2" in local.inner_text()
        centers = local.locator("svg circle").evaluate_all(
            "(dots) => dots.map(dot => [dot.cx.baseVal.value, dot.cy.baseVal.value])"
        )
        assert len(centers) == 3
        assert centers[0][0] < centers[1][0] < centers[2][0]
        assert centers[0][1] == centers[1][1] < centers[2][1]
        assert winner.locator("svg circle").count() == 2
        # With only two ranks separated by a missing week, neither is connected.
        assert not _joins_first_two_points(winner)
        assert _joins_first_two_points(local)
    finally:
        page.close()


def _joins_first_two_points(chart):
    return chart.locator("svg").evaluate(
        """svg => {
          const [a, b] = svg.querySelectorAll('circle');
          const between = t => new DOMPoint(
            a.cx.baseVal.value * (1-t) + b.cx.baseVal.value * t,
            a.cy.baseVal.value * (1-t) + b.cy.baseVal.value * t
          );
          const strokes = [...svg.querySelectorAll('line, polyline, path')];
          return [0.25, 0.5, 0.75].every(t =>
            strokes.some(stroke => stroke.isPointInStroke(between(t)))
          );
        }"""
    )


def test_pre_weekly_snapshot_keeps_its_podium_without_a_history(browser):
    from scripts.render_benchmarks_page import podium_rank_history

    board = _campaign()
    del board["weeklyRounds"]
    assert podium_rank_history(board) == {}
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(board))
        cards = page.locator(".bench-podium-card")
        assert cards.count() == 3 and cards.locator("figure").count() == 0
    finally:
        page.close()


def test_generated_page_shows_each_current_position_on_a_phone(browser):
    page = browser.new_page(
        java_script_enabled=False, viewport={"width": 320, "height": 800}
    )
    try:
        page.route("**/*", lambda route: route.abort())
        page.route(
            "https://board.test/benchmarks/",
            lambda route: route.fulfill(
                path=SITE / "benchmarks/index.html", content_type="text/html"
            ),
        )
        page.route(
            "https://board.test/styles.css",
            lambda route: route.fulfill(
                path=SITE / "styles.css", content_type="text/css"
            ),
        )
        page.goto("https://board.test/benchmarks/")
        cards = page.locator(".bench-podium-card")
        assert cards.count() == 3
        for rank, card in enumerate(cards.all(), 1):
            chart = card.locator("figure")
            assert chart.count() == 1 and chart.is_visible()
            assert chart.locator("p strong").inner_text() == f"#{rank}"
            box = chart.locator("svg").bounding_box()
            assert box and box["width"] > 0 and box["height"] > 0
            assert 0 <= box["x"] and box["x"] + box["width"] <= 320
    finally:
        page.close()
