"""Weekly publication uses model-written, edition-scoped quality assessments."""

import json
import os
import shutil
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import sync_playwright

from scripts.render_benchmarks_page import render_benchmarks_html, weekly_rounds

SITE = Path(__file__).resolve().parents[1] / "website"
SNAPSHOT = Path("data/benchmarks-support-triage.json")
DAY = "2026-12-09"


@pytest.fixture
def site(tmp_path):
    target = tmp_path / "website"
    shutil.copytree(SITE, target)
    return target


def _edition(campaign, day=DAY):
    return next(item for item in campaign["weeklyRounds"] if item["date"] == day)


def _assessment(ids):
    return {
        "summary": "Measured quality on Support Triage shifted <this week>.",
        "runs": {rid: f"Result for {rid} <em>from the model</em>." for rid in ids},
    }


@contextmanager
def _model(content, *, status=200):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send_response(status)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "model": "weekly-test-model",
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"content": json.dumps(content)},
                            }
                        ],
                    }
                ).encode()
            )

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", requests
        finally:
            server.shutdown()
            thread.join()


def test_weekly_publication_sends_observed_changes_and_persists_the_model_response(
    site,
):
    from scripts.assess_benchmark_week import publish_weekly_assessment

    campaign = json.loads((site / SNAPSHOT).read_text())
    ids = _edition(campaign)["runIds"]
    response = _assessment(ids)
    with _model(response) as (url, requests):
        updated = publish_weekly_assessment(site, DAY, url, "chosen-model")
    (request,) = requests
    assert request["model"] == "chosen-model"
    evidence = json.loads(request["messages"][-1]["content"])
    pairs = {row["id"]: row for row in evidence["comparisons"]}
    assert set(pairs) == set(ids)
    opus = pairs["claude-opus-5-5-medium-20261209t121729z"]
    assert (opus["previous"]["score"], opus["rerun"]["score"], opus["change"]) == (
        91.58,
        87.21,
        -4.37,
    )
    assert opus["previous"]["recorded"] == "2026-11-28"
    assert "card-data exposure" in " ".join(opus["newly_missed"])
    assert "password-exposure" in " ".join(opus["newly_missed"])
    assert json.loads((site / SNAPSHOT).read_text()) == updated
    assert _edition(updated)["assessment"] == dict(response, model="weekly-test-model")
    html = (site / "benchmarks/index.html").read_text()
    assert "AI quality assessment" in html
    assert "&lt;this week&gt;" in html and "<em>from the model</em>" not in html
    for rid in ids:
        assert f"Result for {rid} &lt;em&gt;from the model&lt;/em&gt;." in html


@pytest.mark.parametrize("failure", ["missing run", "extra run", "empty", "http"])
def test_failed_model_response_preserves_snapshot_and_published_page(site, failure):
    from scripts.assess_benchmark_week import publish_weekly_assessment

    original = (site / SNAPSHOT).read_bytes()
    old_page = (site / "benchmarks/index.html").read_bytes()
    ids = _edition(json.loads(original))["runIds"]
    response = _assessment(ids)
    if failure == "missing run":
        response["runs"].pop(ids[0])
    elif failure == "extra run":
        response["runs"]["foreign"] = "out of scope"
    elif failure == "empty":
        response["runs"][ids[0]] = "  "
    with _model(response, status=503 if failure == "http" else 200) as (url, _):
        with pytest.raises((ValueError, RuntimeError, OSError)):
            publish_weekly_assessment(site, DAY, url, "chosen-model")
    assert (site / SNAPSHOT).read_bytes() == original
    assert (site / "benchmarks/index.html").read_bytes() == old_page


def test_partial_and_archived_editions_render_only_their_own_assessments(site):
    from scripts.assess_benchmark_week import publish_weekly_assessment

    path = site / SNAPSHOT
    campaign = json.loads(path.read_text())
    first = _edition(campaign)
    archive = dict(_assessment(first["runIds"]), model="previous-model")
    first["assessment"] = archive
    historical = next(
        edition for edition in weekly_rounds(campaign) if edition["date"] == DAY
    )
    pairs = [
        pair
        for group in historical["families"].values()
        for pair in group["comparisons"]
    ]
    campaign.update(
        weeklyRounds=[first],
        publishedComparison=[],
        localRuntimes=[],
        notRun=[],
        runs=[
            dict(pair[key], current=key == "run")
            for pair in pairs
            for key in ("previous", "run")
        ],
    )
    run = next(r for r in campaign["runs"] if r["id"] == first["runIds"][0])
    run["current"] = False
    next_day = "2026-12-16"
    newer = dict(
        run,
        id="new-week",
        sourceRunId="source-new-week",
        current=True,
        recordedAt=next_day + "T01:00:00Z",
        status="timed-out",
        checks=dict(run["checks"], H1="failed", R1="passed"),
    )
    campaign["runs"].append(newer)
    campaign["weeklyRounds"].append({"date": next_day, "runIds": ["new-week"]})
    path.write_text(json.dumps(campaign))
    result = {
        "summary": "One timeout this week.",
        "runs": {"new-week": "The rerun timed out and has no score."},
    }
    with _model(result) as (url, requests):
        updated = publish_weekly_assessment(site, next_day, url, "chosen-model")
    (pair,) = json.loads(requests[0]["messages"][-1]["content"])["comparisons"]
    assert pair["rerun"]["score"] is None and pair["change"] is None
    assert any("R1 (robustness)" in case for case in pair["newly_passed"])
    assert any("H1 (acceptance)" in case for case in pair["newly_missed"])
    assert _edition(updated)["assessment"] == archive
    rounds = weekly_rounds(updated)
    assert rounds[0]["assessment"]["summary"] == result["summary"]
    page_html = render_benchmarks_html(updated)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            java_script_enabled=False, viewport={"width": 375, "height": 800}
        )
        page.set_content(page_html)
        current = page.locator(f'[data-week="{next_day}"]')
        assert (
            result["summary"] in current.inner_text()
            and archive["summary"] not in current.inner_text()
        )
        page.locator("summary", has_text="Earlier weekly reruns").click()
        prior = page.locator(f'[data-week="{DAY}"]')
        assert (
            archive["summary"] in prior.inner_text()
            and result["summary"] not in prior.inner_text()
        )
        browser.close()


def test_older_rounds_without_assessments_still_render_and_invalid_membership_is_reported():
    campaign = json.loads((SITE / SNAPSHOT).read_text())
    edition = _edition(campaign)
    for item in campaign["weeklyRounds"]:
        item.pop("assessment", None)
    assert "AI quality assessment" not in render_benchmarks_html(campaign)
    edition["assessment"] = dict(_assessment(edition["runIds"][:-1]), model="source")
    with pytest.raises(ValueError, match="(?i)assessment"):
        weekly_rounds(campaign)


def test_checked_in_december_assessment_is_visible_in_the_static_page():
    campaign = json.loads((SITE / SNAPSHOT).read_text())
    edition = _edition(campaign)
    saved = edition["assessment"]
    assert saved["model"].strip()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            java_script_enabled=False, viewport={"width": 375, "height": 800}
        )

        def serve(route):
            local = {
                "https://weekly.test/benchmarks/": (
                    SITE / "benchmarks/index.html",
                    "text/html",
                ),
                "https://weekly.test/styles.css": (SITE / "styles.css", "text/css"),
            }.get(route.request.url)
            if local:
                route.fulfill(path=local[0], content_type=local[1])
            else:
                route.abort()

        page.route("**/*", serve)
        page.goto("https://weekly.test/benchmarks/")
        week = page.locator(f'[data-week="{DAY}"]')
        if not week.is_visible():
            week.locator("xpath=ancestor::details/summary").click()
        assert week.get_by_role("heading", name="AI quality assessment").is_visible()
        assert saved["summary"] in week.inner_text()
        for note in saved["runs"].values():
            assert note in week.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_failed_publication_keeps_prior_html_and_snapshot(site, monkeypatch):
    from scripts.assess_benchmark_week import publish_weekly_assessment

    path = site / SNAPSHOT
    html = site / "benchmarks/index.html"
    original, old_page = path.read_bytes(), html.read_bytes()
    ids = _edition(json.loads(original))["runIds"]
    replace = os.replace
    observed = []

    def fail_agent_output(source, destination):
        if Path(destination) == site / "agents/benchmarks.json":
            observed.append(html.read_bytes())
            raise OSError("simulated output write failure")
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_agent_output)
    response = dict(_assessment(ids), summary="Transient text before write failure.")
    with _model(response) as (url, _):
        with pytest.raises(OSError, match="simulated output write failure"):
            publish_weekly_assessment(site, DAY, url, "chosen-model")
    assert len(observed) == 1 and response["summary"].encode() in observed[0]
    assert path.read_bytes() == original
    assert html.read_bytes() == old_page
