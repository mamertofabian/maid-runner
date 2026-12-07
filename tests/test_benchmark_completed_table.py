"""Behavior of the composite ranking and full Completed runs table."""

import json
import re
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import sync_playwright

from scripts.render_benchmarks_page import (
    composite_score,
    render_benchmarks_html,
    top_composite_runs,
)

SITE = Path(__file__).resolve().parents[1] / "website"
SNAPSHOT = SITE / "data" / "benchmarks-support-triage.json"


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=SITE)
    )
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()

            @contextmanager
            def visit(width=1280, javascript=True):
                page = browser.new_page(
                    viewport={"width": width, "height": 800},
                    java_script_enabled=javascript,
                    reduced_motion="reduce",
                )
                try:
                    page.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if route.request.url.startswith(origin + "/")
                            else route.abort()
                        ),
                    )
                    page.goto(origin + "/benchmarks/")
                    yield page
                finally:
                    page.close()

            yield visit
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def _cells(rows):
    return rows.evaluate_all(
        "(rows) => rows.map(row => [...row.cells].map(cell => cell.innerText.trim()))"
    )


def test_generated_ranking_lists_every_completed_run_after_the_criteria_chart(site):
    campaign = json.loads(SNAPSHOT.read_text())
    # Force genuine composite ties between runs with different active times.
    weights = campaign["scoring"]["weights"]
    weights["acceptance"] += weights["duration"] + weights["tokens"]
    weights["duration"] = weights["tokens"] = 0
    campaign["runs"].sort(key=lambda r: -(r["activeSeconds"] or 0))
    current = [
        r for r in campaign["runs"] if r["current"] and r["status"] == "completed"
    ]
    ranked = top_composite_runs(campaign, len(current))
    assert ranked != sorted(current, key=lambda r: -composite_score(r, campaign))
    with site() as page:
        page.set_content(render_benchmarks_html(campaign))
        table = page.get_by_role("table", name="Composite score ranking", exact=True)
        assert table.count() == 1
        assert table.evaluate(
            """table => {
              const after = (a, b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING;
              return Boolean(after(document.querySelector('[data-notes="criteria"]'), table)
                && after(table, document.querySelector('[data-chart="hidden-checks"]')));
            }"""
        )
        rows = _cells(table.locator("tbody tr"))
        assert len(rows) == len(current)
        for rank, (cells, run) in enumerate(zip(rows, ranked), start=1):
            assert len(cells) == 4
            assert int(cells[0]) == rank
            assert run["model"] in cells[1]
            assert run["effort"] in cells[1].lower()
            passed = sum(value == "passed" for value in run["checks"].values())
            assert cells[2] == f"{passed}/{len(campaign['checks'])}"
            assert cells[3] == f"{composite_score(run, campaign):.2f}"


@pytest.mark.parametrize("javascript", [False, True])
def test_compact_table_fits_phone_and_links_to_detailed_rows(site, javascript):
    with site(width=320, javascript=javascript) as page:
        table = page.get_by_role("table", name="Composite score ranking", exact=True)
        assert table.count() == 1
        assert table.evaluate(
            """table => {
              const region = table.closest('[role="region"]');
              const within = el => {
                const box = el.getBoundingClientRect();
                return box.width > 0 && box.left >= 0 && box.right <= innerWidth
                  && el.scrollWidth <= el.clientWidth + 1;
              };
              return within(region) && [...table.querySelectorAll('th, td')].every(within);
            }"""
        )
        link = page.locator('a[href="#benchmarks-completed-title"]')
        assert link.count() == 1
        link.click()
        heading = page.get_by_role("heading", name="Completed runs", exact=True)
        assert heading.is_visible()
        assert heading.bounding_box()["y"] < 800
        assert page.locator('[data-table="completed"] tbody tr').first.is_visible()
        if not javascript:
            assert not page.get_by_role("searchbox").is_visible()


def _open_full(page):
    page.locator('[data-results="full"] summary').click()
    return page.locator('[data-section="completed"]')


def test_full_table_combines_search_filters_sort_and_recovers_from_no_matches(site):
    with site() as page:
        full = _open_full(page)
        rows = full.locator("tbody tr:visible")
        original = _cells(rows)
        search = full.get_by_role("searchbox")
        assert search.count() == 1
        family = full.get_by_label("Family", exact=True)
        effort = full.get_by_label("Effort", exact=True)
        family.select_option(label="GPT")
        assert _cells(rows) == [r for r in original if r[1] == "Codex CLI"]
        search.fill("final review")
        expected_reviews = [
            r
            for r in original
            if r[1] == "Codex CLI" and "final review" in r[7].lower()
        ]
        assert expected_reviews and _cells(rows) == expected_reviews
        search.fill("")
        effort.select_option(label="High")
        search.fill("  aStRa  ")
        expected = [
            r
            for r in original
            if r[1] == "Codex CLI" and r[2] == "High" and "astra" in r[0].lower()
        ]
        assert expected
        sort = full.get_by_role("button", name="Composite /100", exact=True)
        sort.press("Enter")
        assert _cells(rows) == sorted(expected, key=lambda r: -float(r[-1]))
        assert str(len(expected)) in full.get_by_role("status").inner_text()
        search.fill("no-such-model")
        assert rows.count() == 0
        assert re.search(
            "no .*match|0 of", full.get_by_role("status").inner_text(), re.I
        )
        search.fill("")
        family.select_option(index=0)
        effort.select_option(index=0)
        assert rows.count() == len(original)
        scores = [float(r[-1]) for r in _cells(rows)]
        assert scores == sorted(scores, reverse=True)


def test_all_full_headers_sort_and_numeric_columns_keep_unknowns_last(site):
    with site() as page:
        full = _open_full(page)
        headers = full.locator("thead th")
        assert full.locator("thead button").count() == headers.count()
        rows = full.locator("tbody tr")

        def passed(text):
            return int(text.split("/")[0])

        effort_order = ["Off", "Low", "Medium", "High", "XHigh", "Max"]

        for name, value in [
            ("Model", str.casefold),
            ("Client", str.casefold),
            ("Effort", lambda s: effort_order.index(s.split(" · ")[0])),
            ("Acceptance", passed),
            ("Robustness", passed),
            ("Hidden total", passed),
            ("Missed checks", lambda s: 0 if s == "None" else len(s.split(", "))),
            ("Review", str.casefold),
            ("5-hour quota", lambda s: float(s.split()[0])),
            ("Weekly quota", lambda s: float(s.split()[0])),
            ("Composite /100", float),
            ("USD", lambda s: float(s.lstrip("$"))),
            (
                "Active time",
                lambda s: sum(
                    int(n) * k for n, k in zip(re.findall(r"\d+", s), [60, 1])
                ),
            ),
            ("Fresh tokens", lambda s: int(s.split()[-1].replace(",", ""))),
        ]:
            column = headers.all_text_contents().index(name)
            header = headers.nth(column)
            for _ in range(2):
                header.get_by_role("button").press("Enter")
                direction = header.get_attribute("aria-sort")
                assert direction in {"ascending", "descending"}
                assert full.locator("th[aria-sort]").count() == 1
                values = [r[column] for r in _cells(rows)]
                present = [value(v) for v in values if v != "not reported"]
                assert present == sorted(present, reverse=direction == "descending")
                assert values[len(present) :] == ["not reported"] * (
                    len(values) - len(present)
                )
                if _ == 0:
                    initial = direction
                else:
                    assert direction != initial
