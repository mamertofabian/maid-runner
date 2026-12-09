"""Published-page contract for https://maidrunner.dev/benchmarks/.

Checks that the committed page mirrors the committed campaign snapshot, uses
the site's shared shell, is linked from the homepage, is listed as an
indexable URL, and never forces horizontal page scrolling on phones.
"""

import contextlib
import functools
import html
import http.server
import json
import re
import threading
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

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
                target = _current_chart_run("claude")["id"]
                other = _current_chart_run("gpt")["id"]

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
                context.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


_DESKTOP = {"viewport": {"width": 1280, "height": 900}}
_TOUCH = {
    "viewport": {"width": 390, "height": 900},
    "is_mobile": True,
    "has_touch": True,
}

_TOOLTIP_SCRIPT = """
() => {
  const tips = document.querySelectorAll('.bench-tooltip');
  const tip = tips[0];
  if (!tip) {
    return { count: 0, visible: false };
  }
  const style = getComputedStyle(tip);
  const box = tip.getBoundingClientRect();
  const text = (selector) => {
    const element = tip.querySelector(selector);
    return element ? element.textContent.trim() : null;
  };
  return {
    count: tips.length,
    visible: !tip.hidden && style.display !== 'none' && style.visibility !== 'hidden',
    role: tip.getAttribute('role'),
    position: style.position,
    radius: parseFloat(style.borderTopLeftRadius),
    delays: style.transitionDelay.split(',').map((d) => parseFloat(d)),
    durations: style.transitionDuration.split(',').map((d) => parseFloat(d)),
    title: text('.bench-tooltip-title'),
    subtitle: text('.bench-tooltip-subtitle'),
    lead: [text('.bench-tooltip-lead-value'), text('.bench-tooltip-lead-label')],
    rows: [...tip.querySelectorAll('.bench-tooltip-row')].map((row) => [
      row.querySelector('dt').textContent.trim(),
      row.querySelector('dd').textContent.trim(),
    ]),
    box: { left: box.left, top: box.top, right: box.right, bottom: box.bottom },
    viewport: [document.documentElement.clientWidth, window.innerHeight],
  };
}
"""

_LINE_START_SCRIPT = """
(runId) => {
  const path = document.querySelector(
    `[data-chart="criteria"] .bench-hit[data-run-id="${runId}"]`
  );
  const start = path.getPointAtLength(0);
  let screen = new DOMPoint(start.x, start.y).matrixTransform(path.getScreenCTM());
  // The criteria chart can be taller than the viewport, so bring the line
  // start itself into view rather than relying on the chart being visible.
  if (screen.y < 0 || screen.y > window.innerHeight - 10) {
    window.scrollBy({ top: screen.y - window.innerHeight / 2, behavior: 'instant' });
    screen = new DOMPoint(start.x, start.y).matrixTransform(path.getScreenCTM());
  }
  return [screen.x + 3, screen.y + 3];
}
"""

_EFFORT_TITLES = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}


def _current_chart_run(family: str, review: str | None = None) -> dict:
    return next(
        run
        for run in _snapshot()["runs"]
        if run["current"]
        and run["family"] == family
        and run["status"] == "completed"
        and (review is None or run["review"] == review)
    )


def _chart_title(run: dict) -> str:
    return f"{run['model']} · {_EFFORT_TITLES[run['effort']]}"


def _criteria_leader() -> dict:
    """The run whose criteria line is drawn last, so it is the top-most line.

    The chart draws order_completed_runs in reverse, so the leader of the
    page's run order sits on top wherever lines share a point. Reading it from
    the snapshot keeps these tests valid when an import changes the leader.
    """
    from scripts.render_benchmarks_page import order_completed_runs

    return order_completed_runs(_snapshot())[0]


def _tooltip(page) -> dict:
    return page.evaluate(_TOOLTIP_SCRIPT)


def _inside(box: dict, viewport: list[float]) -> bool:
    return (
        box["left"] >= 0
        and box["top"] >= 0
        and box["right"] <= viewport[0]
        and box["bottom"] <= viewport[1]
    )


def test_chart_tooltip_opens_at_once_on_hover() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        run = _current_chart_run("claude", review="ready")
        row = page.locator(
            f'[data-chart="hidden-checks"] .bench-bar-row[data-run-id="{run["id"]}"]'
        )
        row.scroll_into_view_if_needed()
        row.hover()
        # Read straight after the pointer arrives: no wait, no delay.
        on_row = _tooltip(page)
        native = row.get_attribute("title")
        pointer = row.bounding_box()
        page.mouse.move(5, 5)
        after_leave = _tooltip(page)

    assert on_row["count"] == 1
    assert on_row["visible"] is True
    assert on_row["role"] == "tooltip"
    assert on_row["position"] == "fixed"
    assert on_row["radius"] >= 6
    assert all(delay == 0 for delay in on_row["delays"])
    assert all(duration <= 0.2 for duration in on_row["durations"])
    assert on_row["title"] == _chart_title(run)
    assert on_row["subtitle"] == "Claude Code"
    checks = run["checks"]
    assert on_row["lead"] == [
        f"{list(checks.values()).count('passed')}/{len(checks)}",
        "hidden checks",
    ]
    assert ["Review", "Ready"] in on_row["rows"]
    assert native is None
    assert _inside(on_row["box"], on_row["viewport"])
    # It sits beside the pointer, not under it.
    centre = (pointer["x"] + pointer["width"] / 2, pointer["y"] + pointer["height"] / 2)
    box = on_row["box"]
    assert not (
        box["left"] <= centre[0] <= box["right"]
        and box["top"] <= centre[1] <= box["bottom"]
    )
    assert after_leave["visible"] is False


def test_chart_tooltip_stays_inside_the_viewport_at_the_edge() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        rightmost = page.evaluate(
            """() => [...document.querySelectorAll('[data-chart="time"] .bench-dot')]
              .sort((a, b) => parseFloat(b.style.left) - parseFloat(a.style.left))[0]
              .dataset.runId"""
        )
        dot = page.locator(f'[data-chart="time"] .bench-dot[data-run-id="{rightmost}"]')
        dot.scroll_into_view_if_needed()
        dot.hover()
        state = _tooltip(page)

    assert state["visible"] is True
    assert state["lead"][1] == "hidden checks"
    assert [row[0] for row in state["rows"]] == ["Active time", "Review", "Composite"]
    assert _inside(state["box"], state["viewport"])


def test_criteria_line_hover_shows_the_run_tooltip() -> None:
    from scripts.render_benchmarks_page import composite_score

    leader = _criteria_leader()
    with _benchmarks_page(**_DESKTOP) as page:
        page.locator('[data-chart="criteria"]').scroll_into_view_if_needed()
        point = page.evaluate(_LINE_START_SCRIPT, leader["id"])
        page.mouse.move(*point)
        state = _tooltip(page)
        active = page.evaluate(
            """() => document.querySelector('[data-chart="criteria"]').dataset.activeRun || null"""
        )
        vertices = page.evaluate(
            """(runId) => [...document.querySelectorAll(
                `[data-chart="criteria"] .bench-vertex[data-run-id="${runId}"]`
              )].filter((v) => getComputedStyle(v).opacity === '1').length""",
            leader["id"],
        )

    assert state["visible"] is True
    assert state["title"] == (f"{leader['model']} · {_EFFORT_TITLES[leader['effort']]}")
    assert state["lead"] == [
        f"{composite_score(leader, _snapshot()):.2f}",
        "composite /100",
    ]
    assert active == leader["id"]
    assert vertices == 6


def test_chart_tooltip_follows_keyboard_focus_and_escape() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        run = _current_chart_run("gpt")
        toggle = _toggle(page, "criteria", "run-id", run["id"])
        # Keyboard focus scrolls its target into view; programmatic focus in
        # headless Chromium does not, and off-screen marks get no card.
        toggle.scroll_into_view_if_needed()
        toggle.focus()
        focused = _tooltip(page)
        page.keyboard.press("Escape")
        escaped = _tooltip(page)

    assert focused["visible"] is True
    assert focused["title"] == _chart_title(run)
    assert _inside(focused["box"], focused["viewport"])
    assert escaped["visible"] is False


def test_chart_tooltip_opens_on_tap_and_closes_on_a_tap_elsewhere() -> None:
    with _benchmarks_page(**_TOUCH) as page:
        # The rightmost dot: no neighbour overlaps it on a phone, and its card
        # must still fit inside the viewport.
        rightmost = page.evaluate(
            """() => [...document.querySelectorAll('[data-chart="time"] .bench-dot')]
              .sort((a, b) => parseFloat(b.style.left) - parseFloat(a.style.left))[0]
              .dataset.runId"""
        )
        dot = page.locator(f'[data-chart="time"] .bench-dot[data-run-id="{rightmost}"]')
        expected = json.loads(dot.get_attribute("data-tip"))["title"]
        dot.scroll_into_view_if_needed()
        dot.tap()
        tapped = _tooltip(page)
        page.locator('[data-chart="time"] .bench-chart-title').tap()
        elsewhere = _tooltip(page)

    assert tapped["visible"] is True
    assert tapped["title"] == expected
    assert _inside(tapped["box"], tapped["viewport"])
    assert elsewhere["visible"] is False


def _toggle(page, chart: str, attribute: str, value: str):
    return page.locator(
        f'[data-chart="{chart}"] [data-toggle-attr="{attribute}"]'
        f'[data-toggle-value="{value}"]'
    )


def _shown(page, chart: str, selector: str) -> list[str]:
    """data-run-id (or data-check-id) of the visible marks matching selector."""
    return page.evaluate(
        """([chart, selector]) => [...document.querySelectorAll(
              `[data-chart="${chart}"] ${selector}`
            )].filter((mark) => mark.getClientRects().length > 0
              && getComputedStyle(mark).visibility !== 'hidden')
             .map((mark) => mark.dataset.runId || mark.dataset.checkId || mark.dataset.series)""",
        [chart, selector],
    )


def test_legend_labels_hide_and_show_a_family() -> None:
    from playwright.sync_api import expect

    with _benchmarks_page(**_DESKTOP) as page:
        chart = "hidden-checks"
        rows = f'[data-chart="{chart}"] .bench-bar-row'
        everyone = _shown(page, chart, ".bench-bar-row")
        gemini = _toggle(page, chart, "family", "gemini")
        gemini.scroll_into_view_if_needed()
        gemini.click()
        expect(page.locator(f'{rows}[data-family="gemini"]').first).to_be_hidden()
        without = _shown(page, chart, ".bench-bar-row")
        pressed_off = gemini.get_attribute("aria-pressed")
        show_all = page.locator(f'[data-chart="{chart}"] .bench-show-all')
        reset_visible = show_all.is_visible()
        gemini.click()
        expect(page.locator(f'{rows}[data-family="gemini"]').first).to_be_visible()
        restored = _shown(page, chart, ".bench-bar-row")
        pressed_on = gemini.get_attribute("aria-pressed")
        reset_after = show_all.is_visible()

    gemini_ids = [run for run in everyone if run.startswith("gemini")]
    assert gemini_ids
    assert without == [run for run in everyone if run not in gemini_ids]
    assert pressed_off == "false"
    assert reset_visible is True
    assert restored == everyone
    assert pressed_on == "true"
    assert reset_after is False


@pytest.mark.parametrize(
    ("chart", "marks", "attribute", "value"),
    [
        ("time", ".bench-dot", "family", "claude"),
        ("hidden-checks", ".bench-bar-row", "family", "gpt"),
        ("checks", ".bench-bar-row", "baseline", "pass"),
    ],
)
def test_legend_double_click_shows_only_that_series_until_show_all(
    chart: str, marks: str, attribute: str, value: str
) -> None:
    from playwright.sync_api import expect

    with _benchmarks_page(**_DESKTOP) as page:
        everyone = _shown(page, chart, marks)
        own = _shown(page, chart, f'{marks}[data-{attribute}="{value}"]')
        toggle = _toggle(page, chart, attribute, value)
        toggle.scroll_into_view_if_needed()
        toggle.dblclick()
        expect(
            page.locator(
                f'[data-chart="{chart}"] {marks}:not([data-{attribute}="{value}"])'
            ).first
        ).to_be_hidden()
        only = _shown(page, chart, marks)
        pressed = [
            (t.get_attribute("data-toggle-value"), t.get_attribute("aria-pressed"))
            for t in page.locator(
                f'[data-chart="{chart}"] .bench-legend [data-toggle-attr="{attribute}"]'
            ).all()
        ]
        page.locator(f'[data-chart="{chart}"] .bench-show-all').click()
        expect(page.locator(f'[data-chart="{chart}"] {marks}').first).to_be_visible()
        restored = _shown(page, chart, marks)

    assert own and own != everyone
    assert only == own
    assert pressed == [
        (name, "true" if name == value else "false") for name, _ in pressed
    ]
    assert restored == everyone


def test_legend_stays_under_the_pointer_when_series_hide() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        boxes = {}
        for chart, attribute, value in (
            ("hidden-checks", "family", "claude"),
            ("checks", "baseline", "pass"),
        ):
            toggle = _toggle(page, chart, attribute, value)
            toggle.scroll_into_view_if_needed()
            before = toggle.bounding_box()
            toggle.click()
            boxes[chart] = (before, toggle.bounding_box())

    # A second click must land on the same label, so hiding never moves it.
    for chart, (before, after) in boxes.items():
        assert after["y"] == pytest.approx(before["y"], abs=1), chart
        assert after["x"] == pytest.approx(before["x"], abs=1), chart


def test_hidden_run_label_hover_keeps_the_chart_undimmed() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        run = _current_chart_run("claude")
        label = _toggle(page, "criteria", "run-id", run["id"])
        label.click()
        label.hover()
        state = page.evaluate(
            """(otherId) => {
              const chart = document.querySelector('[data-chart="criteria"]');
              const other = chart.querySelector(`.bench-line[data-run-id="${otherId}"]`);
              return {
                active: chart.dataset.activeRun || null,
                otherOpacity: parseFloat(getComputedStyle(other).opacity),
              };
            }""",
            _current_chart_run("gpt")["id"],
        )
        tip = _tooltip(page)

    assert state["active"] is None
    assert state["otherOpacity"] > 0.5
    assert tip["visible"] is True
    assert tip["title"] == _chart_title(run)


def test_criteria_run_label_mouse_hover_shows_its_tooltip() -> None:
    with _benchmarks_page(**_DESKTOP) as page:
        run = _current_chart_run("gemini")
        label = _toggle(page, "criteria", "run-id", run["id"])
        label.hover()
        tip = _tooltip(page)
        active = page.evaluate(
            """() => document.querySelector('[data-chart="criteria"]').dataset.activeRun || null"""
        )

    assert tip["visible"] is True
    assert tip["title"] == _chart_title(run)
    assert tip["lead"][1] == "composite /100"
    assert active == run["id"]


def test_pinned_tooltip_closes_when_its_mark_leaves_the_screen() -> None:
    visible = """() => {
      const tip = document.querySelector('.bench-tooltip');
      return !!tip && !tip.hidden;
    }"""
    with _benchmarks_page(**_DESKTOP) as page:
        page.locator('[data-chart="criteria"]').scroll_into_view_if_needed()
        point = page.evaluate(_LINE_START_SCRIPT, _criteria_leader()["id"])
        page.mouse.click(*point)
        page.mouse.move(5, 5)
        pinned = page.evaluate(visible)
        page.mouse.wheel(0, 3000)
        page.wait_for_function("() => window.scrollY > 0")
        page.wait_for_timeout(200)
        scrolled_away = page.evaluate(visible)

    with _benchmarks_page(**_TOUCH) as page:
        dot = page.locator('[data-chart="time"] .bench-dot').last
        dot.scroll_into_view_if_needed()
        dot.tap()
        tapped = page.evaluate(visible)
        run_label = _toggle(
            page, "criteria", "run-id", _current_chart_run("claude")["id"]
        )
        run_label.scroll_into_view_if_needed()
        run_label.tap()
        other_chart = page.evaluate(visible)

    assert pinned is True
    assert scrolled_away is False
    assert tapped is True
    # A toggle in another chart clears the pin instead of keeping the card.
    assert other_chart is False


def test_criteria_run_labels_toggle_single_lines() -> None:
    from playwright.sync_api import expect

    with _benchmarks_page(**_DESKTOP) as page:
        chart = "criteria"
        run = _current_chart_run("claude")["id"]
        line = page.locator(f'[data-chart="{chart}"] .bench-line[data-run-id="{run}"]')
        label = _toggle(page, chart, "run-id", run)
        family = _toggle(page, chart, "family", "claude")
        label.click()
        expect(line).to_be_hidden()
        run_pressed = label.get_attribute("aria-pressed")
        family_pressed = family.get_attribute("aria-pressed")
        others = _shown(page, chart, '.bench-line[data-family="claude"]')
        family.click()
        expect(line).to_be_visible()
        after_family = (
            label.get_attribute("aria-pressed"),
            family.get_attribute("aria-pressed"),
        )

    assert run_pressed == "false"
    assert family_pressed == "mixed"
    assert others and run not in others
    assert after_family == ("true", "true")


def test_legend_labels_toggle_check_and_protocol_series() -> None:
    from playwright.sync_api import expect

    with _benchmarks_page(**_DESKTOP) as page:
        passing = _toggle(page, "checks", "baseline", "pass")
        passing.scroll_into_view_if_needed()
        passing.click()
        expect(
            page.locator(
                '[data-chart="checks"] .bench-bar-row[data-baseline="pass"]'
            ).first
        ).to_be_hidden()
        checks = _shown(page, "checks", ".bench-bar-row")
        rerun = _toggle(page, "published", "series", "rerun")
        rerun.scroll_into_view_if_needed()
        rerun.click()
        expect(
            page.locator('[data-chart="published"] .bench-dumbbell-to').first
        ).to_be_hidden()
        published = _shown(
            page, "published", ".bench-dumbbell-from, .bench-dumbbell-to"
        )

    baseline_passes = [
        c["id"] for c in _snapshot()["checks"] if c["baseline"] == "pass"
    ]
    assert checks and not set(checks) & set(baseline_passes)
    assert published and set(published) == {"published"}


def test_criteria_chart_pins_a_line_on_click_and_tap() -> None:
    leader = _criteria_leader()["id"]
    state = """() => ({
      active: document.querySelector('[data-chart="criteria"]').dataset.activeRun || null,
      tip: (() => {
        const tip = document.querySelector('.bench-tooltip');
        return !!tip && !tip.hidden;
      })(),
    })"""
    with _benchmarks_page(**_DESKTOP) as page:
        page.locator('[data-chart="criteria"]').scroll_into_view_if_needed()
        point = page.evaluate(_LINE_START_SCRIPT, leader)
        page.mouse.click(*point)
        page.mouse.move(5, 5)
        pinned = page.evaluate(state)
        page.keyboard.press("Escape")
        escaped = page.evaluate(state)
        page.mouse.click(*point)
        page.mouse.click(*point)
        page.mouse.move(5, 5)
        unpinned = page.evaluate(state)

    with _benchmarks_page(**_TOUCH) as page:
        page.locator(
            '[data-chart="criteria"] .bench-parallel-scroll'
        ).scroll_into_view_if_needed()
        point = page.evaluate(_LINE_START_SCRIPT, leader)
        page.touchscreen.tap(*point)
        tapped = page.evaluate(state)
        page.locator('[data-chart="criteria"] .bench-chart-title').tap()
        tapped_off = page.evaluate(state)

    assert pinned == {"active": leader, "tip": True}
    assert escaped == {"active": None, "tip": False}
    assert unpinned == {"active": None, "tip": False}
    assert tapped == {"active": leader, "tip": True}
    assert tapped_off == {"active": None, "tip": False}


def test_criteria_chart_fits_without_a_scrollbar_on_wide_screens() -> None:
    overflow = {}
    for width in (1000, 1280, 1440):
        with _benchmarks_page(viewport={"width": width, "height": 900}) as page:
            overflow[width] = page.evaluate(
                """() => {
                  const region = document.querySelector('.bench-parallel-scroll');
                  return region.scrollWidth - region.clientWidth;
                }"""
            )

    # Wide enough for the whole chart: nothing, not even an edge marker,
    # may stick out and add a sideways scrollbar.
    assert overflow == {1000: 0, 1280: 0, 1440: 0}


def test_hidden_criteria_line_does_not_block_lines_beneath_it() -> None:
    leader = _criteria_leader()
    with _benchmarks_page(**_DESKTOP) as page:
        hidden = leader["id"]
        label = _toggle(page, "criteria", "run-id", hidden)
        label.click()
        page.mouse.move(5, 5)
        page.locator('[data-chart="criteria"]').scroll_into_view_if_needed()
        # Every 7/7 run starts at the same point as the hidden, top-most line.
        point = page.evaluate(_LINE_START_SCRIPT, hidden)
        page.mouse.move(*point)
        under = page.evaluate(
            """([x, y]) => {
              const element = document.elementFromPoint(x, y);
              return element && element.dataset ? element.dataset.runId || null : null;
            }""",
            point,
        )
        tip = _tooltip(page)

    assert under is not None and under != hidden
    assert tip["visible"] is True
    assert tip["title"] != (f"{leader['model']} · {_EFFORT_TITLES[leader['effort']]}")
