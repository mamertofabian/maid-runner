"""Behavioral tests for the top-runs cards on https://maidrunner.dev/benchmarks/.

The benchmarks page opens with three cards for the best current completed
runs by composite score: the leader on its own row, second and third side by
side below it. The cards are generated from the leaderboard snapshot, so a
newly imported run moves onto or off them when the page is re-rendered.
These tests drive the renderer with small synthetic boards and read the cards
back through an HTML parser, then check the published page and its layout in
a headless browser.
"""

import contextlib
import functools
import http.server
import json
import re
import threading
from html import unescape as html_unescape
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
PAGE = WEBSITE / "benchmarks" / "index.html"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
CHECK_IDS = ("H1", "H2", "R1", "R2")


def _run(
    run_id: str,
    family: str,
    model: str,
    effort: str,
    *,
    failed: tuple[str, ...] = (),
    status: str = "completed",
    review: str = "ready",
    attempt: str = "single",
    current: bool = True,
    recorded: str = "2026-11-28T10:00:00Z",
    seconds: float = 600.0,
    tokens: int = 100000,
    usd: float | None = 2.5,
) -> dict:
    client = {"claude": "Claude Code", "gemini": "Antigravity CLI", "gpt": "Codex CLI"}
    return {
        "id": run_id,
        "family": family,
        "client": client[family],
        "model": model,
        "effort": effort,
        "attempt": attempt,
        "current": current,
        "recordedAt": recorded,
        "status": status,
        "review": review,
        "checks": {
            check: ("failed" if check in failed else "passed") for check in CHECK_IDS
        },
        "activeSeconds": seconds,
        "freshTokens": tokens,
        "freshTokensLowerBound": False,
        "quota": {"fiveHourPp": 10, "weeklyPp": 1},
        "usd": {
            "amount": usd,
            "source": "claude-cli-list-cost" if usd is not None else None,
        },
        "notes": [],
        "sourceRunId": f"source-{run_id}",
    }


def _campaign(runs: list[dict]) -> dict:
    return {
        "semantics": {
            "source": "Synthetic snapshot for top-runs tests.",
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
    """Five current completed runs whose composite order differs from the
    page's run order (checks, then review, then time), plus runs that must
    never reach the cards."""
    return _campaign(
        [
            # Passes every check but is slow and token-heavy: first in the
            # page's run order, but below three faster runs by composite.
            _run(
                "slow",
                "gemini",
                "Model S",
                "max",
                review="none",
                seconds=3500.0,
                tokens=900000,
                usd=None,
            ),
            _run("lead", "claude", "Model L", "high", failed=("R1",), seconds=300.0),
            _run(
                "second",
                "gpt",
                "Model G",
                "xhigh",
                failed=("R1",),
                review="fixed-after-final-review",
                seconds=900.0,
                tokens=120000,
                usd=None,
            ),
            _run(
                "third",
                "claude",
                "Model L",
                "medium",
                failed=("R1",),
                review="ready-invalid-journal",
                seconds=1500.0,
                tokens=150000,
                usd=3.25,
            ),
            _run(
                "fourth",
                "gemini",
                "Model S",
                "high",
                failed=("H1", "R1"),
                seconds=600.0,
                tokens=100000,
            ),
            # A quota stop with a perfect score would top the composite; it
            # is not a completed run and stays off the cards.
            _run(
                "stopped",
                "gpt",
                "Model G",
                "max",
                status="quota-exhausted",
                review="none",
                seconds=10.0,
                tokens=1000,
            ),
            # Replaced by "lead": an earlier run of the same configuration.
            _run(
                "replaced",
                "claude",
                "Model L",
                "high",
                attempt="first",
                current=False,
                recorded="2026-11-27T10:00:00Z",
                seconds=100.0,
                tokens=1000,
            ),
        ]
    )


class _Cards(HTMLParser):
    """Read each top-runs card: its attributes, text, and detail pairs.

    Text inside a field (a dt, a dd, the score value, the model heading) is
    accumulated until the element that opened the field closes, so nested
    inline markup inside a value does not change what is read."""

    def __init__(self) -> None:
        super().__init__()
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._depth = 0
        self._field: str | None = None
        self._field_tag = ""
        self._field_depth = 0
        self._buffer: list[str] = []
        self._term = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "li" and "bench-podium-card" in classes:
            self._card = {"attrs": attributes, "text": [], "details": {}}
            self._depth = 1
            return
        if self._card is None:
            return
        if tag == "li":
            self._depth += 1
        if self._field is not None:
            if tag == self._field_tag:
                self._field_depth += 1
            return
        field = None
        if tag in ("dt", "dd"):
            field = tag
        elif "bench-podium-score-value" in classes:
            field = "score"
        elif "bench-podium-model" in classes:
            field = "title"
        if field is not None:
            self._field, self._field_tag, self._field_depth = field, tag, 1
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        if self._field is not None and tag == self._field_tag:
            self._field_depth -= 1
            if self._field_depth == 0:
                self._close_field()
        if tag == "li":
            self._depth -= 1
            if self._depth == 0:
                self._card["text"] = " ".join(" ".join(self._card["text"]).split())
                self.cards.append(self._card)
                self._card = None

    def _close_field(self) -> None:
        value = " ".join("".join(self._buffer).split())
        if self._field == "dt":
            self._term = value
        elif self._field == "dd":
            self._card["details"][self._term] = value
        else:
            self._card[self._field] = value
        self._field = None

    def handle_data(self, data: str) -> None:
        if self._card is None:
            return
        self._card["text"].append(data)
        if self._field is not None:
            self._buffer.append(data)


def _cards(markup: str) -> list[dict]:
    parser = _Cards()
    parser.feed(markup)
    parser.close()
    return parser.cards


def _section(markup: str) -> str:
    return markup.split('data-section="top-runs"', 1)[1].split("</section>", 1)[0]


def _visible(markup: str) -> str:
    return " ".join(html_unescape(re.sub(r"<[^>]+>", " ", markup)).split())


# --------------------------------------------------------------------------
# Ranking


def test_top_composite_runs_returns_highest_composites_first() -> None:
    from scripts.render_benchmarks_page import composite_score, top_composite_runs

    campaign = _board()

    top = top_composite_runs(campaign, 3)

    assert [run["id"] for run in top] == ["lead", "second", "third"]
    scores = [composite_score(run, campaign) for run in top]
    assert scores == sorted(scores, reverse=True)


def test_top_composite_runs_skips_incomplete_and_replaced_runs() -> None:
    from scripts.render_benchmarks_page import top_composite_runs

    ids = [run["id"] for run in top_composite_runs(_board(), 10)]

    assert ids == ["lead", "second", "third", "slow", "fourth"]
    assert "stopped" not in ids
    assert "replaced" not in ids


def test_top_composite_runs_keeps_run_order_for_equal_composites() -> None:
    from scripts.render_benchmarks_page import top_composite_runs

    # Identical results: equal composites. The page's run order then decides,
    # and for fully tied runs that is snapshot order.
    campaign = _campaign(
        [
            _run("first-listed", "gpt", "Model G", "high"),
            _run("second-listed", "claude", "Model L", "high"),
        ]
    )

    ids = [run["id"] for run in top_composite_runs(campaign, 3)]

    assert ids == ["first-listed", "second-listed"]


def test_top_composite_runs_returns_fewer_when_few_runs_completed() -> None:
    from scripts.render_benchmarks_page import top_composite_runs

    campaign = _campaign(
        [
            _run("only", "claude", "Model L", "high"),
            _run(
                "out",
                "gpt",
                "Model G",
                "high",
                status="timed-out",
                review="none",
            ),
        ]
    )

    assert [run["id"] for run in top_composite_runs(campaign, 3)] == ["only"]


# --------------------------------------------------------------------------
# Rendered cards


def test_render_places_top_runs_between_summary_and_charts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_board())

    top = html.index('data-section="top-runs"')
    assert html.index('data-section="summary"') < top
    assert top < html.index('data-chart="criteria"')


def test_render_top_runs_shows_three_ranked_cards_leader_first() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    cards = _cards(_section(render_benchmarks_html(_board())))

    assert [card["attrs"]["data-rank"] for card in cards] == ["1", "2", "3"]
    assert [card["attrs"]["data-run-id"] for card in cards] == [
        "lead",
        "second",
        "third",
    ]
    assert [card["attrs"]["data-family"] for card in cards] == [
        "claude",
        "gpt",
        "claude",
    ]
    assert cards[0]["text"].startswith("#1")
    assert "Top 3 by composite score" in _visible(
        _section(render_benchmarks_html(_board()))
    )


def test_render_top_runs_heading_and_cards_match_completed_count() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(
        [
            _run("one", "claude", "Model L", "high", seconds=300.0),
            _run("two", "gpt", "Model G", "high", failed=("R1",)),
            _run(
                "out",
                "gemini",
                "Model S",
                "high",
                status="timed-out",
                review="none",
            ),
        ]
    )

    section = _section(render_benchmarks_html(campaign))
    cards = _cards(section)

    assert [card["attrs"]["data-rank"] for card in cards] == ["1", "2"]
    assert [card["attrs"]["data-run-id"] for card in cards] == ["one", "two"]
    assert "Top 2 by composite score" in _visible(section)
    assert "Top 3" not in _visible(section)


def test_render_top_runs_card_shows_benchmark_details() -> None:
    from scripts.render_benchmarks_page import composite_score, render_benchmarks_html

    campaign = _board()
    third = next(run for run in campaign["runs"] if run["id"] == "third")

    card = _cards(_section(render_benchmarks_html(campaign)))[2]

    assert card["title"] == "Model L"
    assert "Medium" in card["text"]
    assert "Claude Code" in card["text"]
    assert card["score"] == f"{composite_score(third, campaign):.2f}"
    assert "/100" in card["text"]
    assert card["details"] == {
        "Hidden checks": "3/4",
        "Acceptance": "2/2",
        "Robustness": "1/2",
        "Missed checks": "R1",
        "Review": "Ready, invalid journal",
        "Active time": "25m 00s",
        "Fresh tokens": "150,000",
        "USD": "$3.25",
        "Recorded": "2026-11-28",
    }


def test_render_top_runs_card_shows_missing_usd_as_not_reported() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    card = _cards(_section(render_benchmarks_html(_board())))[1]

    assert card["details"]["USD"] == "not reported"
    assert card["details"]["Review"] == "Fixed after final review"
    assert card["details"]["Missed checks"] == "R1"


def test_render_top_runs_explains_composite_weights() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _board()
    campaign["scoring"]["weights"] = {
        "acceptance": 50,
        "robustness": 30,
        "review": 10,
        "duration": 6,
        "tokens": 4,
    }

    text = _visible(_section(render_benchmarks_html(campaign)))

    for phrase in (
        "Acceptance 50%",
        "Robustness 30%",
        "Subagent review 10%",
        "Active time 6%",
        "Lead-agent tokens 4%",
        "operator choice",
    ):
        assert phrase in text, phrase


def test_render_top_runs_says_so_when_no_run_completed() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign(
        [
            _run(
                "out",
                "gpt",
                "Model G",
                "high",
                status="timed-out",
                review="none",
            )
        ]
    )

    section = _section(render_benchmarks_html(campaign))

    assert _cards(section) == []
    assert "No run has completed the workflow yet" in _visible(section)


def test_render_top_runs_escapes_snapshot_text() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _board()
    campaign["runs"][2]["model"] = "Model <G> & Co"

    section = _section(render_benchmarks_html(campaign))

    assert "<G>" not in section
    assert _cards(section)[1]["title"] == "Model <G> & Co"


# --------------------------------------------------------------------------
# Published page


def test_published_page_shows_snapshot_top_three() -> None:
    from scripts.render_benchmarks_page import top_composite_runs

    campaign = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    page = PAGE.read_text(encoding="utf-8")

    cards = _cards(_section(page))

    assert [card["attrs"]["data-run-id"] for card in cards] == [
        run["id"] for run in top_composite_runs(campaign, 3)
    ]
    assert len(cards) == 3


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


_CARD_BOXES = """
() => {
  const cards = [...document.querySelectorAll(".bench-podium-card")].map((el) => {
    const box = el.getBoundingClientRect();
    return {
      rank: el.dataset.rank,
      top: box.top,
      bottom: box.bottom,
      left: box.left,
      right: box.right,
      width: box.width,
    };
  });
  return {
    viewport: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    cards,
  };
}
"""


def test_top_runs_layout_puts_leader_on_top_and_others_in_one_row() -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    results = {}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width in (280, 320, 390, 820, 1440):
                    context = browser.new_context(
                        viewport={"width": width, "height": 900}
                    )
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
                    results[width] = page.evaluate(_CARD_BOXES)
                    context.close()
            finally:
                browser.close()
    finally:
        with contextlib.suppress(Exception):
            server.shutdown()
        server.server_close()

    for width, result in results.items():
        first, second, third = result["cards"]
        assert [first["rank"], second["rank"], third["rank"]] == ["1", "2", "3"]
        # The leader sits alone above the other two.
        assert first["bottom"] <= second["top"] + 0.5, width
        assert first["bottom"] <= third["top"] + 0.5, width
        # Second and third share one row, second on the left.
        assert abs(second["top"] - third["top"]) <= 0.5, width
        assert second["right"] <= third["left"] + 0.5, width
        # The leader spans the row the other two share.
        assert abs(first["left"] - second["left"]) <= 0.5, width
        assert abs(first["right"] - third["right"]) <= 0.5, width
        assert result["scrollWidth"] <= result["viewport"], width
