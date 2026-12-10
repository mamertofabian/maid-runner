"""Weekly comparisons remain reproducible when the live board advances."""

import json
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from scripts.render_benchmarks_page import (
    composite_score,
    render_benchmarks_html,
    validate_benchmark_campaign,
)

SITE = Path(__file__).resolve().parents[1] / "website"


def _published():
    return json.loads((SITE / "data/benchmarks-support-triage.json").read_text())


# Previous/new score and hidden checks from the December 9 comparison reports.
RESULTS = {
    ("GPT-6.2 Astra", "max"): (89.48, 83.45, 14, 12),
    ("GPT-6.2 Astra", "xhigh"): (89.46, 91.71, 13, 14),
    ("GPT-6 Sol", "max"): (88.16, 87.37, 13, 13),
    ("Gemini 4 Hydrogen", "medium"): (95.08, 79.04, 14, 10),
    ("Gemini 4 Neon", "low"): (92.93, 79.25, 13, 10),
    ("Gemini 4 Hydrogen", "xhigh"): (89.58, 88.89, 13, 14),
    ("Claude Opus 5.5", "medium"): (91.58, 87.21, 13, 11),
    ("Claude Fable 5.2", "low"): (91.58, 84.88, 13, 11),
    ("Claude Fable 5.2", "medium"): (91.05, 87.78, 13, 13),
}
NEXT = {
    "gpt": [
        ("GPT-6.2 Astra", "xhigh"),
        ("GPT-6.2 Astra", "high"),
        ("GPT-6 Sol", "max"),
    ],
    "gemini": [
        ("Gemini 4 Hydrogen", "xhigh"),
        ("Gemini 4 Carbon", "low"),
        ("Gemini 4 Hydrogen", "high"),
    ],
    "claude": [
        ("Claude Sonnet 5.5", "high"),
        ("Claude Opus 5.5", "low"),
        ("Claude Fable 5.2", "medium"),
    ],
}


def test_december_round_reconciles_nine_reports_and_the_full_family_rankings():
    from scripts.render_benchmarks_page import weekly_rounds

    campaign = _published()
    week = next(r for r in weekly_rounds(campaign) if r["date"] == "2026-12-09")
    assert set(NEXT) <= set(week["families"])
    actual = {}
    for family in NEXT:
        group = week["families"][family]
        for pair in group["comparisons"]:
            before, after = pair["previous"], pair["run"]
            assert (before["model"], before["effort"]) == (
                after["model"],
                after["effort"],
            )
            assert after["recordedAt"].startswith("2026-12-09")
            assert after["sourceRunId"].endswith(
                after["recordedAt"].replace("-", "").replace(":", "")
            )
            actual[after["model"], after["effort"]] = (
                round(composite_score(before, campaign), 2),
                round(composite_score(after, campaign), 2),
                list(before["checks"].values()).count("passed"),
                list(after["checks"].values()).count("passed"),
            )
        assert [(r["model"], r["effort"]) for r in group["next"]] == NEXT[family]
    assert actual == RESULTS


def _two_round_campaign():
    from scripts.import_benchmark_run import add_run

    campaign = _published()
    template = next(
        run for run in campaign["runs"] if run["id"] == "gpt-6-2-astra-xhigh"
    )
    campaign.update(
        runs=[], weeklyRounds=[], localRuntimes=[], publishedComparison=[], notRun=[]
    )
    for day in (2, 9, 16):
        recorded = date(2026, 12, day)
        ids = []
        for index, effort in enumerate(("medium", "high", "max")):
            run = dict(
                template,
                model="Test GPT",
                effort=effort,
                activeSeconds=100 * (index + 1),
                sourceRunId=f"source-{day}-{effort}",
                recordedAt=f"{recorded}T10:0{index}:00Z",
                status="timed-out" if (day, index) == (16, 0) else "completed",
            )
            campaign = add_run(campaign, run, recorded)
            ids.append(campaign["runs"][-1]["id"])
        if day != 2:
            campaign["weeklyRounds"].append(
                {"date": recorded.isoformat(), "runIds": ids}
            )
        validate_benchmark_campaign(campaign)
    return campaign


def test_next_round_uses_latest_scored_attempt_and_preserves_the_archive():
    from scripts.render_benchmarks_page import weekly_rounds

    campaign = _two_round_campaign()
    current, archived = weekly_rounds(campaign)
    assert [current["date"], archived["date"]] == ["2026-12-16", "2026-12-09"]
    gpt = current["families"]["gpt"]
    assert [pair["previous"]["id"] for pair in gpt["comparisons"]] == [
        run["id"] for run in archived["families"]["gpt"]["next"]
    ]
    assert gpt["next"][0]["id"] == archived["families"]["gpt"]["next"][0]["id"]
    assert all(
        run["recordedAt"][:10] == "2026-12-09"
        for run in archived["families"]["gpt"]["next"]
    )
    assert current["families"]["claude"] == {"comparisons": [], "next": []}
    html = render_benchmarks_html(campaign)
    assert html.index("Dec 16, 2026", html.index('data-section="weekly"')) < html.index(
        "Earlier weekly reruns"
    )
    assert (
        "Timed out"
        in html.split('data-section="weekly"', 1)[1].split("Earlier weekly reruns")[0]
    )


def test_earlier_recordings_name_their_immediate_replacement():
    html = render_benchmarks_html(_two_round_campaign())
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(java_script_enabled=False)
        page.set_content(html)
        table = page.locator('[data-table="earlier"]')
        headers = table.locator("thead th").all_text_contents()
        recorded = headers.index("Recorded")
        replaced = headers.index("Replaced by run of")
        dates = []
        for row in table.locator("tbody tr").all():
            cells = row.locator("th,td").all_text_contents()
            dates.append((cells[recorded], cells[replaced]))
        assert (
            sorted(dates)
            == [("2026-12-02", "2026-12-09")] * 3 + [("2026-12-09", "2026-12-16")] * 3
        )
        browser.close()


@pytest.mark.parametrize(
    "error", ["unknown", "duplicate", "qwen", "future", "no previous", "shape"]
)
def test_invalid_round_membership_fails_snapshot_validation(error):
    campaign = _published()
    previous = next(r for r in campaign["runs"] if r["id"] == "claude-opus-medium")
    rerun = dict(
        previous,
        id="weekly-test",
        sourceRunId="weekly-test",
        current=True,
        recordedAt="2026-12-30T00:00:00Z",
        attempt="rerun",
    )
    campaign["runs"] = [
        dict(previous, current=False),
        rerun,
        dict(
            previous,
            id="local-test",
            sourceRunId="local-test",
            family="qwen",
            client="OpenCode",
            model="Test local",
            current=True,
        ),
    ]
    campaign.update(
        weeklyRounds=[{"date": "2026-12-30", "runIds": ["weekly-test"]}],
        publishedComparison=[],
        notRun=[],
        localRuntimes=[],
    )
    first = campaign["weeklyRounds"][0]
    validate_benchmark_campaign(campaign)
    if error == "unknown":
        first["runIds"][0] = "missing-id"
    elif error == "duplicate":
        first["runIds"].append(first["runIds"][0])
    elif error == "qwen":
        first["runIds"][0] = next(
            r["id"] for r in campaign["runs"] if r["family"] == "qwen"
        )
    elif error == "future":
        first["date"] = "2026-01-01"
    elif error == "no previous":
        first["runIds"][0] = next(
            r["id"] for r in campaign["runs"] if r["id"] == "claude-opus-medium"
        )
    else:
        first["runIds"] = "invalid"
    with pytest.raises(ValueError, match="(?i)weekly"):
        validate_benchmark_campaign(campaign)


def test_weekly_tables_and_utc_dates_are_readable_without_javascript():
    campaign = _published()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            java_script_enabled=False, viewport={"width": 375, "height": 800}
        )

        def serve(route):
            url = route.request.url
            if url == "https://board.test/benchmarks/":
                route.fulfill(
                    path=SITE / "benchmarks/index.html", content_type="text/html"
                )
            elif url == "https://board.test/styles.css":
                route.fulfill(path=SITE / "styles.css", content_type="text/css")
            else:
                route.abort()

        page.route("**/*", serve)
        page.goto("https://board.test/benchmarks/")
        weekly = page.locator('[data-section="weekly"]')
        assert weekly.count() == 1
        assert (
            page.locator('[data-section="top-runs"] + [data-section="weekly"]').count()
            == 1
        )
        edition = weekly.locator('[data-week="2026-12-09"]')
        if not edition.is_visible():
            edition.locator("xpath=ancestor::details").locator("summary").click()
        assert (
            sum(
                edition.locator(f'[data-family="{family}"] tbody tr').count()
                for family in NEXT
            )
            == 9
        )
        assert "Qwen" in weekly.inner_text()
        for family in NEXT:
            group = edition.locator(f'[data-family="{family}"]')
            assert group.locator("table").count() == 1
            for row in group.locator("tbody tr").all():
                cells = row.locator("th, td").all_text_contents()
                label, previous, current, change, checks = cells
                key = next(
                    k
                    for k in RESULTS
                    if k[0] in label and k[1] == label.split()[-1].lower()
                )
                old, new, old_checks, new_checks = RESULTS[key]
                assert [previous, current] == [f"{old:.2f}", f"{new:.2f}"]
                assert float(change.replace("−", "-")) == pytest.approx(
                    new - old, abs=0.001
                )
                assert checks == f"{old_checks} → {new_checks} / 15"
            lineup = group.locator("p").last.inner_text()
            assert "Next week" in lineup
            assert "moves in" in lineup
            for model, effort in NEXT[family]:
                assert f"{model} · {effort.title().replace('Xhigh','XHigh')}" in lineup
        page.locator('[data-results="full"] summary').click()
        full = page.locator('[data-table="completed"]')
        labels = full.locator("thead th").all_text_contents()
        date_column = labels.index("Last tested")
        dates = {}
        for r in campaign["runs"]:
            key = (r["family"], r["model"], r["effort"])
            dates[key] = max(dates.get(key, ""), r["recordedAt"][:10])
        for r in campaign["runs"]:
            if r["current"] and r["status"] == "completed":
                row = full.locator(f'tr[data-run-id="{r["id"]}"]')
                assert (
                    row.locator("th, td").nth(date_column).inner_text()
                    == dates[r["family"], r["model"], r["effort"]]
                )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
