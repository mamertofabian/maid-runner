"""Rerun rounds happen when the operator chooses, not on a weekly schedule."""

import json
import re
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

SITE = Path(__file__).resolve().parents[1] / "website"
NEW_ROUND = "2026-12-13"


def _published():
    return json.loads((SITE / "data/benchmarks-support-triage.json").read_text())


def _record(campaign, family, model, effort, seconds, day, minute=0):
    from scripts.import_benchmark_run import add_run

    template = next(r for r in campaign["templates"] if r["family"] == family)
    recorded = date.fromisoformat(day)
    run = dict(
        template,
        model=model,
        effort=effort,
        activeSeconds=seconds,
        status="completed",
        sourceRunId=f"source-{model.replace(' ', '-')}-{effort}__{day.replace('-', '')}T10{minute:02d}00Z",
        recordedAt=f"{day}T10:{minute:02d}:00Z",
    )
    updated = add_run(campaign, run, recorded)
    return updated, updated["runs"][-1]["id"]


def _synthetic():
    """Five GPT and three Claude configurations first recorded on December 2.

    All other scoring inputs match, so a shorter active time ranks higher and
    every Claude configuration ranks below every GPT one.
    """
    campaign = _published()
    gpt = next(r for r in campaign["runs"] if r["id"] == "gpt-6-2-astra-xhigh")
    claude = next(r for r in campaign["runs"] if r["id"] == "claude-opus-medium")
    # Claude differs from GPT only in family, client and pricing source.
    templates = [gpt, dict(gpt, family="claude", client=claude["client"])]
    campaign.update(
        runs=[],
        weeklyRounds=[],
        localRuntimes=[],
        publishedComparison=[],
        notRun=[],
        templates=templates,
    )
    campaign["board"].pop("latestRepeatFrom", None)
    ids = {}
    for index, effort in enumerate(("low", "medium", "high", "xhigh", "max")):
        campaign, ids["gpt", effort] = _record(
            campaign, "gpt", "Test GPT", effort, 100 * (index + 1), "2026-12-02", index
        )
    for index, effort in enumerate(("medium", "high", "max")):
        campaign, ids["claude", effort] = _record(
            campaign,
            "claude",
            "Test Claude",
            effort,
            1000 * (index + 1),
            "2026-12-02",
            10 + index,
        )
    return campaign, ids


def _rerun(campaign, efforts, day, seconds=None):
    ids = []
    for index, effort in enumerate(efforts):
        campaign, run_id = _record(
            campaign,
            "gpt",
            "Test GPT",
            effort,
            (seconds or {}).get(effort, 100 * (index + 1)),
            day,
            index,
        )
        ids.append(run_id)
    campaign["weeklyRounds"].append({"date": day, "runIds": ids})
    return campaign, ids


def _round(campaign, day):
    from scripts.render_benchmarks_page import weekly_rounds

    return next(r for r in weekly_rounds(campaign) if r["date"] == day)


def _lineup(group):
    return [(run["model"], run["effort"]) for run in group["next"]]


def test_a_round_can_rerun_more_than_three_configurations_of_one_family():
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign, first = _synthetic()
    efforts = ("low", "medium", "high", "xhigh", "max")
    campaign, ids = _rerun(campaign, efforts, "2026-12-09")

    validate_benchmark_campaign(campaign)
    gpt = _round(campaign, "2026-12-09")["families"]["gpt"]

    assert [pair["run"]["id"] for pair in gpt["comparisons"]] == ids
    assert [pair["previous"]["id"] for pair in gpt["comparisons"]] == [
        first["gpt", effort] for effort in efforts
    ]
    assert len(gpt["next"]) == 3


def test_a_family_with_a_single_rerun_still_gets_its_next_three():
    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("max",), "2026-12-09", {"max": 50})

    gpt = _round(campaign, "2026-12-09")["families"]["gpt"]

    assert _lineup(gpt) == [
        ("Test GPT", "max"),
        ("Test GPT", "low"),
        ("Test GPT", "medium"),
    ]


def test_newest_round_lineup_follows_the_current_board_while_older_rounds_keep_theirs():
    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("medium",), "2026-12-09", {"medium": 150})
    older_before = _lineup(_round(campaign, "2026-12-09")["families"]["gpt"])
    campaign, _ = _rerun(campaign, ("high",), "2026-12-16", {"high": 250})
    # A new configuration recorded after the newest round's reruns.
    campaign, _ = _record(campaign, "gpt", "Test GPT Next", "low", 10, "2026-12-20")

    newest = _round(campaign, "2026-12-16")["families"]["gpt"]
    older = _round(campaign, "2026-12-09")["families"]["gpt"]

    assert _lineup(newest)[0] == ("Test GPT Next", "low")
    assert _lineup(older) == older_before
    assert ("Test GPT Next", "low") not in _lineup(older)


def test_a_published_lineup_survives_the_next_round_and_anchors_its_markers():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("low",), "2026-12-09")
    # A new model joins after the round's reruns, while the round is newest.
    campaign, _ = _record(campaign, "gpt", "Test GPT Next", "low", 10, "2026-12-10")
    published = _lineup(_round(campaign, "2026-12-09")["families"]["gpt"])
    assert published[0] == ("Test GPT Next", "low")
    # The next round reruns that new model.
    campaign, ids = _record(campaign, "gpt", "Test GPT Next", "low", 15, "2026-12-16")
    campaign["weeklyRounds"].append({"date": "2026-12-16", "runIds": [ids]})

    archived = _lineup(_round(campaign, "2026-12-09")["families"]["gpt"])
    html = render_benchmarks_html(campaign)
    lineup = _family(html, "2026-12-16", "gpt").rsplit("Next reruns", 1)[1]

    assert archived == published
    assert "Test GPT Next · Low" in lineup
    assert "moves in" not in lineup


def test_markers_compare_with_the_lineup_shown_by_a_round_the_family_skipped():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, ids = _synthetic()
    campaign, claude = _record(
        campaign, "claude", "Test Claude", "medium", 1000, "2026-12-09", 20
    )
    campaign["weeklyRounds"].append({"date": "2026-12-09", "runIds": [claude]})
    campaign, _ = _rerun(campaign, ("low",), "2026-12-16")
    # A new Claude model joins while the GPT-only round is newest.
    campaign, _ = _record(
        campaign, "claude", "Test Claude New", "low", 10, "2026-12-17"
    )
    campaign, rerun = _record(
        campaign, "claude", "Test Claude New", "low", 12, "2026-12-23"
    )
    campaign["weeklyRounds"].append({"date": "2026-12-23", "runIds": [rerun]})

    html = render_benchmarks_html(campaign)
    lineup = _family(html, "2026-12-23", "claude").rsplit("Next reruns", 1)[1]

    assert "Test Claude New · Low" in lineup
    assert "Test Claude New · Low (moves in)" not in lineup
    assert _family(html, "2026-12-16", "claude") is None


def test_a_lineup_keeps_a_model_published_after_the_next_reruns_were_recorded():
    from scripts.import_benchmark_run import add_run
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, ids = _synthetic()
    campaign, _ = _rerun(campaign, ("low",), "2026-12-09")
    # The next round's rerun is recorded on December 11 but published later.
    template = campaign["templates"][0]
    late_rerun = dict(
        template,
        model="Test GPT",
        effort="medium",
        activeSeconds=200,
        status="completed",
        sourceRunId="source-late__20261211T100000Z",
        recordedAt="2026-12-11T10:00:00Z",
    )
    # A new model is recorded and published on December 12, while December 9 is newest.
    campaign, _ = _record(campaign, "gpt", "Test GPT Next", "low", 10, "2026-12-12")
    published = _lineup(_round(campaign, "2026-12-09")["families"]["gpt"])
    campaign = add_run(campaign, late_rerun, date(2026, 12, 20))
    campaign["weeklyRounds"].append(
        {"date": "2026-12-20", "runIds": [campaign["runs"][-1]["id"]]}
    )

    archived = _lineup(_round(campaign, "2026-12-09")["families"]["gpt"])
    html = render_benchmarks_html(campaign)
    lineup = _family(html, "2026-12-20", "gpt").rsplit("Next reruns", 1)[1]

    assert published[0] == ("Test GPT Next", "low")
    assert archived == published
    assert "Test GPT Next · Low (moves in)" not in lineup


def _section(html):
    return html.split('data-section="weekly"', 1)[1].split("</section>", 1)[0]


def _family(html, day, family):
    """One family's block within one dated round, including its lineup."""
    edition = _section(html).split(f'data-week="{day}"', 1)[1]
    edition = edition.split("data-week=", 1)[0].split("Earlier reruns", 1)[0]
    if f'data-family="{family}"' not in edition:
        return None
    block = edition.split(f'data-family="{family}"', 1)[1]
    return block.split("data-family=", 1)[0]


def test_newest_round_lists_a_family_without_reruns_with_its_next_three():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("low",), "2026-12-09")
    campaign, _ = _rerun(campaign, ("high",), "2026-12-16")

    html = render_benchmarks_html(campaign)
    claude = _family(html, "2026-12-16", "claude")

    assert "No reruns this round" in claude
    assert "Next reruns" in claude
    for effort in ("Medium", "High", "Max"):
        assert f"Test Claude · {effort}" in claude
    assert "moves in" not in claude
    assert _family(html, "2026-12-09", "claude") is None


def test_family_heading_counts_reruns_of_any_number():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("low", "medium", "high", "xhigh"), "2026-12-09")

    gpt = _family(render_benchmarks_html(campaign), "2026-12-09", "gpt")

    assert "4 reruns" in gpt
    assert "reported" not in gpt


def test_moves_in_marks_configurations_outside_the_previous_lineup():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("low", "medium", "high"), "2026-12-09")
    # The XHigh rerun becomes the fastest; it was not in the December 9 lineup.
    campaign, _ = _rerun(
        campaign, ("low", "xhigh"), "2026-12-16", {"low": 100, "xhigh": 20}
    )

    html = render_benchmarks_html(campaign)
    lineup = _family(html, "2026-12-16", "gpt").rsplit("Next reruns", 1)[1]

    assert "Test GPT · XHigh (moves in)" in lineup
    assert "Test GPT · Low (moves in)" not in lineup
    assert "Test GPT · Medium (moves in)" not in lineup


def test_first_round_marks_lineup_configurations_that_were_not_rerun():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("max",), "2026-12-09", {"max": 50})

    html = render_benchmarks_html(campaign)
    lineup = _family(html, "2026-12-09", "gpt").rsplit("Next reruns", 1)[1]

    assert "Test GPT · Low (moves in)" in lineup
    assert "Test GPT · Medium (moves in)" in lineup
    assert "Test GPT · Max (moves in)" not in lineup
    assert "Test GPT · Max" in lineup


def test_a_round_cannot_hold_two_reruns_of_one_configuration():
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign, _ = _synthetic()
    campaign, first = _rerun(campaign, ("low",), "2026-12-09")
    campaign, second = _record(campaign, "gpt", "Test GPT", "low", 90, "2026-12-09", 30)
    campaign["weeklyRounds"] = [{"date": "2026-12-09", "runIds": first + [second]}]

    with pytest.raises(ValueError):
        validate_benchmark_campaign(campaign)


def _podium_card(html, rank):
    return html.split(f'data-rank="{rank}"', 1)[1].split(f'data-rank="{rank + 1}"', 1)[
        0
    ]


def test_a_retained_podium_spot_counts_consecutive_rounds_not_calendar_weeks():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("low",), "2026-12-09")
    # Three weeks pass before the next round.
    campaign, _ = _rerun(campaign, ("low",), "2026-12-30")

    card = _podium_card(render_benchmarks_html(campaign), 1)

    assert "#1 for 2 rounds" in card
    assert "Rank across reruns" in card
    assert "Rerun in round" in card
    assert "week" not in card.lower()


def test_two_publication_stages_of_one_round_count_as_one_round():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, low = _record(campaign, "gpt", "Test GPT", "low", 100, "2026-12-09")
    campaign, medium = _record(campaign, "gpt", "Test GPT", "medium", 200, "2026-12-10")
    campaign["weeklyRounds"].append(
        {"date": "2026-12-09", "through": "2026-12-10", "runIds": [low, medium]}
    )
    campaign, _ = _rerun(campaign, ("low",), "2026-12-30")

    card = _podium_card(render_benchmarks_html(campaign), 1)

    assert "#1 for 2 rounds" in card


def test_a_podium_configuration_outside_the_latest_round_says_so():
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign, _ = _synthetic()
    campaign, _ = _rerun(campaign, ("max",), "2026-12-09", {"max": 450})

    card = _podium_card(render_benchmarks_html(campaign), 1)

    assert "Rank across reruns" in card
    assert "No rerun this round" in card


def test_podium_history_starts_before_the_first_rerun_round():
    from scripts.render_benchmarks_page import podium_rank_history

    history = podium_rank_history(_published())

    assert history
    assert all(series[0][0] == "Before reruns" for series in history.values())


@pytest.mark.parametrize(
    "retired",
    [
        "Weekly reruns",
        "Earlier weekly reruns",
        "Next week",
        "Each week",
        "Weekly rank",
        "No rerun this week",
        "Before weekly reruns",
        "Weekly rerun",
        "/3 reported",
        "weekly reruns",
        "weekly comparisons",
        "weekly comparison",
    ],
)
def test_published_page_has_no_weekly_cadence_wording(retired):
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_published())
    # The hand-written method copy outside the generated block counts too.
    published_file = (SITE / "benchmarks/index.html").read_text()

    assert retired not in html
    assert retired.lower() not in published_file.lower()


def test_published_page_uses_rerun_round_wording():
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_published())
    section = _section(html)

    assert re.search(r"<h2[^>]*>Reruns</h2>", section)
    assert "Next reruns" in section and "Earlier reruns" in section
    assert "not on a fixed schedule" in section
    assert "Rank across reruns" in html


CLAUDE_RERUNS = {
    ("Claude Sonnet 5.5", "high"),
    ("Claude Opus 5.5", "low"),
    ("Claude Fable 5.2", "medium"),
    ("Claude Sonnet 5.5", "xhigh"),
    ("Claude Opus 5.5", "medium"),
    ("Claude Haiku 5.5", "high"),
    ("Claude Opus 5.5", "xhigh"),
    ("Claude Fable 5.2", "low"),
    ("Claude Sonnet 5.5", "medium"),
    ("Claude Opus 5.5", "high"),
    ("Claude Sonnet 5.5", "low"),
}
GPT_RERUNS = {
    ("GPT-6.2 Astra", "xhigh"),
    ("GPT-6.2 Astra", "high"),
    ("GPT-6.2 Astra", "max"),
    ("GPT-6.1 Terra", "max"),
}


def test_december_13_round_reports_every_new_rerun_against_its_previous_attempt():
    campaign = _published()
    edition = _round(campaign, NEW_ROUND)
    families = edition["families"]

    reported = {
        family: {(p["run"]["model"], p["run"]["effort"]) for p in g["comparisons"]}
        for family, g in families.items()
    }
    assert reported["gpt"] == GPT_RERUNS
    assert reported["claude"] == CLAUDE_RERUNS
    assert reported["gemini"] == set()
    for group in families.values():
        for pair in group["comparisons"]:
            previous, run = pair["previous"], pair["run"]
            assert (previous["model"], previous["effort"]) == (
                run["model"],
                run["effort"],
            )
            assert previous["recordedAt"] < run["recordedAt"]
            assert "2026-12-10" <= run["recordedAt"][:10] <= "2026-12-12"
    assert set(edition["assessment"]["runs"]) == {
        p["run"]["id"] for g in families.values() for p in g["comparisons"]
    }


def test_december_13_round_lineups_come_from_the_current_board():
    families = _round(_published(), NEW_ROUND)["families"]

    assert _lineup(families["gpt"]) == [
        ("GPT-6.3 Astra", "low"),
        ("GPT-6.3 Astra", "medium"),
        ("GPT-6.3 Astra", "high"),
    ]
    assert _lineup(families["claude"]) == [
        ("Claude Opus 5.5", "medium"),
        ("Claude Sonnet 5.5", "high"),
        ("Claude Opus 5.5", "high"),
    ]
    assert _lineup(families["gemini"]) == [
        ("Gemini 4 Hydrogen", "xhigh"),
        ("Gemini 4 Carbon", "low"),
        ("Gemini 4 Hydrogen", "high"),
    ]


def test_december_18_replaces_nine_existing_results():
    campaign = _published()
    edition = _round(campaign, "2026-12-18")
    pairs = edition["families"]["gpt"]["comparisons"]
    expected = {
        ("GPT-6.2 Sol", "medium"): ("024857", 4),
        ("GPT-6.2 Sol", "high"): ("030102", 4),
        ("GPT-6.2 Sol", "xhigh"): ("031736", 4),
        ("GPT-6.2 Sol", "max"): ("033702", 4),
        ("GPT-6.3 Astra", "low"): ("072353", 7),
        ("GPT-6.3 Astra", "medium"): ("072650", 7),
        ("GPT-6.3 Astra", "high"): ("073222", 7),
        ("GPT-6.3 Astra", "xhigh"): ("074450", 8),
        ("GPT-6.3 Astra", "max"): ("080835", 7),
    }
    imported = {
        r["id"] for r in campaign["runs"] if r.get("publishedOn") == "2026-12-18"
    }
    assert (
        imported
        == set(edition["assessment"]["runs"])
        == {p["run"]["id"] for p in pairs}
    )
    assert len(imported) == len(expected)
    for pair in pairs:
        run, prior = pair["run"], pair["previous"]
        key = run["model"], run["effort"]
        timestamp, robustness = expected.pop(key)
        assert key == (prior["model"], prior["effort"])
        assert prior["recordedAt"] < run["recordedAt"]
        assert run["sourceRunId"] == (
            f"support-triage-model-comparison__codex-recorded-maid__r1__20261218T{timestamp}Z"
        )
        assert run["status"] == "completed"
        assert all(run["checks"][f"H{i}"] == "passed" for i in range(1, 8))
        assert (
            sum(run["checks"][f"R{i}"] == "passed" for i in range(1, 9)) == robustness
        )
        if campaign["board"]["updatedAt"] == "2026-12-18":
            assert run["current"] and not prior["current"]
    assert not expected


def test_generated_page_opens_on_latest_round_without_javascript():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(java_script_enabled=False)

        def serve(route):
            url = route.request.url
            if url == "https://rounds.test/benchmarks/":
                route.fulfill(
                    path=SITE / "benchmarks/index.html", content_type="text/html"
                )
            elif url == "https://rounds.test/styles.css":
                route.fulfill(path=SITE / "styles.css", content_type="text/css")
            else:
                route.abort()

        page.route("**/*", serve)
        page.goto("https://rounds.test/benchmarks/")
        section = page.locator('[data-section="weekly"]')
        latest = _published()["weeklyRounds"][-1]
        newest = section.locator(f'[data-week="{latest["date"]}"]')
        assert newest.is_visible()
        if latest["date"] == "2026-12-18":
            assert newest.locator('[data-family="gpt"] tbody tr').count() == 9
            assert "9 reruns" in newest.locator('[data-family="gpt"] h4').inner_text()
            assert (
                "No reruns this round"
                in newest.locator('[data-family="gemini"]').inner_text()
            )
        archived = section.locator(f'[data-week="{NEW_ROUND}"]')
        assert not archived.is_visible()
        assert not section.locator('[data-week="2026-12-09"]').is_visible()
        section.get_by_text("Earlier reruns", exact=True).click()
        assert archived.is_visible()
        assert archived.locator('[data-family="claude"] tbody tr').count() == 11
        assert "11 reruns" in archived.locator('[data-family="claude"] h4').inner_text()
        assert archived.locator('[data-family="gpt"] tbody tr').count() == 4

        browser.close()
