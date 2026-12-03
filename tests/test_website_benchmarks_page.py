"""Published-page contract for https://maidrunner.dev/benchmarks/.

Checks that the committed page mirrors the committed campaign snapshot, uses
the site's shared shell, is linked from the homepage, is listed as an
indexable URL, and never forces horizontal page scrolling on phones.
"""

import functools
import html
import http.server
import json
import re
import threading
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
WEBSITE = ROOT / "website"
PAGE = WEBSITE / "benchmarks" / "index.html"
HOMEPAGE = WEBSITE / "index.html"
SNAPSHOT = WEBSITE / "data" / "benchmarks-support-triage.json"
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _snapshot() -> dict:
    return json.loads(_read(SNAPSHOT))


def _text(markup: str) -> str:
    """Visible text: tags stripped, entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


class _Links(HTMLParser):
    """Collect the attributes of every link inside the primary navigation."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str | None]] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "nav" and attributes.get("id") == "primary-navigation":
            self._depth = 1
        elif tag == "nav" and self._depth:
            self._depth += 1
        elif tag == "a" and self._depth:
            self.links.append(attributes)

    def handle_endtag(self, tag: str) -> None:
        if tag == "nav" and self._depth:
            self._depth -= 1


def _nav_links(markup: str) -> list[dict[str, str | None]]:
    parser = _Links()
    parser.feed(markup)
    return parser.links


# id, status, review, acceptance, robustness, activeSeconds,
# freshTokens, fiveHourPp, weeklyPp, usd, composite. Transcribed from the
# maid-bench scoreboards and usage receipts; composites match the campaign
# workbook. These 24 transcribed runs must stay intact as new runs are
# imported; whether each is still current is not pinned, because a rerun
# legitimately replaces it on the board.
EXPECTED_RUNS = [
    (
        "claude-opus-medium",
        "completed",
        "ready",
        7,
        6,
        882.665,
        190297,
        28,
        2,
        4.71,
        91.58,
    ),
    (
        "claude-opus-high",
        "completed",
        "changes-requested",
        7,
        6,
        2129.832,
        375431,
        65,
        5,
        11.08,
        83.84,
    ),
    (
        "claude-opus-xhigh",
        "completed",
        "ready-invalid-journal",
        7,
        6,
        3080.155,
        444426,
        90,
        8,
        14.96,
        85.11,
    ),
    (
        "claude-sonnet-medium-first",
        "quota-exhausted",
        "plan-review-only",
        3,
        3,
        231.724,
        92677,
        7,
        1,
        0.85,
        43.56,
    ),
    (
        "claude-sonnet-medium",
        "completed",
        "ready",
        6,
        6,
        282.451,
        97772,
        11,
        1,
        1.21,
        84.64,
    ),
    (
        "claude-sonnet-high",
        "completed",
        "ready-invalid-journal",
        7,
        6,
        770.481,
        208914,
        20,
        1,
        2.49,
        89.67,
    ),
    (
        "claude-sonnet-xhigh-first",
        "quota-exhausted",
        "none",
        3,
        3,
        397.559,
        202261,
        10,
        0,
        1.33,
        40.54,
    ),
    (
        "claude-sonnet-xhigh",
        "completed",
        "ready",
        7,
        6,
        2706.28,
        434693,
        66,
        6,
        7.75,
        87.75,
    ),
    (
        "claude-haiku-medium",
        "needs-discussion",
        "plan-review-only",
        3,
        3,
        533.649,
        200973,
        3,
        1,
        0.37,
        42.32,
    ),
    (
        "claude-haiku-high",
        "completed",
        "ready",
        7,
        4,
        1171.185,
        318402,
        7,
        0,
        0.9,
        85.59,
    ),
    (
        "claude-haiku-xhigh",
        "timed-out",
        "implementation-review-interrupted",
        7,
        4,
        3600.028,
        455423,
        35,
        3,
        None,
        76.22,
    ),
    (
        "claude-haiku-max",
        "quota-exhausted",
        "plan-review-only",
        3,
        3,
        2856.398,
        597504,
        24,
        2,
        2.77,
        37.46,
    ),
    (
        "gemini-hydrogen-high",
        "completed",
        "ready",
        7,
        5,
        999.4,
        326440,
        10.26,
        1.18,
        None,
        88.35,
    ),
    (
        "gemini-argon-high-first",
        "quota-exhausted",
        "none",
        3,
        3,
        35.123,
        38518,
        1.15,
        0.51,
        None,
        42.51,
    ),
    (
        "gemini-argon-high",
        "completed",
        "ready",
        7,
        5,
        1747.526,
        311243,
        28.39,
        8.65,
        None,
        87.15,
    ),
    (
        "gemini-carbon-high",
        "completed",
        "ready",
        7,
        6,
        3344.028,
        739179,
        57.6,
        13.6,
        None,
        86.28,
    ),
    (
        "gemini-neon-high",
        "completed",
        "ready",
        7,
        5,
        2252.192,
        610858,
        30.32,
        None,
        None,
        85.73,
    ),
    (
        "gemini-neon-xhigh",
        "completed",
        "fixed-after-final-review",
        7,
        4,
        3466.834,
        688763,
        38.42,
        8.49,
        None,
        79.12,
    ),
    (
        "gemini-carbon-medium",
        "quota-exhausted",
        "implementation-review-interrupted",
        7,
        5,
        3870.082,
        578637,
        56.29,
        14.88,
        None,
        78.53,
    ),
    (
        "gpt-6-2-astra-xhigh",
        "completed",
        "fixed-after-final-review",
        7,
        6,
        1263.058,
        111656,
        None,
        1,
        None,
        89.46,
    ),
    (
        "gpt-6-2-astra-high",
        "completed",
        "fixed-after-final-review",
        7,
        5,
        829.344,
        96082,
        None,
        1,
        None,
        87.82,
    ),
    (
        "gpt-6-2-sol-xhigh",
        "completed",
        "fixed-after-final-review",
        7,
        5,
        1537.084,
        302454,
        None,
        0,
        None,
        85.53,
    ),
    (
        "gpt-6-2-sol-high",
        "completed",
        "fixed-after-final-review",
        7,
        4,
        1601.264,
        207742,
        None,
        0,
        None,
        83.29,
    ),
    (
        "gpt-6-1-terra-max",
        "completed",
        "fixed-after-final-review",
        6,
        4,
        2021.768,
        162284,
        None,
        None,
        None,
        74.27,
    ),
]


def test_published_page_matches_rendered_snapshot() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    page = _read(PAGE)

    assert page.count(START) == 1 and page.count(END) == 1
    block = page.split(START, 1)[1].split(END, 1)[0]
    assert block.strip() == render_benchmarks_html(_snapshot()).strip()


def test_published_snapshot_validates_and_keeps_the_transcribed_runs() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = _snapshot()
    validate_benchmark_campaign(campaign)
    ids = [run["id"] for run in campaign["runs"]]

    assert [check["id"] for check in campaign["checks"]] == [
        *(f"H{number}" for number in range(1, 8)),
        *(f"R{number}" for number in range(1, 9)),
    ]
    assert ids[: len(EXPECTED_RUNS)] == [row[0] for row in EXPECTED_RUNS]
    assert all(run["sourceRunId"] for run in campaign["runs"])


def test_published_snapshot_matches_transcribed_campaign_values() -> None:
    from scripts.render_benchmarks_page import composite_score, hidden_check_totals

    campaign = _snapshot()

    actual = [
        (
            run["id"],
            run["status"],
            run["review"],
            *hidden_check_totals(run, campaign["checks"]),
            run["activeSeconds"],
            run["freshTokens"],
            run["quota"]["fiveHourPp"],
            run["quota"]["weeklyPp"],
            run["usd"]["amount"],
            round(composite_score(run, campaign), 2),
        )
        for run in campaign["runs"][: len(EXPECTED_RUNS)]
    ]

    assert actual == EXPECTED_RUNS
    assert [
        (
            published["model"],
            published["effort"],
            published["acceptance"],
            published["robustness"],
            published["rerunId"],
        )
        for published in campaign["publishedComparison"]
    ] == [
        ("GPT-6.1 Terra", "max", 7, 8, "gpt-6-1-terra-max"),
        ("GPT-6.2 Astra", "xhigh", 7, 6, "gpt-6-2-astra-xhigh"),
        ("GPT-6.2 Astra", "high", 7, 4, "gpt-6-2-astra-high"),
        ("GPT-6.2 Sol", "high", 7, 4, "gpt-6-2-sol-high"),
        ("GPT-6.2 Sol", "xhigh", 7, 3, "gpt-6-2-sol-xhigh"),
    ]
    assert sum(check["baseline"] == "pass" for check in campaign["checks"]) == 6


def test_benchmarks_page_uses_site_shell_and_canonical_url() -> None:
    page = _read(PAGE)
    nav = page.split('id="primary-navigation"', 1)[1].split("</nav>", 1)[0]

    assert "<!doctype html>" in page.lower()
    assert '<html lang="en">' in page
    assert '<link rel="canonical" href="https://maidrunner.dev/benchmarks/">' in page
    assert (
        '<meta property="og:url" content="https://maidrunner.dev/benchmarks/" />'
        in page
    )
    assert re.search(r"<title>[^<]*Benchmarks[^<]*</title>", page)
    assert '<a class="skip-link" href="#main-content">' in page
    assert '<main id="main-content" tabindex="-1">' in page
    for asset in ('href="/styles.css"', 'src="/script.js"', 'href="/assets/logo.png"'):
        assert asset in page
    assert 'href="styles.css"' not in page
    assert 'src="script.js"' not in page
    links = _nav_links(page)
    current = [link for link in links if link.get("aria-current") == "page"]
    assert [link.get("href") for link in current] == ["/benchmarks/"]
    for link in ("/#why-maid", "/#workflow", "/#quickstart", "/#maid-in-practice"):
        assert f'href="{link}"' in nav
    assert '<footer class="site-footer">' in page
    assert "http://maidrunner.dev" not in page
    assert "://www.maidrunner.dev" not in page


def test_benchmarks_page_leads_with_charts_and_explains_method_below() -> None:
    page = _read(PAGE)
    board = _snapshot()["board"]
    method = page.split('id="how-it-works"', 1)[1].split("</section>", 1)[0]
    text = _text(method)

    # Charts come first, the board anchor sits on the generated summary,
    # and the hand-written method follows the generated block.
    assert page.index(START) < page.index('id="how-it-works"')
    assert page.index('id="support-triage"') > page.index(START)
    assert page.index('data-chart="hidden-checks"') < page.index('id="how-it-works"')
    assert " ".join(board["taskPrompt"].split()) in text
    assert board["baselineCommit"][:7] in text
    assert f'href="{board["videoUrl"]}"' in method
    for phrase in (
        "7 hidden acceptance checks",
        "8 hidden robustness checks",
        "never present in the workspace",
        "up to three plan reviews and three implementation reviews",
        "earlier runs",
    ):
        assert phrase in text
    # Dates and counts that change with each update are generated, not
    # hand-written in the method text.
    assert "<time" not in method
    assert "24 runs" not in text


def test_published_summary_reports_board_dates_and_update() -> None:
    page = _read(PAGE)
    campaign = _snapshot()
    summary = page.split('data-section="summary"', 1)[1].split("</section>", 1)[0]
    dates = sorted(run["recordedAt"][:10] for run in campaign["runs"])

    assert f'<time datetime="{dates[0]}">' in summary
    assert f'<time datetime="{dates[-1]}">' in summary
    assert f'<time datetime="{campaign["board"]["updatedAt"]}">' in summary
    assert f"{len(campaign['runs'])} recorded runs" in _text(summary)


def test_homepage_links_benchmarks_from_nav_and_practice_section() -> None:
    homepage = _read(HOMEPAGE)
    nav = homepage.split('id="primary-navigation"', 1)[1].split("</nav>", 1)[0]
    practice = homepage.split('id="maid-in-practice"', 1)[1].split(
        'class="final-cta"', 1
    )[0]

    benchmark_links = [
        link for link in _nav_links(homepage) if link.get("href") == "/benchmarks/"
    ]
    assert len(benchmark_links) == 1
    assert re.search(r'<a href="/benchmarks/">\s*Benchmarks\s*</a>', nav)
    assert nav.index('href="#maid-in-practice"') < nav.index('href="/benchmarks/"')
    card = practice.split('class="practice-card practice-benchmark-card"', 1)[1]
    card = card.split("</article>", 1)[0]
    assert 'href="/benchmarks/"' in card
    assert "Support Triage" in card


def test_sitemap_and_deployment_docs_list_both_indexable_urls() -> None:
    sitemap = ElementTree.fromstring(_read(WEBSITE / "sitemap.xml"))
    locations = {
        element.text
        for element in sitemap.iter()
        if element.tag.rsplit("}", 1)[-1] == "loc"
    }
    docs = _read(WEBSITE / "README.md")

    assert locations == {
        "https://maidrunner.dev/",
        "https://maidrunner.dev/benchmarks/",
    }
    assert "https://maidrunner.dev/benchmarks/" in docs
    assert "benchmarks/index.html" in docs


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


_GEOMETRY_SCRIPT = """
() => {
  const viewport = document.documentElement.clientWidth;
  const regions = [...document.querySelectorAll('[role="region"]')].map((el) => {
    const box = el.getBoundingClientRect();
    return {
      label: el.getAttribute("aria-label"),
      left: box.left,
      right: box.right,
      tabIndex: el.tabIndex,
      overflowX: getComputedStyle(el).overflowX,
      hasTable: !!el.querySelector("table"),
    };
  });
  return {
    viewport,
    scrollWidth: document.documentElement.scrollWidth,
    tables: document.querySelectorAll("table").length,
    regions,
  };
}
"""


def test_benchmarks_page_never_scrolls_horizontally() -> None:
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
                for width, javascript in (
                    (280, True),
                    (320, True),
                    (390, True),
                    (820, True),
                    (1440, True),
                    (280, False),
                    (390, False),
                ):
                    context = browser.new_context(
                        viewport={"width": width, "height": 900},
                        java_script_enabled=javascript,
                    )
                    # Keep the test offline: the Google tag and any other
                    # cross-origin request is aborted, as in the typography test.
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
                    results[(width, javascript)] = page.evaluate(_GEOMETRY_SCRIPT)
                    context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    for scenario, result in results.items():
        width = scenario
        assert result["scrollWidth"] <= result["viewport"], (
            width,
            result["scrollWidth"],
        )
        assert result["tables"] >= 6, width
        table_regions = [region for region in result["regions"] if region["hasTable"]]
        assert len(table_regions) == result["tables"], width
        for region in table_regions:
            assert region["label"], (width, region)
            assert region["tabIndex"] == 0, (width, region)
            assert region["overflowX"] in ("auto", "scroll"), (width, region)
            assert region["left"] >= -0.5, (width, region)
            assert region["right"] <= result["viewport"] + 0.5, (width, region)


_NAV_BOX_SCRIPT = """
() => {
  const nav = document.querySelector("#primary-navigation").getBoundingClientRect();
  const brand = document.querySelector(".site-header .brand").getBoundingClientRect();
  return {
    navLeft: nav.left,
    navRight: nav.right,
    brandRight: brand.right,
    viewport: document.documentElement.clientWidth,
  };
}
"""

_NAV_LINES_SCRIPT = """
() => [...document.querySelectorAll("#primary-navigation > a")].map((link) => {
  const walker = document.createTreeWalker(link, NodeFilter.SHOW_TEXT);
  const tops = new Set();
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!node.textContent.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) {
      if (rect.width > 0 && rect.height > 0) tops.add(Math.round(rect.top));
    }
  }
  return { text: link.textContent.trim(), lines: tops.size };
})
"""


def test_primary_nav_links_stay_on_one_line() -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    wrapped = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                # Above 820px the full navigation is inline in the header.
                for width in (821, 834, 851, 900, 1000, 1001, 1100, 1440):
                    for path in ("/", "/benchmarks/"):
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
                        page.goto(origin + path, wait_until="load")
                        links = page.evaluate(_NAV_LINES_SCRIPT)
                        box = page.evaluate(_NAV_BOX_SCRIPT)
                        context.close()
                        assert box["navRight"] <= box["viewport"], (width, path, box)
                        assert box["navLeft"] >= box["brandRight"], (width, path, box)
                        assert len(links) == 6, (width, path, links)
                        wrapped += [
                            (width, path, link["text"], link["lines"])
                            for link in links
                            if link["lines"] != 1
                        ]
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert wrapped == [], f"Navigation links wrap onto several lines: {wrapped}"


def test_criteria_chart_highlights_the_run_a_reader_points_at() -> None:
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
                context = browser.new_context(viewport={"width": 1280, "height": 900})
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
                chart = page.locator('[data-chart="criteria"]')
                target = "claude-opus-medium"
                other = "gpt-6-1-terra-max"

                chart.locator(f'button[data-run-id="{target}"]').hover()
                hovered = page.evaluate(
                    """([target, other]) => {
                      const chart = document.querySelector('[data-chart="criteria"]');
                      const line = (id) => chart.querySelector(`.bench-line[data-run-id="${id}"]`);
                      return {
                        active: chart.dataset.activeRun,
                        targetOpacity: getComputedStyle(line(target)).opacity,
                        otherOpacity: getComputedStyle(line(other)).opacity,
                      };
                    }""",
                    [target, other],
                )
                page.mouse.move(5, 5)
                chart.locator(f'button[data-run-id="{other}"]').focus()
                focused = page.evaluate(
                    """() => document.querySelector('[data-chart="criteria"]').dataset.activeRun"""
                )
                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert hovered["active"] == target
    assert float(hovered["targetOpacity"]) == 1.0
    assert float(hovered["otherOpacity"]) < 0.5
    assert focused == other


_AXIS_OVERLAP_SCRIPT = """
() => {
  const overlaps = [];
  const rows = document.querySelectorAll(
    '[data-chart="criteria"] .bench-axis-names, [data-chart="criteria"] .bench-axis-ends'
  );
  for (const row of rows) {
    const boxes = [...row.children].map((element) => {
      const range = document.createRange();
      range.selectNodeContents(element);
      const box = range.getBoundingClientRect();
      return [element.textContent.trim(), box.left, box.right];
    });
    for (let index = 1; index < boxes.length; index += 1) {
      if (boxes[index][1] < boxes[index - 1][2]) {
        overlaps.push([boxes[index - 1][0], boxes[index][0]]);
      }
    }
  }
  return overlaps;
}
"""


def test_criteria_chart_axis_labels_never_overlap() -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    overlaps = {}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width in (280, 390, 820, 1000, 1440):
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
                    overlaps[width] = page.evaluate(_AXIS_OVERLAP_SCRIPT)
                    context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert all(not found for found in overlaps.values()), overlaps


def test_criteria_chart_pins_a_run_on_tap_and_click() -> None:
    from playwright.sync_api import sync_playwright

    handler = functools.partial(_QuietHandler, directory=str(WEBSITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    state = """() => {
      const chart = document.querySelector('[data-chart="criteria"]');
      return {
        active: chart.dataset.activeRun || null,
        pressed: [...chart.querySelectorAll('.bench-run-toggle[aria-pressed="true"]')]
          .map((button) => button.dataset.runId),
      };
    }"""
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                touch = browser.new_context(
                    viewport={"width": 390, "height": 900},
                    is_mobile=True,
                    has_touch=True,
                )
                touch.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin)
                        else route.abort()
                    ),
                )
                page = touch.new_page()
                page.goto(origin + "/benchmarks/", wait_until="load")
                chart = page.locator('[data-chart="criteria"]')
                chart.locator('button[data-run-id="gpt-6-1-terra-max"]').tap()
                after_button_tap = page.evaluate(state)
                line = chart.locator('.bench-hit[data-run-id="claude-opus-medium"]')
                line.scroll_into_view_if_needed()
                # Tap where the line starts, in screen coordinates.
                point = page.evaluate(
                    """() => {
                      const path = document.querySelector(
                        '[data-chart="criteria"] .bench-hit[data-run-id="claude-opus-medium"]'
                      );
                      const start = path.getPointAtLength(0);
                      const screen = new DOMPoint(start.x, start.y).matrixTransform(
                        path.getScreenCTM()
                      );
                      return [screen.x + 3, screen.y + 3];
                    }"""
                )
                page.touchscreen.tap(*point)
                after_line_tap = page.evaluate(state)
                touch.close()

                desktop = browser.new_context(viewport={"width": 1280, "height": 900})
                desktop.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin)
                        else route.abort()
                    ),
                )
                page = desktop.new_page()
                page.goto(origin + "/benchmarks/", wait_until="load")
                button = page.locator(
                    '[data-chart="criteria"] button[data-run-id="claude-sonnet-medium"]'
                )
                button.click()
                page.mouse.move(5, 5)
                after_click = page.evaluate(state)
                button.click()
                page.mouse.move(5, 5)
                after_second_click = page.evaluate(state)
                # Unpinning the run under the pointer keeps its hover preview.
                button.hover()
                button.click()
                button.click()
                still_previewed = page.evaluate(state)
                # Moving focus from another button must not erase the hover
                # preview either.
                other = page.locator(
                    '[data-chart="criteria"] button[data-run-id="gpt-6-1-terra-max"]'
                )
                other.click()
                other.click()
                button.hover()
                button.click()
                button.click()
                after_focus_moves = page.evaluate(state)
                desktop.close()

                # On touch, a button tapped off must not keep a pressed look.
                touch = browser.new_context(
                    viewport={"width": 390, "height": 900},
                    is_mobile=True,
                    has_touch=True,
                )
                touch.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin)
                        else route.abort()
                    ),
                )
                page = touch.new_page()
                page.goto(origin + "/benchmarks/", wait_until="load")
                toggle = page.locator(
                    '[data-chart="criteria"] button[data-run-id="claude-haiku-high"]'
                )
                resting = toggle.evaluate("(b) => getComputedStyle(b).backgroundColor")
                toggle.tap()
                toggle.tap()
                tapped_off = toggle.evaluate(
                    "(b) => getComputedStyle(b).backgroundColor"
                )
                touch.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert after_button_tap == {
        "active": "gpt-6-1-terra-max",
        "pressed": ["gpt-6-1-terra-max"],
    }
    assert after_line_tap["active"] == "claude-opus-medium"
    assert after_line_tap["pressed"] == ["claude-opus-medium"]
    # A click pins the run after the pointer leaves; a second click unpins.
    assert after_click == {
        "active": "claude-sonnet-medium",
        "pressed": ["claude-sonnet-medium"],
    }
    assert after_second_click == {"active": None, "pressed": []}
    assert still_previewed == {"active": "claude-sonnet-medium", "pressed": []}
    assert after_focus_moves == {"active": "claude-sonnet-medium", "pressed": []}
    assert tapped_off == resting
