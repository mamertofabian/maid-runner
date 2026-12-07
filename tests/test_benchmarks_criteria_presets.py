"""Behavioral tests for the presets on the criteria chart of /benchmarks/.

The chart "Every completed run across the scoring criteria" draws one line
per completed run. Presets above it show a short selection instead: the
fastest runs, the cheapest, the best of one model family, and so on. Every
preset except "All runs" draws only from runs that pass the quality bar (the
low median of hidden checks passed among current completed runs) and holds at
most five runs. These tests drive the selection with small synthetic boards,
read the rendered buttons back through an HTML parser, then check the
published page in a headless browser.
"""

import contextlib
import functools
import http.server
import json
import threading
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
PAGE = WEBSITE / "benchmarks" / "index.html"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
CHECK_IDS = ("H1", "H2", "R1", "R2")
CLIENTS = {"claude": "Claude Code", "gemini": "Antigravity CLI", "gpt": "Codex CLI"}


def _run(
    run_id: str,
    family: str,
    *,
    failed: tuple[str, ...] = (),
    status: str = "completed",
    review: str = "ready",
    current: bool = True,
    effort: str = "high",
    model: str | None = None,
    seconds: float = 600.0,
    tokens: int = 100000,
) -> dict:
    return {
        "id": run_id,
        "family": family,
        "client": CLIENTS[family],
        "model": model or f"Model {run_id}",
        "effort": effort,
        "attempt": "single",
        "current": current,
        "recordedAt": "2026-11-28T10:00:00Z",
        "status": status,
        "review": review,
        "checks": {
            check: ("failed" if check in failed else "passed") for check in CHECK_IDS
        },
        "activeSeconds": seconds,
        "freshTokens": tokens,
        "freshTokensLowerBound": False,
        "quota": {"fiveHourPp": 10, "weeklyPp": 1},
        "usd": {"amount": None, "source": None},
        "notes": [],
        "sourceRunId": f"source-{run_id}",
    }


def _campaign(runs: list[dict]) -> dict:
    return {
        "semantics": {
            "source": "Synthetic snapshot for preset tests.",
            "refresh": "Not refreshed.",
            "freshTokens": "Lead-agent uncached input plus output.",
            "quota": "Meters differ by provider.",
            "usd": "A missing amount is shown as not reported.",
        },
        "board": {
            "id": "synthetic",
            "title": "Synthetic",
            "updatedAt": "2026-12-03",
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


def _board() -> dict:
    """Nine current completed runs passing 4, 4, 3, 3, 3, 3, 3, 2, 1 of 4
    hidden checks, so the quality bar is 3 and seven runs qualify. The two
    runs below the bar are the fastest and cheapest on the board. A quota
    stop and a replaced run must never be selected."""
    return _campaign(
        [
            _run("a", "claude", seconds=1000.0, tokens=300000),
            _run("b", "gpt", seconds=2000.0, tokens=100000),
            _run("c", "gemini", failed=("R1",), seconds=500.0, tokens=200000),
            _run("d", "claude", failed=("R1",), seconds=400.0, tokens=150000),
            _run("e", "gpt", failed=("R1",), seconds=900.0, tokens=90000),
            _run("f", "gemini", failed=("R2",), seconds=800.0, tokens=250000),
            _run("g", "claude", failed=("R1",), seconds=700.0, tokens=120000),
            _run("h", "claude", failed=("R1", "R2"), seconds=100.0, tokens=10000),
            _run("i", "gpt", failed=("H2", "R1", "R2"), seconds=50.0, tokens=5000),
            _run(
                "stopped",
                "gpt",
                status="quota-exhausted",
                seconds=10.0,
                tokens=1000,
                effort="max",
            ),
            # An earlier run of the same configuration as "a".
            _run(
                "replaced",
                "claude",
                current=False,
                model="Model a",
                seconds=20.0,
                tokens=2000,
            ),
        ]
    )


def _presets(campaign: dict) -> dict[str, dict]:
    from scripts.render_benchmarks_page import criteria_presets

    return {preset["id"]: preset for preset in criteria_presets(campaign)}


# --------------------------------------------------------------------------
# Quality bar


def test_quality_bar_is_the_low_median_of_completed_check_totals() -> None:
    from scripts.render_benchmarks_page import preset_quality_bar

    bar = preset_quality_bar(_board())

    assert bar == 3


def test_quality_bar_takes_the_lower_middle_value_for_an_even_count() -> None:
    from scripts.render_benchmarks_page import preset_quality_bar

    campaign = _campaign(
        [
            _run("four", "claude"),
            _run("three", "gpt", failed=("R1",)),
        ]
    )

    bar = preset_quality_bar(campaign)

    assert bar == 3


def test_quality_bar_ignores_incomplete_and_replaced_runs() -> None:
    from scripts.render_benchmarks_page import preset_quality_bar

    campaign = _campaign(
        [
            _run("two", "claude", failed=("R1", "R2")),
            _run("stopped", "gpt", status="timed-out", effort="max"),
            _run("replaced", "gemini", current=False),
        ]
    )

    bar = preset_quality_bar(campaign)

    assert bar == 2


def test_quality_bar_is_zero_when_no_run_completed() -> None:
    from scripts.render_benchmarks_page import preset_quality_bar

    campaign = _campaign([_run("stopped", "gpt", status="timed-out")])

    bar = preset_quality_bar(campaign)

    assert bar == 0


# --------------------------------------------------------------------------
# Preset selection


def test_presets_are_listed_in_display_order() -> None:
    from scripts.render_benchmarks_page import criteria_presets

    ids = [preset["id"] for preset in criteria_presets(_board())]

    assert ids == [
        "all",
        "top-checks",
        "top-composite",
        "fastest",
        "cheapest",
        "top-claude",
        "top-gemini",
        "top-gpt",
        "one-per-family",
    ]


def test_all_runs_preset_holds_every_completed_run_in_page_order() -> None:
    from scripts.render_benchmarks_page import order_completed_runs

    campaign = _board()

    preset = _presets(campaign)["all"]

    assert preset["label"] == "All runs"
    assert preset["runIds"] == [run["id"] for run in order_completed_runs(campaign)]
    assert len(preset["runIds"]) == 9


def test_top_checks_preset_takes_the_first_five_runs_of_the_page_order() -> None:
    preset = _presets(_board())["top-checks"]

    # Checks passed, then review credit, then active time.
    assert preset["runIds"] == ["a", "b", "d", "c", "g"]


def test_top_composite_preset_takes_the_highest_composites_above_the_bar() -> None:
    preset = _presets(_board())["top-composite"]

    # Differs from the page order: "g" and "e" pass "c" on time and tokens.
    assert preset["runIds"] == ["a", "b", "d", "g", "e"]


def test_fastest_preset_takes_the_quickest_runs_above_the_bar() -> None:
    preset = _presets(_board())["fastest"]

    # "h" (100s) and "i" (50s) are quicker but below the quality bar.
    assert preset["label"] == "Fastest"
    assert preset["runIds"] == ["d", "c", "g", "f", "e"]


def test_cheapest_preset_takes_the_fewest_token_runs_above_the_bar() -> None:
    preset = _presets(_board())["cheapest"]

    # "h" (10K tokens) and "i" (5K) are cheaper but below the quality bar.
    assert preset["label"] == "Cheapest"
    assert preset["runIds"] == ["e", "b", "g", "d", "c"]


def test_presets_keep_the_page_order_for_runs_equal_on_the_measure() -> None:
    # Page order is checks, then review credit, then active time: "ready"
    # outranks "late" on review credit although both took 600s and 100K tokens.
    campaign = _campaign(
        [
            _run("late", "gpt", review="fixed-after-final-review"),
            _run("ready", "claude"),
            _run("slow", "gemini", seconds=900.0, tokens=200000),
        ]
    )

    presets = _presets(campaign)

    assert presets["fastest"]["runIds"] == ["ready", "late", "slow"]
    assert presets["cheapest"]["runIds"] == ["ready", "late", "slow"]


def test_family_presets_hold_only_that_family_above_the_bar() -> None:
    presets = _presets(_board())

    selected = {
        key: presets[key]["runIds"] for key in ("top-claude", "top-gemini", "top-gpt")
    }

    # "h" (claude) and "i" (gpt) are below the quality bar.
    assert selected == {
        "top-claude": ["a", "d", "g"],
        "top-gemini": ["c", "f"],
        "top-gpt": ["b", "e"],
    }
    assert presets["top-gpt"]["label"] == "Top GPT"


def test_one_per_family_preset_holds_the_first_qualifying_run_of_each_family() -> None:
    preset = _presets(_board())["one-per-family"]

    assert preset["runIds"] == ["a", "b", "c"]


def test_no_preset_but_all_runs_holds_more_than_five_runs() -> None:
    campaign = _campaign(
        [
            _run(f"r{index}", "claude", seconds=100.0 + index, tokens=1000 + index)
            for index in range(8)
        ]
    )

    sizes = {
        key: len(preset["runIds"])
        for key, preset in _presets(campaign).items()
        if key != "all"
    }

    assert sizes["fastest"] == 5
    assert max(sizes.values()) == 5


def test_presets_never_select_incomplete_or_replaced_runs() -> None:
    selected = {
        run_id for preset in _presets(_board()).values() for run_id in preset["runIds"]
    }

    assert selected == set("abcdefghi")


def test_family_preset_is_left_out_when_the_family_has_no_qualifying_run() -> None:
    campaign = _campaign(
        [
            _run("a", "claude"),
            _run("b", "claude", seconds=700.0),
            _run("c", "gpt", failed=("H1", "R1", "R2")),
        ]
    )

    presets = _presets(campaign)

    # No gemini run at all; the only gpt run is below the bar of 4.
    assert "top-claude" in presets
    assert "top-gemini" not in presets
    assert "top-gpt" not in presets


def test_no_presets_when_no_run_completed() -> None:
    from scripts.render_benchmarks_page import criteria_presets

    campaign = _campaign([_run("stopped", "gpt", status="timed-out")])

    presets = criteria_presets(campaign)

    assert presets == []


# --------------------------------------------------------------------------
# Rendered markup


class _PresetMarkup(HTMLParser):
    """Collects the preset buttons and the preset note of each chart."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chart: str | None = None
        self.buttons: list[dict] = []
        self.notes: list[str] = []
        self.groups: list[dict] = []
        self._button: dict | None = None
        self._note_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "figure":
            self.chart = values.get("data-chart")
        if "bench-presets" in classes:
            self.groups.append({"chart": self.chart, **values})
        if tag == "button" and "bench-preset" in classes:
            self._button = {
                "chart": self.chart,
                "id": values.get("data-preset"),
                "runIds": json.loads(values.get("data-preset-runs") or "null"),
                "disabled": "disabled" in values,
                "type": values.get("type"),
                "label": "",
            }
        if self._note_depth:
            self._note_depth += 1
        elif "bench-presets-note" in classes:
            self._note_depth = 1
            self.notes.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "figure":
            self.chart = None
        if tag == "button" and self._button is not None:
            self.buttons.append(self._button)
            self._button = None
        if self._note_depth:
            self._note_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._button["label"] += data
        if self._note_depth:
            self.notes[-1] += data


def _markup(html: str) -> _PresetMarkup:
    parser = _PresetMarkup()
    parser.feed(html)
    parser.close()
    return parser


def test_render_puts_a_button_for_each_preset_on_the_criteria_chart() -> None:
    from scripts.render_benchmarks_page import criteria_presets, render_benchmarks_html

    campaign = _board()

    markup = _markup(render_benchmarks_html(campaign))

    assert [
        {key: button[key] for key in ("id", "label", "runIds")}
        for button in markup.buttons
    ] == criteria_presets(campaign)
    assert {button["chart"] for button in markup.buttons} == {"criteria"}
    assert {button["type"] for button in markup.buttons} == {"button"}


def test_render_presets_are_disabled_until_the_script_enables_them() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    markup = _markup(render_benchmarks_html(_board()))

    assert markup.buttons
    assert all(button["disabled"] for button in markup.buttons)


def test_render_groups_presets_under_an_accessible_name() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    markup = _markup(render_benchmarks_html(_board()))

    assert len(markup.groups) == 1
    group = markup.groups[0]
    assert group["chart"] == "criteria"
    assert group.get("role") == "group"
    assert "preset" in (group.get("aria-label") or "").lower()


def test_render_states_the_quality_bar_and_the_run_limit() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    markup = _markup(render_benchmarks_html(_board()))

    assert len(markup.notes) == 1
    note = " ".join(markup.notes[0].split())
    assert "at least 3 of 4 hidden checks" in note
    assert "5 runs" in note
    assert "tokens" in note


def test_render_has_no_presets_when_no_run_completed() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign([_run("stopped", "gpt", status="timed-out")])

    markup = _markup(render_benchmarks_html(campaign))

    assert markup.buttons == []
    assert markup.groups == []


def test_render_escapes_run_ids_in_preset_buttons() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    run_id = 'x"><script>alert(1)</script>'
    campaign = _campaign([_run(run_id, "claude")])

    html = render_benchmarks_html(campaign)
    markup = _markup(html)

    assert "<script>alert(1)</script>" not in html
    assert markup.buttons[0]["runIds"] == [run_id]


def test_published_page_presets_match_the_snapshot() -> None:
    from scripts.render_benchmarks_page import criteria_presets, preset_quality_bar

    campaign = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    markup = _markup(PAGE.read_text(encoding="utf-8"))

    published = [
        {key: button[key] for key in ("id", "label", "runIds")}
        for button in markup.buttons
    ]
    assert published == criteria_presets(campaign)
    assert len(published) >= 2
    assert f"at least {preset_quality_bar(campaign)} of " in " ".join(
        markup.notes[0].split()
    )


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


_DESKTOP = {"viewport": {"width": 1440, "height": 900}}

_STATE = """
() => {
  const chart = document.querySelector('[data-chart="criteria"]');
  const visible = (mark) => mark.getClientRects().length > 0
    && getComputedStyle(mark).visibility !== 'hidden';
  const pressed = (selector, key) => Object.fromEntries(
    [...chart.querySelectorAll(selector)].map(
      (button) => [button.dataset[key], button.getAttribute('aria-pressed')],
    ),
  );
  return {
    lines: [...chart.querySelectorAll('.bench-line')].filter(visible)
      .map((mark) => mark.dataset.runId).sort(),
    runs: pressed('.bench-run-toggle', 'runId'),
    presets: pressed('.bench-preset', 'preset'),
  };
}
"""


def _published_presets() -> dict[str, dict]:
    return _presets(json.loads(SNAPSHOT.read_text(encoding="utf-8")))


def _preset_button(page, preset_id: str):
    return page.locator(
        f'[data-chart="criteria"] .bench-preset[data-preset="{preset_id}"]'
    )


def test_page_opens_with_all_runs_pressed_and_every_line_shown() -> None:
    presets = _published_presets()

    with _benchmarks_page(**_DESKTOP) as page:
        state = page.evaluate(_STATE)
        enabled = _preset_button(page, "fastest").is_enabled()

    assert enabled
    assert state["lines"] == sorted(presets["all"]["runIds"])
    assert state["presets"]["all"] == "true"
    assert state["presets"]["fastest"] == "false"


def test_clicking_a_preset_shows_only_its_runs_and_updates_run_labels() -> None:
    presets = _published_presets()
    fastest = set(presets["fastest"]["runIds"])

    with _benchmarks_page(**_DESKTOP) as page:
        _preset_button(page, "fastest").click()
        state = page.evaluate(_STATE)

    assert len(fastest) == 5
    assert state["lines"] == sorted(fastest)
    assert {
        run_id for run_id, value in state["runs"].items() if value == "true"
    } == fastest
    assert {
        run_id for run_id, value in state["runs"].items() if value == "false"
    } == set(presets["all"]["runIds"]) - fastest
    assert state["presets"]["fastest"] == "true"
    assert state["presets"]["all"] == "false"


def test_clicking_another_preset_replaces_the_selection() -> None:
    presets = _published_presets()

    with _benchmarks_page(**_DESKTOP) as page:
        _preset_button(page, "fastest").click()
        _preset_button(page, "top-claude").click()
        state = page.evaluate(_STATE)

    assert state["lines"] == sorted(presets["top-claude"]["runIds"])
    assert state["presets"]["top-claude"] == "true"
    assert state["presets"]["fastest"] == "false"


def test_all_runs_preset_restores_every_line() -> None:
    presets = _published_presets()

    with _benchmarks_page(**_DESKTOP) as page:
        _preset_button(page, "cheapest").click()
        _preset_button(page, "all").click()
        state = page.evaluate(_STATE)

    assert state["lines"] == sorted(presets["all"]["runIds"])
    assert set(state["runs"].values()) == {"true"}
    assert state["presets"]["all"] == "true"
    assert state["presets"]["cheapest"] == "false"


def test_hiding_a_run_by_hand_after_a_preset_unpresses_the_preset() -> None:
    presets = _published_presets()
    fastest = presets["fastest"]["runIds"]

    with _benchmarks_page(**_DESKTOP) as page:
        _preset_button(page, "fastest").click()
        page.locator(
            f'[data-chart="criteria"] .bench-run-toggle[data-run-id="{fastest[0]}"]'
        ).click()
        state = page.evaluate(_STATE)

    assert state["lines"] == sorted(fastest[1:])
    assert set(state["presets"].values()) == {"false"}


def test_presets_wrap_inside_the_page_on_narrow_screens() -> None:
    boxes = {}
    for width in (320, 390, 820):
        with _benchmarks_page(viewport={"width": width, "height": 900}) as page:
            boxes[width] = page.evaluate(
                """() => ({
                  viewport: document.documentElement.clientWidth,
                  scrollWidth: document.documentElement.scrollWidth,
                  presets: [...document.querySelectorAll('.bench-preset')].map(
                    (button) => {
                      const box = button.getBoundingClientRect();
                      return { left: box.left, right: box.right, width: box.width };
                    },
                  ),
                })"""
            )

    for width, result in boxes.items():
        assert result["presets"], width
        assert result["scrollWidth"] <= result["viewport"], width
        for box in result["presets"]:
            assert box["width"] > 0, width
            assert box["left"] >= 0, width
            assert box["right"] <= result["viewport"] + 0.5, width


def test_presets_are_not_shown_without_javascript() -> None:
    with _benchmarks_page(java_script_enabled=False, **_DESKTOP) as page:
        shown = page.evaluate(
            """() => [...document.querySelectorAll(
                 '.bench-presets, .bench-preset, .bench-presets-note'
               )].filter((element) => element.getClientRects().length > 0).length"""
        )
        present = page.locator(".bench-preset").count()

    assert present > 0
    assert shown == 0


def test_show_all_appears_after_a_preset_and_restores_all_runs() -> None:
    presets = _published_presets()

    with _benchmarks_page(**_DESKTOP) as page:
        show_all = page.locator('[data-chart="criteria"] .bench-show-all')
        before = show_all.is_visible()
        _preset_button(page, "fastest").click()
        after_preset = show_all.is_visible()
        show_all.click()
        state = page.evaluate(_STATE)
        after_show_all = show_all.is_visible()

    assert (before, after_preset, after_show_all) == (False, True, False)
    assert state["lines"] == sorted(presets["all"]["runIds"])
    assert state["presets"]["all"] == "true"
    assert state["presets"]["fastest"] == "false"


_LINE_START = """
(runId) => {
  const path = document.querySelector(
    `[data-chart="criteria"] .bench-hit[data-run-id="${runId}"]`
  );
  const start = path.getPointAtLength(0);
  let screen = new DOMPoint(start.x, start.y).matrixTransform(path.getScreenCTM());
  if (screen.y < 0 || screen.y > window.innerHeight - 10) {
    window.scrollBy({ top: screen.y - window.innerHeight / 2, behavior: 'instant' });
    screen = new DOMPoint(start.x, start.y).matrixTransform(path.getScreenCTM());
  }
  return [screen.x + 3, screen.y + 3];
}
"""

_TOOLTIP_SHOWN = """() => {
  const tip = document.querySelector('.bench-tooltip');
  return !!tip && !tip.hidden;
}"""


def test_preset_click_keeps_a_pinned_tooltip_of_its_own_chart() -> None:
    presets = _published_presets()
    # The first run of the page order is drawn on top, so a click on its
    # line start pins that run. It is also the first run of "top-checks".
    leader = presets["all"]["runIds"][0]

    with _benchmarks_page(**_DESKTOP) as page:
        page.locator('[data-chart="criteria"]').scroll_into_view_if_needed()
        point = page.evaluate(_LINE_START, leader)
        page.mouse.click(*point)
        page.mouse.move(5, 5)
        pinned = page.evaluate(_TOOLTIP_SHOWN)
        _preset_button(page, "top-checks").click()
        page.mouse.move(5, 5)
        after_preset = page.evaluate(_TOOLTIP_SHOWN)

    assert presets["top-checks"]["runIds"][0] == leader
    assert pinned is True
    assert after_preset is True


def test_preset_click_releases_a_tooltip_pinned_in_another_chart() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        dot = page.locator('[data-chart="time"] .bench-dot').last
        dot.scroll_into_view_if_needed()
        dot.click()
        page.mouse.move(5, 5)
        pinned = page.evaluate(_TOOLTIP_SHOWN)
        _preset_button(page, "top-checks").click()
        page.mouse.move(5, 5)
        after_preset = page.evaluate(_TOOLTIP_SHOWN)

    assert pinned is True
    assert after_preset is False


def test_readme_says_the_presets_are_generated_from_the_quality_bar() -> None:
    docs = " ".join((WEBSITE / "README.md").read_text(encoding="utf-8").split())

    assert "presets" in docs.lower()
    assert "median" in docs.lower()
