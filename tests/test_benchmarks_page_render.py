"""Behavioral tests for scripts/render_benchmarks_page.py.

The renderer turns the living maid-bench leaderboard snapshot into the static
data block of website/benchmarks/index.html: charts first, each explained
below, then collapsed full tables. These tests drive it with small synthetic
boards and read charts and tables back through an HTML parser, so they check
what a reader sees rather than how the markup is assembled.
"""

import copy
import json
import re
from html import unescape as html_unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "website" / "data" / "benchmarks-support-triage.json"
SNAPSHOT_NAME = "benchmarks-support-triage.json"
START = "<!-- benchmarks:generated:start -->"
END = "<!-- benchmarks:generated:end -->"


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
    five_hour: float | None = 10,
    weekly: float | None = 1,
    usd: float | None = 2.5,
    notes: tuple[str, ...] = (),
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
            check: ("failed" if check in failed else "passed")
            for check in ("H1", "H2", "R1", "R2")
        },
        "activeSeconds": seconds,
        "freshTokens": tokens,
        "freshTokensLowerBound": False,
        "quota": {"fiveHourPp": five_hour, "weeklyPp": weekly},
        "usd": {
            "amount": usd,
            "source": "claude-cli-list-cost" if usd is not None else None,
        },
        "notes": list(notes),
        "sourceRunId": f"source-{run_id}",
    }


def _campaign() -> dict:
    timed_out = _run(
        "e",
        "gpt",
        "Model C",
        "max",
        failed=("R2",),
        status="timed-out",
        review="implementation-review-interrupted",
        seconds=3600.0,
        tokens=50000,
        five_hour=None,
        weekly=None,
        usd=None,
        notes=("The time limit ended implementation review.",),
    )
    timed_out["freshTokensLowerBound"] = True
    return {
        "semantics": {
            "source": "Synthetic snapshot for renderer tests.",
            "refresh": "Not refreshed.",
            "freshTokens": "Lead-agent uncached input plus output.",
            "quota": "Meters differ by provider and are not comparable across clients.",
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
        "runs": [
            _run("a", "claude", "Model A", "high", seconds=600.0, tokens=100000),
            _run(
                "b",
                "gemini",
                "Model B",
                "high",
                failed=("R1",),
                review="fixed-after-final-review",
                seconds=1200.0,
                tokens=300000,
                five_hour=20,
                weekly=None,
                usd=None,
            ),
            _run(
                "c",
                "gemini",
                "Model B",
                "medium",
                failed=("H1", "R1"),
                status="quota-exhausted",
                review="none",
                attempt="first",
                current=False,
                recorded="2026-11-28T08:00:00Z",
                seconds=35.0,
                usd=None,
                notes=("The five-hour quota ran out at the baseline.",),
            ),
            _run(
                "d",
                "gemini",
                "Model B",
                "medium",
                failed=("H1",),
                attempt="retry",
                recorded="2026-11-28T09:00:00Z",
                seconds=300.5,
                usd=None,
            ),
            _run("f", "claude", "Model A", "medium", failed=("H1",), seconds=899.6),
            # g passes more checks than h but has a far lower composite (no
            # review, slow, token-heavy); i has a higher review credit than b
            # but a lower composite. Ordering must follow checks, then review
            # credit, then time, not the composite.
            _run(
                "g",
                "gpt",
                "Model C",
                "high",
                failed=("H1",),
                review="none",
                seconds=3500.0,
                tokens=900000,
            ),
            _run(
                "h",
                "gpt",
                "Model C",
                "xhigh",
                failed=("H1", "R1"),
                seconds=60.0,
                tokens=10000,
            ),
            _run(
                "i",
                "claude",
                "Model A",
                "xhigh",
                failed=("R1",),
                seconds=3900.0,
                tokens=900000,
            ),
            # a0 is an earlier completed run of Model A High that a replaced.
            # It must not count anywhere except the earlier-runs table.
            _run(
                "a0",
                "claude",
                "Model A",
                "high",
                failed=("H1", "H2", "R1", "R2"),
                current=False,
                recorded="2026-11-20T10:00:00Z",
                seconds=50.0,
            ),
            timed_out,
        ],
        "publishedComparison": [
            {
                "model": "Model B",
                "effort": "high",
                "acceptance": 2,
                "robustness": 2,
                "activeSeconds": 500.0,
                "freshTokens": 90000,
                "usd": 0.75,
                "result": "Qualified.",
                "rerunId": "b",
            }
        ],
        "notRun": [
            {
                "family": "gpt",
                "model": "Model D",
                "efforts": ["high", "xhigh"],
                "reason": "Planned but not run.",
            }
        ],
        "limits": ["Each configuration ran once."],
    }


def _visible(markup: str) -> str:
    """Visible text: tags stripped, entities decoded, whitespace collapsed."""
    return " ".join(html_unescape(re.sub(r"<[^>]+>", " ", markup)).split())


class _Tables(HTMLParser):
    """Collect every data-table as rows of whitespace-normalized cell text."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: dict[str, list[list[str]]] = {}
        self.row_ids: dict[str, list[str]] = {}
        self._table: str | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "table" and attributes.get("data-table"):
            self._table = attributes["data-table"]
            self.tables[self._table] = []
            self.row_ids[self._table] = []
        elif tag == "tr" and self._table:
            self._row = []
            if attributes.get("data-run-id"):
                self.row_ids[self._table].append(attributes["data-run-id"])
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table:
            self.tables[self._table].append(self._row)
            self._row = None
        elif tag == "table":
            self._table = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _tables(html: str) -> _Tables:
    parser = _Tables()
    parser.feed(html)
    return parser


def _column(table: list[list[str]], header: str) -> list[str]:
    index = table[0].index(header)
    return [row[index] for row in table[1:]]


def _section(html: str, name: str) -> str:
    return html.split(f'data-section="{name}"', 1)[1].split("</section>", 1)[0]


def test_validate_accepts_published_campaign_snapshot() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    campaign = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    original = copy.deepcopy(campaign)

    result = validate_benchmark_campaign(campaign)

    assert result is None
    assert campaign == original


def test_validate_rejects_inconsistent_snapshots() -> None:
    from scripts.render_benchmarks_page import validate_benchmark_campaign

    def broken(edit) -> dict:
        campaign = copy.deepcopy(_campaign())
        edit(campaign)
        return campaign

    def by_id(campaign: dict, run_id: str) -> dict:
        return next(run for run in campaign["runs"] if run["id"] == run_id)

    cases = {
        "weights": lambda c: c["scoring"]["weights"].update(tokens=3),
        "missing check": lambda c: by_id(c, "a")["checks"].pop("R2"),
        "extra check": lambda c: by_id(c, "a")["checks"].update(R9="passed"),
        "check value": lambda c: by_id(c, "a")["checks"].update(H1="skipped"),
        "status": lambda c: by_id(c, "a").update(status="abandoned"),
        "review": lambda c: by_id(c, "a").update(review="approved"),
        "family": lambda c: by_id(c, "a").update(family="mistral"),
        "duplicate id": lambda c: by_id(c, "f").update(id="a"),
        "two current runs": lambda c: by_id(c, "c").update(current=True),
        "no current run": lambda c: by_id(c, "e").update(current=False),
        "recorded date": lambda c: by_id(c, "a").update(recordedAt="2026-11-28"),
        "duplicate source run": lambda c: by_id(c, "f").update(sourceRunId="source-a"),
        "unknown rerun": lambda c: c["publishedComparison"][0].update(rerunId="z"),
        "rerun of another model": lambda c: c["publishedComparison"][0].update(
            model="Model A"
        ),
        "rerun at another effort": lambda c: c["publishedComparison"][0].update(
            effort="medium"
        ),
        "effort": lambda c: by_id(c, "a").update(effort="ultra"),
        "missing scoring": lambda c: c.pop("scoring"),
        "non-numeric weight": lambda c: c["scoring"]["weights"].update(acceptance="60"),
        "run without checks": lambda c: by_id(c, "a").pop("checks"),
        "run without active seconds": lambda c: by_id(c, "a").pop("activeSeconds"),
        "run without quota": lambda c: by_id(c, "a").pop("quota"),
        "text active seconds": lambda c: by_id(c, "a").update(activeSeconds="600"),
        "unknown attempt": lambda c: by_id(c, "a").update(attempt="third"),
        "missing semantics": lambda c: c.pop("semantics"),
        "missing limits": lambda c: c.pop("limits"),
        "zero time limit": lambda c: c["board"].update(timeLimitSeconds=0),
        "missing board": lambda c: c.pop("board"),
        "impossible updated date": lambda c: c["board"].update(updatedAt="2026-13-01"),
        "impossible recorded date": lambda c: by_id(c, "a").update(
            recordedAt="2026-00-10T10:00:00Z"
        ),
        "not-run entry already on the board": lambda c: c["notRun"][0].update(
            model="Model C", efforts=["high"]
        ),
        "not-run entry without efforts": lambda c: c["notRun"][0].update(efforts=[]),
        "not-run text entry": lambda c: c.update(notRun=["Model D, high"]),
        "not-run unknown family": lambda c: c["notRun"][0].update(family="gtp"),
        "fractional tokens": lambda c: by_id(c, "a").update(freshTokens=1234.5),
        "review credit above the review weight": lambda c: c["scoring"][
            "reviewCredits"
        ].update(ready=12),
        "no zero review credit": lambda c: c["scoring"]["reviewCredits"].update(none=1),
        "zero review weight": lambda c: (
            c["scoring"]["weights"].update(review=0, duration=16),
            c["scoring"].update(
                reviewCredits={key: 0 for key in c["scoring"]["reviewCredits"]}
            ),
        ),
        "no runs": lambda c: c.update(runs=[], publishedComparison=[]),
        "not-a-number usd": lambda c: by_id(c, "a")["usd"].update(amount=float("nan")),
        "fractional token reference": lambda c: c["scoring"].update(
            tokenReference=200000.0
        ),
        "current run older than a replaced one": lambda c: by_id(c, "c").update(
            recordedAt="2026-11-29T08:00:00Z"
        ),
        "missing token reference": lambda c: c["scoring"].pop("tokenReference"),
        "text published total": lambda c: c["publishedComparison"][0].update(
            acceptance="2"
        ),
        "no robustness checks": lambda c: [
            check.update(kind="acceptance") for check in c["checks"]
        ],
    }

    validate_benchmark_campaign(_campaign())
    for name, edit in cases.items():
        with pytest.raises(ValueError):
            validate_benchmark_campaign(broken(edit))
            pytest.fail(f"accepted an inconsistent snapshot: {name}")


def test_hidden_check_totals_counts_passed_acceptance_and_robustness() -> None:
    from scripts.render_benchmarks_page import hidden_check_totals

    campaign = _campaign()
    runs = {run["id"]: run for run in campaign["runs"]}

    assert hidden_check_totals(runs["a"], campaign["checks"]) == (2, 2)
    assert hidden_check_totals(runs["b"], campaign["checks"]) == (2, 1)
    assert hidden_check_totals(runs["c"], campaign["checks"]) == (1, 1)


def test_composite_score_applies_published_weights() -> None:
    from scripts.render_benchmarks_page import composite_score

    synthetic = _campaign()
    run = synthetic["runs"][0]
    published = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    published_runs = {run["id"]: run for run in published["runs"]}

    # 60 + 20 + 10 (ready) + 6 x (1 - 600/3600) + 4 x 200000 / 300000
    assert composite_score(run, synthetic) == pytest.approx(97.6667, abs=1e-4)
    # The campaign workbook's published composites.
    assert composite_score(published_runs["claude-opus-medium"], published) == (
        pytest.approx(91.58, abs=0.005)
    )
    assert composite_score(published_runs["gpt-6-1-terra-max"], published) == (
        pytest.approx(74.27, abs=0.005)
    )


def test_composite_score_reads_reference_and_time_limit_from_snapshot() -> None:
    from scripts.render_benchmarks_page import composite_score

    campaign = _campaign()
    campaign["scoring"]["weights"] = {
        "acceptance": 50,
        "robustness": 25,
        "review": 15,
        "duration": 5,
        "tokens": 5,
    }
    campaign["scoring"]["tokenReference"] = 100000
    campaign["board"]["timeLimitSeconds"] = 1200
    run = campaign["runs"][0]

    # 50 + 25 + 10 (ready) + 5 x (1 - 600/1200) + 5 x 100000 / 200000
    assert composite_score(run, campaign) == pytest.approx(90.0, abs=1e-9)


def test_composite_score_gives_no_time_credit_past_the_limit() -> None:
    from scripts.render_benchmarks_page import composite_score

    campaign = _campaign()
    run = copy.deepcopy(campaign["runs"][0])
    run["activeSeconds"] = 5000.0

    # 60 + 20 + 10 + 0 time credit + 4 x 200000 / 300000
    assert composite_score(run, campaign) == pytest.approx(92.6667, abs=1e-4)


def test_order_completed_runs_sorts_by_checks_review_then_time() -> None:
    from scripts.render_benchmarks_page import order_completed_runs

    ordered = order_completed_runs(_campaign())

    # a passes 4/4. d, f, and i pass 3/4 with a Ready review, fastest first;
    # b and g pass 3/4 with lower review credits; h passes 2/4. Composite
    # order would be a, b, i, d, f, h, g. c and e did not complete.
    assert [run["id"] for run in ordered] == ["a", "d", "f", "i", "b", "g", "h"]


def test_render_lists_completed_runs_with_raw_counts_before_composite() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    parsed = _tables(render_benchmarks_html(_campaign()))
    table = parsed.tables["completed"]
    header = table[0]

    assert parsed.row_ids["completed"] == ["a", "d", "f", "i", "b", "g", "h"]
    assert header == [
        "Model",
        "Client",
        "Effort",
        "Acceptance",
        "Robustness",
        "Hidden total",
        "Missed checks",
        "Review",
        "Active time",
        "Fresh tokens",
        "5-hour quota",
        "Weekly quota",
        "USD",
        "Composite /100",
    ]
    assert _column(table, "Model") == [
        "Model A",
        "Model B",
        "Model A",
        "Model A",
        "Model B",
        "Model C",
        "Model C",
    ]
    assert _column(table, "Client")[0] == "Claude Code"
    assert _column(table, "Effort") == [
        "High",
        "Medium",
        "Medium",
        "XHigh",
        "High",
        "High",
        "XHigh",
    ]
    assert _column(table, "Acceptance") == [
        "2/2",
        "1/2",
        "1/2",
        "2/2",
        "2/2",
        "1/2",
        "1/2",
    ]
    assert _column(table, "Robustness") == [
        "2/2",
        "2/2",
        "2/2",
        "1/2",
        "1/2",
        "2/2",
        "1/2",
    ]
    assert _column(table, "Hidden total") == [
        "4/4",
        "3/4",
        "3/4",
        "3/4",
        "3/4",
        "3/4",
        "2/4",
    ]
    assert _column(table, "Missed checks") == [
        "None",
        "H1",
        "H1",
        "R1",
        "R1",
        "H1",
        "H1, R1",
    ]
    assert _column(table, "Review")[4] == "Fixed after final review"
    assert _column(table, "Review")[5] == "No completed review"
    # Seconds round half up to a whole second; minutes do not wrap at 60.
    assert _column(table, "Active time")[0] == "10m 00s"
    assert _column(table, "Active time")[1] == "5m 01s"
    assert _column(table, "Active time")[2] == "15m 00s"
    assert _column(table, "Active time")[3] == "65m 00s"
    assert _column(table, "Fresh tokens")[0] == "100,000"
    assert _column(table, "Composite /100")[0] == "97.67"
    assert _column(table, "Composite /100")[3] == "80.73"


def test_render_keeps_incomplete_runs_in_a_separate_unranked_table() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    parsed = _tables(html)
    table = parsed.tables["incomplete"]
    incomplete = _section(html, "incomplete")

    # Only current runs that did not finish; earlier attempts live elsewhere.
    assert parsed.row_ids["incomplete"] == ["e"]
    assert "e" not in parsed.row_ids["completed"]
    assert table[0] == [
        "Model",
        "Client",
        "Effort",
        "How it ended",
        "Acceptance",
        "Robustness",
        "Hidden total",
        "Missed checks",
        "Review",
        "Active time",
        "Fresh tokens",
        "5-hour quota",
        "Weekly quota",
        "USD",
    ]
    assert _column(table, "How it ended") == ["Timed out"]
    assert _column(table, "Hidden total") == ["3/4"]
    assert "The time limit ended implementation review." in incomplete
    # The untouched baseline passes H2 and R2.
    baseline_note = incomplete.split('data-note="baseline"', 1)[1].split("</p>", 1)[0]
    assert "2/4" in baseline_note
    assert "baseline" in baseline_note


def test_render_shows_missing_quota_and_usd_as_not_reported() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign()
    html = render_benchmarks_html(campaign)
    parsed = _tables(html)
    completed = parsed.tables["completed"]
    incomplete = parsed.tables["incomplete"]
    row_b = parsed.row_ids["completed"].index("b")
    row_a = parsed.row_ids["completed"].index("a")
    row_e = parsed.row_ids["incomplete"].index("e")

    assert _column(completed, "5-hour quota")[row_b] == "20 pp"
    assert _column(completed, "Weekly quota")[row_b] == "not reported"
    assert _column(completed, "USD")[row_b] == "not reported"
    assert _column(completed, "USD")[row_a] == "$2.50"
    assert _column(incomplete, "5-hour quota")[row_e] == "not reported"
    assert _column(incomplete, "Fresh tokens")[row_e] == "at least 50,000"
    for caveat in campaign["semantics"].values():
        if caveat in (
            campaign["semantics"]["source"],
            campaign["semantics"]["refresh"],
        ):
            continue
        assert caveat in html
    assert ">0 pp<" not in html
    assert "$0.00" not in html


def test_render_prints_scoring_weights_and_review_credits() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    scoring = _visible(_section(html, "scoring"))
    credits = _tables(html).tables["review-credits"]

    for weight in (
        "Acceptance 60%",
        "Robustness 20%",
        "Subagent review 10%",
        "Active time 6%",
        "Lead-agent tokens 4%",
    ):
        assert weight in scoring
    assert credits[1:] == [
        ["Ready", "10"],
        ["Ready, invalid journal", "8"],
        ["Fixed after final review", "8"],
        ["Final review requested changes", "5"],
        ["Implementation review interrupted", "5"],
        ["Plan review only", "2"],
        ["No completed review", "0"],
    ]


def test_render_uses_snapshot_weights_and_review_credits() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign()
    campaign["scoring"]["weights"].update(acceptance=50, robustness=30)
    credits = campaign["scoring"]["reviewCredits"]
    campaign["scoring"]["reviewCredits"] = {
        "none": credits["none"],
        **{key: value for key, value in credits.items() if key != "none"},
    }
    campaign["scoring"]["weights"].update(review=9, duration=7)
    campaign["scoring"]["reviewCredits"]["ready"] = 9

    html = render_benchmarks_html(campaign)
    parsed = _tables(html)
    scoring = _visible(_section(html, "scoring"))

    assert "Acceptance 50%" in scoring
    assert "Robustness 30%" in scoring
    assert "Acceptance 60%" not in scoring
    assert parsed.tables["review-credits"][0] == ["Review outcome", "Credit /9"]
    # Rows follow the snapshot's reviewCredits order.
    assert parsed.tables["review-credits"][1] == ["No completed review", "0"]
    assert parsed.tables["review-credits"][2] == ["Ready", "9"]
    # 50 + 30 + 9 + 7 x (1 - 600/3600) + 4 x 200000 / 300000
    assert _column(parsed.tables["completed"], "Composite /100")[0] == "97.50"


def test_render_lists_every_check_with_description_and_pass_count() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    table = _tables(render_benchmarks_html(_campaign())).tables["checks"]

    assert table[1:] == [
        ["H1", "Acceptance", "First acceptance check.", "Fail", "3/7"],
        ["H2", "Acceptance", "Second acceptance check.", "Pass", "7/7"],
        ["R1", "Robustness", "First robustness check.", "Fail", "4/7"],
        ["R2", "Robustness", "Second robustness check.", "Pass", "7/7"],
    ]


def test_render_family_matrix_shows_current_run_per_model_and_effort() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    tables = _tables(render_benchmarks_html(_campaign())).tables
    gemini = tables["family-gemini"]
    claude = tables["family-claude"]
    gpt = tables["family-gpt"]

    assert gemini[0] == ["Effort", "Model B"]
    assert [row[0] for row in gemini[1:]] == ["Medium", "High"]
    medium_cell = gemini[1][1]
    assert medium_cell.startswith("3/4")
    assert "2/4" not in medium_cell
    assert gemini[2][1].startswith("3/4")
    assert "Fixed after final review" in gemini[2][1]
    assert claude[0] == ["Effort", "Model A"]
    assert [row[0] for row in claude[1:]] == ["Medium", "High", "XHigh"]
    assert claude[1][1].startswith("3/4") and claude[2][1].startswith("4/4")
    assert claude[3][1].startswith("3/4") and "65m 00s" in claude[3][1]
    assert [row[0] for row in gpt[1:]] == ["High", "XHigh", "Max"]
    assert "No completed review" in gpt[1][1]
    assert gpt[3][1].startswith("3/4")
    assert "Timed out" in gpt[3][1]


def test_render_compares_published_no_review_runs_with_reruns() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    table = _tables(render_benchmarks_html(_campaign())).tables["published-comparison"]

    assert table[0] == [
        "Model",
        "Effort",
        "Published, no subagent review",
        "Reviewed rerun",
        "Change",
        "Published result",
    ]
    assert table[1] == ["Model B", "High", "4/4", "3/4", "−1", "Qualified."]


def test_render_lists_not_run_configurations_and_limits() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    not_run = html.split('data-list="not-run"', 1)[1].split("</ul>", 1)[0]
    limits = html.split('data-list="limits"', 1)[1].split("</ul>", 1)[0]

    def items(markup: str) -> list[str]:
        return [_visible(item) for item in re.findall(r"<li[^>]*>(.*?)</li>", markup)]

    assert items(not_run) == ["Model D: High, XHigh. Planned but not run."]
    assert items(limits) == ["Each configuration ran once."]


def test_render_escapes_snapshot_text() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    hostile = '<i data-x="1">x</i> & more'
    campaign = _campaign()
    # g is the only run of its configuration, so renaming it stays consistent.
    g = next(run for run in campaign["runs"] if run["id"] == "g")
    g["model"] = hostile
    g["client"] = hostile
    campaign["runs"][2]["notes"] = [hostile]
    campaign["checks"][0]["description"] = hostile
    # Check ids reach chart labels, notes, and tables too.
    for run in campaign["runs"]:
        run["checks"]['<i data-x="1">H1</i> & more'] = run["checks"].pop("H1")
    campaign["checks"][0]["id"] = '<i data-x="1">H1</i> & more'
    campaign["publishedComparison"][0]["result"] = hostile
    campaign["notRun"][0]["reason"] = hostile
    campaign["limits"] = [hostile]
    for key in ("freshTokens", "quota", "usd"):
        campaign["semantics"][key] = hostile

    html = render_benchmarks_html(campaign)

    assert "<i " not in html
    assert "&lt;i data-x" in html
    assert "& more" not in html
    assert "&amp; more" in html


class _TableStructure(HTMLParser):
    """Record each table's enclosing region, caption, and header-cell scopes."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict] = []
        self._stack: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "table":
            region = next(
                (
                    found
                    for name, found in reversed(self._stack)
                    if found.get("role") == "region"
                ),
                None,
            )
            self.tables.append({"region": region, "captions": 0, "th_scopes": []})
        elif tag == "caption" and self.tables:
            self.tables[-1]["captions"] += 1
        elif tag == "th" and self.tables:
            self.tables[-1]["th_scopes"].append(attributes.get("scope"))
        self._stack.append((tag, attributes))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break


def test_render_wraps_tables_in_labelled_scroll_regions() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    parser = _TableStructure()
    parser.feed(render_benchmarks_html(_campaign()))

    assert len(parser.tables) >= 6
    for table in parser.tables:
        region = table["region"]
        assert region is not None, table
        assert region.get("tabindex") == "0", region
        assert (region.get("aria-label") or "").strip(), region
        assert table["captions"] == 1, table
        assert table["th_scopes"], table
        assert all(scope in ("col", "row") for scope in table["th_scopes"]), table


class _Marks(HTMLParser):
    """Collect chart marks: elements carrying data-run-id or data-check-id
    inside a data-chart container, with their class, style, and title."""

    def __init__(self) -> None:
        super().__init__()
        self.charts: dict[str, list[dict[str, str | None]]] = {}
        self._chart: str | None = None
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if attributes.get("data-chart"):
            self._chart = attributes["data-chart"]
            self.charts[self._chart] = []
            self._depth = 1
            return
        if self._chart is None:
            return
        if tag not in ("br", "img", "input", "meta", "link", "hr"):
            self._depth += 1
        if "class" in attributes:
            self.charts[self._chart].append({"tag": tag, **attributes})

    def handle_endtag(self, tag: str) -> None:
        if self._chart is None:
            return
        self._depth -= 1
        if self._depth == 0:
            self._chart = None


def _marks(html: str) -> dict[str, list[dict[str, str | None]]]:
    parser = _Marks()
    parser.feed(html)
    return parser.charts


def _with_class(marks: list[dict], name: str) -> list[dict]:
    return [mark for mark in marks if name in (mark.get("class") or "").split()]


def _tip(mark: dict) -> dict:
    """The structured tooltip a chart mark carries in data-tip."""
    raw = mark.get("data-tip")
    assert raw, mark
    return json.loads(raw)


def _tip_text(mark: dict) -> str:
    return json.dumps(_tip(mark), ensure_ascii=False)


def _percent(style: str | None, prop: str) -> float:
    match = re.search(rf"(?:^|;)\s*{prop}:\s*([\d.]+)%", style or "")
    assert match, (prop, style)
    return float(match.group(1))


def test_current_runs_returns_one_run_per_configuration_in_snapshot_order() -> None:
    from scripts.render_benchmarks_page import current_runs

    ids = [run["id"] for run in current_runs(_campaign())]

    assert ids == ["a", "b", "d", "f", "g", "h", "i", "e"]


def test_render_summary_reports_counts_dates_and_last_update() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    summary = html.split('data-section="summary"', 1)[1].split("</section>", 1)[0]
    text = _visible(summary)

    assert 'id="synthetic"' in html.split('data-section="summary"', 1)[0][-300:]
    # Three models across eight current configurations; ten recorded runs.
    assert "3 models" in text
    assert "8 model and effort configurations" in text
    assert "10 recorded runs" in text
    assert '<time datetime="2026-11-20">' in summary
    assert '<time datetime="2026-11-28">' in summary
    assert '<time datetime="2026-12-03">' in summary
    assert "Last updated" in text
    # Stat tiles lead the summary with the top score and completion count.
    assert "4/4 top score, reached by 1 of 7 runs" in text
    assert "7 of 8 current runs completed the workflow" in text
    assert "Dec 3, 2026" in text


def test_render_hidden_checks_chart_draws_one_bar_per_current_completed_run() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    marks = _marks(html)["hidden-checks"]
    rows = _with_class(marks, "bench-bar-row")
    bars = _with_class(marks, "bench-bar")

    # Same order as the completed table; a0 (replaced), c and e are absent.
    assert [row["data-run-id"] for row in rows] == ["a", "d", "f", "i", "b", "g", "h"]
    assert [row["data-family"] for row in rows] == [
        "claude",
        "gemini",
        "claude",
        "claude",
        "gemini",
        "gpt",
        "gpt",
    ]
    assert [_percent(bar["style"], "width") for bar in bars] == [
        100.0,
        75.0,
        75.0,
        75.0,
        75.0,
        75.0,
        50.0,
    ]
    assert all(_tip(row)["title"] for row in rows)
    legend = _visible(
        html.split('data-chart="hidden-checks"', 1)[1].split("</figure>", 1)[0]
    )
    for family in ("Claude", "Gemini", "GPT"):
        assert family in legend
    assert "4/4" in legend and "2/4" in legend
    # The untouched baseline (H2 and R2 pass) is marked for reference.
    assert "Untouched baseline (2/4)" in legend
    assert 'style="--baseline: 50.00%"' in html


def _criteria_chart(html: str) -> str:
    return html.split('data-chart="criteria"', 1)[1].split("</figure>", 1)[0]


def test_render_criteria_chart_draws_one_line_per_completed_run() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    marks = _marks(html)["criteria"]
    lines = _with_class(marks, "bench-line")

    # Drawn in reverse board order so the leading runs sit on top.
    assert [line["data-run-id"] for line in lines] == [
        "h",
        "g",
        "b",
        "i",
        "f",
        "d",
        "a",
    ]
    assert lines[-1]["data-family"] == "claude"
    assert [m.get("data-column") for m in _with_class(marks, "bench-axis-name")] == [
        "acceptance",
        "robustness",
        "review",
        "duration",
        "tokens",
        "composite",
    ]


def test_render_criteria_chart_scales_every_column_so_up_is_better() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    lines = {
        line["data-run-id"]: line
        for line in _with_class(
            _marks(render_benchmarks_html(_campaign()))["criteria"], "bench-line"
        )
    }

    # a: 2/2 acceptance, 2/2 robustness, Ready (10/10), 10 of 60 minutes,
    # 100,000 of a 900,000-token axis (the most tokens plotted), composite
    # 97.67. y runs 0 (top, better) to 100 (bottom); columns sit at even x.
    assert lines["a"]["d"] == (
        "M 0.00 0.00 L 20.00 0.00 L 40.00 0.00 L 60.00 16.67 L 80.00 11.11 "
        "L 100.00 2.33"
    )
    # i ran 65 minutes, past the 60-minute limit: clamped to the bottom.
    assert lines["i"]["d"].split(" L ")[3] == "60.00 100.00"
    # g has no completed review: zero credit at the bottom of that column.
    assert lines["g"]["d"].split(" L ")[2] == "40.00 100.00"


def test_render_criteria_chart_labels_axes_and_lists_every_run() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    chart = _criteria_chart(html)
    text = _visible(chart)
    marks = _marks(html)["criteria"]
    buttons = _with_class(marks, "bench-run-toggle")

    for label in (
        "Acceptance",
        "Robustness",
        "Review credit",
        "Active time",
        "Fresh tokens",
        "Composite",
    ):
        assert label in text
    # Axis ends: time and tokens are inverted so fewer sits at the top.
    assert "0m" in text and "60m" in text
    assert "900K" in text
    assert [b["data-run-id"] for b in buttons] == ["a", "d", "f", "i", "b", "g", "h"]
    assert all(b["tag"] == "button" for b in buttons)
    assert "Model A · High" in text and "97.67" in text
    assert html.index('data-chart="criteria"') < html.index(
        'data-chart="hidden-checks"'
    )
    notes = _visible(html.split('data-notes="criteria"', 1)[1].split("</div>", 1)[0])
    assert "up is better" in notes
    assert "Highest composite: Model A, High (97.67)" in notes


def test_render_time_chart_places_runs_by_time_and_checks() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))["time"]
    dots = {dot["data-run-id"]: dot for dot in _with_class(marks, "bench-dot")}

    assert sorted(dots) == ["a", "b", "d", "f", "g", "h", "i"]
    # x: active seconds over the larger of the time limit (3600) and the
    # slowest plotted run (i, 3900); y: hidden total between the untouched
    # baseline (2/4) and all checks (4/4).
    assert _percent(dots["a"]["style"], "left") == pytest.approx(
        600 / 3900 * 100, abs=0.01
    )
    assert _percent(dots["i"]["style"], "left") == pytest.approx(100.0, abs=0.01)
    assert _percent(dots["a"]["style"], "bottom") == pytest.approx(100.0, abs=0.01)
    assert _percent(dots["d"]["style"], "bottom") == pytest.approx(50.0, abs=0.01)
    assert _percent(dots["h"]["style"], "bottom") == pytest.approx(0.0, abs=0.01)
    assert dots["a"]["data-family"] == "claude"
    assert _tip(dots["a"])["title"] == "Model A · High"


def test_render_check_chart_shows_pass_rate_per_check() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    marks = _marks(html)["checks"]
    rows = _with_class(marks, "bench-bar-row")
    bars = _with_class(marks, "bench-bar")
    chart = _visible(html.split('data-chart="checks"', 1)[1].split("</figure>", 1)[0])

    assert [row["data-check-id"] for row in rows] == ["H1", "H2", "R1", "R2"]
    # Checks the untouched baseline already passes are marked, so a full bar
    # is not read as an agent achievement.
    assert [row["data-baseline"] for row in rows] == ["fail", "pass", "fail", "pass"]
    assert "Already passed by the untouched baseline" in chart
    # Among the seven current completed runs (a0 and c excluded).
    assert [_percent(bar["style"], "width") for bar in bars] == pytest.approx(
        [3 / 7 * 100, 100.0, 4 / 7 * 100, 100.0], abs=0.01
    )
    assert "3/7" in chart and "First acceptance check." in chart


def test_render_published_chart_connects_published_and_rerun_scores() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))["published"]
    rows = _with_class(marks, "bench-dumbbell-row")
    before = _with_class(marks, "bench-dumbbell-from")
    after = _with_class(marks, "bench-dumbbell-to")

    assert [row["data-rerun-id"] for row in rows] == ["b"]
    assert _percent(before[0]["style"], "left") == pytest.approx(100.0, abs=0.01)
    assert _percent(after[0]["style"], "left") == pytest.approx(75.0, abs=0.01)
    assert "4/4" in _tip_text(rows[0])
    assert "3/4" in _tip_text(rows[0])
    assert "bench-dumbbell-same" not in (rows[0].get("class") or "")


def test_render_published_chart_marks_unchanged_scores() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign()
    campaign["publishedComparison"][0].update(acceptance=2, robustness=1)

    marks = _marks(render_benchmarks_html(campaign))["published"]
    row = _with_class(marks, "bench-dumbbell-row")[0]

    # Equal scores would hide one marker under the other; the row says so.
    assert "bench-dumbbell-same" in (row.get("class") or "").split()
    assert "unchanged" in _tip_text(row)


def test_render_explains_each_chart_below_it() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())

    for chart in ("criteria", "hidden-checks", "time", "checks", "published"):
        after = html.split(f'data-chart="{chart}"', 1)[1].split("</figure>", 1)[1]
        notes = after.split('data-notes="', 1)
        assert notes[0].strip() == "" or notes[0].lstrip().startswith("<div"), chart
        assert notes[1].startswith(f'{chart}"'), chart
    hidden = _visible(
        html.split('data-notes="hidden-checks"', 1)[1].split("</div>", 1)[0]
    )
    timing = _visible(html.split('data-notes="time"', 1)[1].split("</div>", 1)[0])
    # Generated facts, so they stay true when runs are added.
    assert "1 of 7 completed runs passed 4/4" in hidden
    assert "Missed most often: H1 (passed by 3 of 7)" in hidden
    assert "Each bar is a single run" in hidden
    assert "Fastest run at the top score: Model A, High, 10m 00s" in timing


def test_render_collapses_full_tables_into_details() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    charts_end = max(
        html.index(f'data-chart="{c}"')
        for c in ("hidden-checks", "time", "checks", "published")
    )
    details = html.index("<details")

    assert details > charts_end
    inside = html[details : html.index("</details>")]
    for table in (
        "completed",
        "incomplete",
        "earlier",
        "checks",
        "review-credits",
        "published-comparison",
    ):
        assert f'data-table="{table}"' in inside, table
    assert "<summary>" in inside
    assert html.index('data-list="limits"') > html.index("</details>")


def test_render_earlier_runs_table_lists_replaced_runs_and_first_attempts() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    parsed = _tables(html)
    table = parsed.tables["earlier"]
    earlier = _section(html, "earlier")

    assert parsed.row_ids["earlier"] == ["c", "a0"]
    assert table[0] == [
        "Model",
        "Client",
        "Effort",
        "Recorded",
        "How it ended",
        "Hidden total",
        "Review",
        "Active time",
        "Replaced by run of",
    ]
    assert _column(table, "Recorded") == ["2026-11-28", "2026-11-20"]
    assert _column(table, "How it ended") == ["Quota exhausted", "Completed"]
    assert _column(table, "Hidden total") == ["2/4", "0/4"]
    assert _column(table, "Replaced by run of") == ["2026-11-28", "2026-11-28"]
    assert "The five-hour quota ran out at the baseline." in earlier
    assert "a0" not in parsed.row_ids["completed"]


def _write_site(website: Path, campaign: dict, page: str) -> Path:
    (website / "data").mkdir(parents=True)
    (website / "benchmarks").mkdir()
    (website / "data" / SNAPSHOT_NAME).write_text(
        json.dumps(campaign, indent=2) + "\n", encoding="utf-8"
    )
    page_path = website / "benchmarks" / "index.html"
    page_path.write_text(page, encoding="utf-8")
    return page_path


def test_update_benchmarks_page_rewrites_only_the_generated_block(
    tmp_path: Path,
) -> None:
    from scripts.render_benchmarks_page import (
        render_benchmarks_html,
        update_benchmarks_page,
    )

    campaign = _campaign()
    prefix = "<html><body><h1>Hand-written intro</h1>\n"
    suffix = "\n<footer>Hand-written footer</footer></body></html>\n"
    page_path = _write_site(
        tmp_path, campaign, f"{prefix}{START}\n<p>stale</p>\n{END}{suffix}"
    )

    returned = update_benchmarks_page(tmp_path)
    page = page_path.read_text(encoding="utf-8")

    assert returned == campaign
    assert page.startswith(prefix + START)
    assert page.endswith(END + suffix)
    block = page.split(START, 1)[1].split(END, 1)[0]
    assert block.strip() == render_benchmarks_html(campaign).strip()
    assert "stale" not in page


def test_update_benchmarks_page_leaves_page_untouched_on_failure(
    tmp_path: Path,
) -> None:
    from scripts.render_benchmarks_page import update_benchmarks_page

    invalid = _campaign()
    invalid["scoring"]["weights"]["review"] = 11
    cases = {
        "invalid snapshot": (invalid, f"<p>a</p>{START}<p>old</p>{END}"),
        "missing markers": (_campaign(), "<p>no markers here</p>"),
        "repeated markers": (
            _campaign(),
            f"{START}<p>one</p>{END}{START}<p>two</p>{END}",
        ),
        "end marker before start": (_campaign(), f"{END}<p>old</p>{START}"),
    }

    for name, (campaign, original) in cases.items():
        website = tmp_path / name.replace(" ", "-")
        page_path = _write_site(website, campaign, original)

        with pytest.raises(ValueError):
            update_benchmarks_page(website)
            pytest.fail(f"updated the page despite: {name}")

        assert page_path.read_text(encoding="utf-8") == original, name


def _figure_markup(html: str, chart: str) -> str:
    return html.split(f'data-chart="{chart}"', 1)[1].split("</figure>", 1)[0]


_CHARTS = ("criteria", "hidden-checks", "time", "checks", "published")


def test_render_charts_carry_no_native_tooltips() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    marks = _marks(html)

    # Native title tooltips appear only after a delay; the page draws its own.
    for chart in _CHARTS:
        figure = _figure_markup(html, chart)
        assert " title=" not in figure, chart
        assert "<title>" not in figure, chart
        assert all("title" not in mark for mark in marks[chart]), chart


def test_render_run_marks_carry_structured_tooltips() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))
    composite_tip = {
        "title": "Model A · High",
        "subtitle": "Claude Code",
        "lead": {"value": "97.67", "label": "composite /100"},
        "rows": [
            ["Acceptance", "2/2"],
            ["Robustness", "2/2"],
            ["Review", "Ready"],
            ["Active time", "10m 00s"],
            ["Fresh tokens", "100,000"],
        ],
    }

    criteria = [m for m in marks["criteria"] if m.get("data-run-id") == "a"]
    for name in ("bench-line", "bench-hit", "bench-run-toggle"):
        (mark,) = _with_class(criteria, name)
        assert _tip(mark) == composite_tip, name
    (row,) = [
        r
        for r in _with_class(marks["hidden-checks"], "bench-bar-row")
        if r["data-run-id"] == "a"
    ]
    assert _tip(row) == {
        "title": "Model A · High",
        "subtitle": "Claude Code",
        "lead": {"value": "4/4", "label": "hidden checks"},
        "rows": [
            ["Acceptance", "2/2"],
            ["Robustness", "2/2"],
            ["Missed checks", "None"],
            ["Review", "Ready"],
            ["Active time", "10m 00s"],
        ],
    }
    (dot,) = [
        d for d in _with_class(marks["time"], "bench-dot") if d["data-run-id"] == "a"
    ]
    assert _tip(dot) == {
        "title": "Model A · High",
        "subtitle": "Claude Code",
        "lead": {"value": "4/4", "label": "hidden checks"},
        "rows": [
            ["Active time", "10m 00s"],
            ["Review", "Ready"],
            ["Composite", "97.67"],
        ],
    }


def test_render_check_and_published_marks_carry_structured_tooltips() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))
    check = _with_class(marks["checks"], "bench-bar-row")[0]
    published = _with_class(marks["published"], "bench-dumbbell-row")[0]

    # H1 passed by 3 of the 7 current completed runs: 42.86%, shown whole.
    assert _tip(check) == {
        "title": "H1",
        "subtitle": "First acceptance check.",
        "lead": {"value": "3/7", "label": "completed runs passed it"},
        "rows": [
            ["Kind", "Acceptance"],
            ["Pass rate", "43%"],
            ["Untouched baseline", "Fails"],
        ],
    }
    assert _tip(published) == {
        "title": "Model B · High",
        "subtitle": "Antigravity CLI",
        "lead": {"value": "4 → 3", "label": "hidden checks"},
        "rows": [
            ["Published, no subagent review", "4/4"],
            ["Reviewed rerun", "3/4"],
            ["Change", "−1"],
        ],
    }


def test_render_tooltips_escape_snapshot_text() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    campaign = _campaign()
    # Rename run a and a0, the earlier run it replaced, so the board stays valid.
    for run in campaign["runs"]:
        if run["id"] in ("a", "a0"):
            run["model"] = 'Model "A" <b>'

    html = render_benchmarks_html(campaign)
    marks = _marks(html)
    (row,) = [
        r
        for r in _with_class(marks["hidden-checks"], "bench-bar-row")
        if r["data-run-id"] == "a"
    ]

    assert _tip(row)["title"] == 'Model "A" <b> · High'
    assert "<b>" not in _figure_markup(html, "hidden-checks")


_EXPECTED_TOGGLES = {
    "criteria": [("family", "claude"), ("family", "gemini"), ("family", "gpt")]
    + [("run-id", run) for run in ("a", "d", "f", "i", "b", "g", "h")],
    "hidden-checks": [("family", "claude"), ("family", "gemini"), ("family", "gpt")],
    "time": [("family", "claude"), ("family", "gemini"), ("family", "gpt")],
    "checks": [("baseline", "fail"), ("baseline", "pass")],
    "published": [("series", "published"), ("series", "rerun")],
}


def test_render_legends_sit_below_each_plot_as_series_toggles() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    html = render_benchmarks_html(_campaign())
    marks = _marks(html)

    for chart, expected in _EXPECTED_TOGGLES.items():
        toggles = [m for m in marks[chart] if m.get("data-toggle-attr")]
        series = _with_class(marks[chart], "bench-mark")
        assert all(t["tag"] == "button" for t in toggles), chart
        assert all(t.get("type") == "button" for t in toggles), chart
        # Inert until the page script enables them: no focusable dead buttons.
        assert all("disabled" in t for t in toggles), chart
        assert [
            (t["data-toggle-attr"], t["data-toggle-value"]) for t in toggles
        ] == expected, chart
        # Every toggle controls at least one mark, and every mark has a toggle.
        for toggle in toggles:
            attribute = "data-" + toggle["data-toggle-attr"]
            assert any(
                m.get(attribute) == toggle["data-toggle-value"] for m in series
            ), (chart, toggle)
        for mark in series:
            assert any(
                mark.get("data-" + t["data-toggle-attr"]) == t["data-toggle-value"]
                for t in toggles
            ), (chart, mark)
        # The legend follows the plot: it is read after the marks it labels.
        figure = _figure_markup(html, chart)
        assert figure.index('class="bench-legend') > figure.rindex("bench-mark"), chart


def test_render_published_markers_are_series_marks() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))["published"]

    (before,) = _with_class(marks, "bench-dumbbell-from")
    (after,) = _with_class(marks, "bench-dumbbell-to")
    assert "bench-mark" in before["class"].split()
    assert before["data-series"] == "published"
    assert "bench-mark" in after["class"].split()
    assert after["data-series"] == "rerun"


def test_render_criteria_chart_marks_each_runs_value_on_every_column() -> None:
    from scripts.render_benchmarks_page import render_benchmarks_html

    marks = _marks(render_benchmarks_html(_campaign()))["criteria"]
    vertices = _with_class(marks, "bench-vertex")
    line = {m["data-run-id"]: m for m in _with_class(marks, "bench-line")}["a"]

    assert len(vertices) == 7 * 6
    own = [v for v in vertices if v["data-run-id"] == "a"]
    assert all(v["data-family"] == "claude" for v in own)
    points = [
        tuple(float(n) for n in point.split()) for point in line["d"][2:].split(" L ")
    ]
    assert [
        (_percent(v["style"], "left"), _percent(v["style"], "top")) for v in own
    ] == pytest.approx(points, abs=0.01)
