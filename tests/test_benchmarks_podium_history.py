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
    # This fixture reconstructs a campaign published under the historical best-repeat rule.
    board["board"].pop("latestRepeatFrom", None)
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


def test_previous_spot_holders_come_from_the_entire_preceding_board(browser):
    from scripts.render_benchmarks_page import composite_score

    board = _campaign()
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(board))
        cards = page.locator(".bench-podium-card")
        by_id = {r["id"]: r for r in board["runs"]}
        for rank, (key, holder) in enumerate(
            (
                ("local-best", "QWEN · Low"),
                ("steady", "GPT · Medium"),
                ("tied", "GPT · Low"),
            ),
            1,
        ):
            comparison = cards.nth(rank - 1).locator(".bench-rank-comparison")
            assert comparison.count() == 1
            value = comparison.inner_text()
            assert f"Previous #{rank}" in value and holder in value
            assert comparison.locator("time").get_attribute("datetime") == FIRST
            assert f"{composite_score(by_id[key], board):.2f}/100" in value
    finally:
        page.close()


@pytest.mark.parametrize("day, expected_weeks", [("2026-12-23", 2), ("2026-12-30", 0)])
def test_retained_spot_counts_consecutive_weekly_editions_and_ignores_off_cycle_updates(
    browser, day, expected_weeks
):
    board = _campaign()
    by_id = {r["id"]: r for r in board["runs"]}
    by_id["tied"]["current"] = False
    by_id["winner"]["current"] = False
    board["runs"].extend(
        [
            dict(
                by_id["tied"],
                id="weekly-low",
                sourceRunId="weekly-low",
                recordedAt=day + "T10:00:00Z",
                current=True,
                attempt="rerun",
            ),
            dict(
                by_id["winner"],
                id="off-cycle",
                sourceRunId="off-cycle",
                recordedAt=day + "T12:00:00Z",
                activeSeconds=55,
                current=True,
                attempt="rerun",
            ),
        ]
    )
    board["weeklyRounds"].append({"date": day, "runIds": ["weekly-low"]})
    board["board"]["updatedAt"] = day
    validate_benchmark_campaign(board)
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(board))
        card = page.locator('.bench-podium-card[data-rank="1"]')
        assert "Previous #1" not in card.inner_text()
        if expected_weeks:
            assert f"#1 for {expected_weeks} weeks" in card.inner_text()
        else:
            assert "weeks" not in card.inner_text()
    finally:
        page.close()


def test_leader_arriving_after_the_round_replaces_the_latest_editions_winner(browser):
    board = _campaign()
    winner = next(r for r in board["runs"] if r["id"] == "winner")
    board["runs"].append(
        dict(
            winner,
            model="New model",
            id="entrant",
            sourceRunId="entrant",
            recordedAt=SECOND + "T12:00:00Z",
            activeSeconds=10,
            attempt="single",
        )
    )
    validate_benchmark_campaign(board)
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(board))
        previous = page.locator(
            '.bench-podium-card[data-rank="1"] .bench-rank-comparison'
        )
        assert previous.count() == 1
        assert (
            "Previous #1" in previous.inner_text()
            and "GPT · High" in previous.inner_text()
        )
        assert previous.locator("time").get_attribute("datetime") == SECOND
    finally:
        page.close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as chromium:
            yield chromium


def test_mini_chart_hover_and_keyboard_show_the_run_behind_each_rank(browser):
    board = _campaign()
    page = browser.new_page()
    try:
        page.set_content(render_benchmarks_html(board))
        page.add_style_tag(path=SITE / "styles.css")
        page.add_script_tag(path=SITE / "script.js")
        chart = page.locator('[data-run-id="winner"].bench-podium-card figure')
        plot = chart.locator("svg")
        plot.scroll_into_view_if_needed()
        box = plot.bounding_box()
        page.mouse.move(box["x"] + 0.12 * box["width"], box["y"] + box["height"] / 2)
        tip = page.get_by_role("tooltip")
        assert tip.is_visible()
        baseline = tip.inner_text()
        assert "GPT · High" in baseline and BASELINE in baseline and "#4" in baseline
        assert "5m 00s" in baseline  # Original recording, before the rerun.
        page.mouse.move(box["x"] + 0.5 * box["width"], box["y"] + box["height"] / 2)
        assert "Unranked" in tip.inner_text() and "Dec 9, 2026" in tip.inner_text()
        assert "Composite" not in tip.inner_text()
        page.mouse.move(box["x"] + 0.9 * box["width"], box["y"] + box["height"] / 2)
        latest = tip.inner_text()
        assert "Dec 16, 2026" in latest and "#1" in latest and "0m 50s" in latest
        assert tip.locator(".bench-tooltip-lead-label").inner_text() == "composite /100"
        assert "Hidden checks" in latest
        page.mouse.move(0, 0)
        assert not tip.is_visible()
        page.keyboard.press("Tab")
        points = plot.locator('[tabindex="0"]')
        points.last.focus()
        assert tip.is_visible() and "#1" in tip.inner_text()
        page.keyboard.press("Escape")
        assert not tip.is_visible()
    finally:
        page.close()


def test_rank_point_uses_the_existing_chart_target_and_the_scored_runs_tooltip(browser):
    from scripts.render_benchmarks_page import composite_score

    board = _campaign()
    records = {run["id"]: run for run in board["runs"]}
    page = browser.new_page()
    try:
        page.set_content(render_benchmarks_html(board))
        page.add_script_tag(path=SITE / "script.js")
        chart = page.locator('.bench-podium-card[data-run-id="winner"] svg')
        # Any point must be discoverable by the deployed charts' delegated handler.
        targets = chart.locator("[data-tip]")
        assert targets.count() == 3
        assert targets.evaluate_all(
            """marks => marks.every(mark => mark.closest('.bench-chart[data-chart]'))"""
        )
        criteria_run = page.locator(
            '[data-chart="criteria"] .bench-run-toggle[data-run-id="winner"]'
        )
        criteria_run.hover()
        tip = page.get_by_role("tooltip")
        expected = dict(
            zip(
                tip.locator("dt").all_text_contents(),
                tip.locator("dd").all_text_contents(),
            )
        )

        for target, key, rank in (
            (targets.first, "original", "#4"),
            (targets.last, "winner", "#1"),
        ):
            target.hover()
            assert tip.locator(".bench-tooltip-title").inner_text() == "GPT · High"
            assert tip.locator(".bench-tooltip-subtitle").inner_text() == "Codex CLI"
            assert (
                tip.locator(".bench-tooltip-lead-value").inner_text()
                == f"{composite_score(records[key], board):.2f}"
            )
            assert (
                tip.locator(".bench-tooltip-lead-label").inner_text()
                == "composite /100"
            )
            rows = dict(
                zip(
                    tip.locator("dt").all_text_contents(),
                    tip.locator("dd").all_text_contents(),
                )
            )
            assert rows["Overall rank"] == rank
            if key == "winner":
                assert expected.items() <= rows.items()
    finally:
        page.close()


def test_mini_chart_tap_switches_points_and_tapping_elsewhere_dismisses(browser):
    page = browser.new_page(has_touch=True, viewport={"width": 375, "height": 812})
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        page.add_style_tag(path=SITE / "styles.css")
        page.add_script_tag(path=SITE / "script.js")
        card = page.locator('[data-run-id="winner"].bench-podium-card')
        targets = card.locator('svg [tabindex="0"]')
        assert targets.count() == 3
        targets.first.tap()
        tip = page.get_by_role("tooltip")
        assert tip.is_visible() and "#4" in tip.inner_text()
        targets.last.tap()
        assert tip.is_visible() and "#1" in tip.inner_text()
        card.locator("h3").tap()
        assert not tip.is_visible()
    finally:
        page.close()


def test_tab_moves_the_tooltip_off_a_hovered_checkpoint(browser):
    page = browser.new_page()
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        page.add_script_tag(path=SITE / "script.js")
        points = page.locator('.bench-podium-card svg [tabindex="0"]')
        assert points.count() == 3
        page.keyboard.press("Tab")
        points.first.focus()
        points.first.hover()
        tip = page.get_by_role("tooltip")
        assert BASELINE in tip.inner_text()
        page.keyboard.press("Tab")
        assert points.nth(1).evaluate("e => e === document.activeElement")
        assert FIRST in points.nth(1).get_attribute("aria-label")
        assert "Dec 9, 2026" in tip.inner_text()
        assert points.nth(1).get_attribute("aria-describedby") == tip.get_attribute(
            "id"
        )
    finally:
        page.close()


def test_unranked_checkpoint_describes_the_timeout_even_if_an_earlier_run_was_reported(
    browser,
):
    board = _campaign()
    by_id = {r["id"]: r for r in board["runs"]}
    by_id["timeout"]["client"] = "Historical client"
    by_id["tied"]["current"] = False
    board["runs"].extend(
        [
            dict(
                by_id["original"],
                id="reported",
                sourceRunId="reported",
                recordedAt="2026-12-08T10:00:00Z",
                attempt="rerun",
            ),
            dict(
                by_id["tied"],
                id="later-low",
                sourceRunId="later-low",
                recordedAt=FIRST + "T13:00:00Z",
                attempt="rerun",
            ),
            dict(
                by_id["tied"],
                id="next-low",
                sourceRunId="next-low",
                recordedAt="2026-12-10T13:00:00Z",
                current=True,
                attempt="rerun",
            ),
        ]
    )
    board["weeklyRounds"][1]["runIds"] = ["reported", "later-low"]
    board["weeklyRounds"].append({"date": "2026-12-10", "runIds": ["next-low"]})
    validate_benchmark_campaign(board)
    page = browser.new_page()
    try:
        page.set_content(render_benchmarks_html(board))
        page.add_script_tag(path=SITE / "script.js")
        points = page.locator(
            '[data-run-id="winner"].bench-podium-card svg [tabindex="0"]'
        )
        assert points.count() == 4
        for index, membership in ((1, "Yes"), (2, "No")):
            points.nth(index).hover()
            tip = page.get_by_role("tooltip")
            rows = dict(
                zip(
                    tip.locator("dt").all_text_contents(),
                    tip.locator("dd").all_text_contents(),
                )
            )
            assert tip.locator(".bench-tooltip-lead-value").inner_text() == "Unranked"
            assert (
                tip.locator(".bench-tooltip-subtitle").inner_text()
                == "Historical client"
            )
            assert rows["Weekly rerun"] == membership
            assert rows["Recorded"] == "Dec 9, 2026" and rows["Outcome"] == "Timed out"
            assert "Composite" not in rows
    finally:
        page.close()


@pytest.mark.parametrize("width,height", [(568, 320), (667, 375)])
def test_rank_tooltip_metrics_fit_on_a_landscape_phone(browser, width, height):
    page = browser.new_page(
        has_touch=True,
        reduced_motion="reduce",
        viewport={"width": width, "height": height},
    )
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        page.add_style_tag(path=SITE / "styles.css")
        page.add_script_tag(path=SITE / "script.js")
        targets = page.locator(
            '.bench-podium-card[data-run-id="winner"] svg [data-tip]'
        )
        assert targets.count() == 3
        targets.last.tap()
        tip = page.get_by_role("tooltip")
        assert tip.is_visible()
        box = tip.locator(".bench-tooltip-row").last.bounding_box()
        assert box["y"] + box["height"] <= height
    finally:
        page.close()


def test_pinned_tooltip_can_scroll_when_a_large_font_exceeds_viewport(browser):
    page = browser.new_page(
        has_touch=True, reduced_motion="reduce", viewport={"width": 568, "height": 320}
    )
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        page.add_style_tag(path=SITE / "styles.css")
        page.add_style_tag(content=".bench-tooltip { font-size: 26px; }")
        page.add_script_tag(path=SITE / "script.js")
        points = page.locator('.bench-podium-card[data-run-id="winner"] svg [data-tip]')
        assert points.count() == 3
        points.last.tap()
        tip = page.get_by_role("tooltip")
        assert tip.is_visible()
        assert tip.evaluate("el => el.scrollHeight > el.clientHeight")
        tip.hover()
        page.mouse.wheel(0, 1000)
        page.wait_for_function(
            "document.querySelector('#bench-tooltip').scrollTop > 0", timeout=2000
        )
        assert tip.is_visible()
        last = tip.locator(".bench-tooltip-row").last.bounding_box()
        assert last["y"] + last["height"] <= 320
    finally:
        page.close()


def test_podium_shows_the_change_and_exposes_weekly_gaps_without_javascript(browser):
    board = _campaign()
    steady = next(run for run in board["runs"] if run["id"] == "steady")
    steady["current"] = False
    board["runs"].append(
        dict(
            steady,
            id="steady-new",
            sourceRunId="steady-new",
            recordedAt=SECOND + "T11:01:00Z",
            activeSeconds=149,
            current=True,
            attempt="rerun",
        )
    )
    board["weeklyRounds"][0]["runIds"].append("steady-new")
    validate_benchmark_campaign(board)
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(board))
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

        # Medium was rerun. Its overall position stays second, then drops to third.
        medium = cards.nth(2).locator("figure")
        assert "#2" in medium.inner_text() and "#3" in medium.inner_text()
        centers = medium.locator("svg circle").evaluate_all(
            "(dots) => dots.map(dot => [dot.cx.baseVal.value, dot.cy.baseVal.value])"
        )
        assert len(centers) == 3
        assert centers[0][0] < centers[1][0] < centers[2][0]
        assert centers[0][1] == centers[1][1] < centers[2][1]
        assert winner.locator("svg circle").count() == 2
        # With only two ranks separated by a missing week, neither is connected.
        assert not _joins_first_two_points(winner)
        assert _joins_first_two_points(medium)
    finally:
        page.close()


def test_skipped_configurations_show_only_current_rank_even_when_other_results_move_them(
    browser,
):
    page = browser.new_page(java_script_enabled=False)
    try:
        page.set_content(render_benchmarks_html(_campaign()))
        for run_id, rank in (("local-best", 2), ("steady", 3)):
            card = page.locator(f'.bench-podium-card[data-run-id="{run_id}"]')
            history = card.locator("figure")
            assert history.locator("p strong").inner_text() == f"#{rank}"
            assert "No rerun this week" in history.inner_text()
            assert history.inner_text().count("#") == 1
            assert history.locator("svg, details").count() == 0
        assert page.locator('[data-run-id="winner"].bench-podium-card svg').count() == 1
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
    board = json.loads((SITE / "data/benchmarks-support-triage.json").read_text())
    latest = max(board["weeklyRounds"], key=lambda week: week["date"])
    runs = {run["id"]: run for run in board["runs"]}
    participants = {
        (runs[run_id]["family"], runs[run_id]["model"], runs[run_id]["effort"])
        for run_id in latest["runIds"]
    }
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
            run = runs[card.get_attribute("data-run-id")]
            if (run["family"], run["model"], run["effort"]) not in participants:
                assert "No rerun this week" in chart.inner_text()
                assert chart.locator("svg, details").count() == 0
                continue
            box = chart.locator("svg").bounding_box()
            assert box and box["width"] > 0 and box["height"] > 0
            assert 0 <= box["x"] and box["x"] + box["width"] <= 320
    finally:
        page.close()
