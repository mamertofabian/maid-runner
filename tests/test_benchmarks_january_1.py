import json
from pathlib import Path


def test_january_1_astra_reruns() -> None:
    snapshot = json.loads(
        Path("website/data/benchmarks-support-triage.json").read_text()
    )
    edition = next(
        (e for e in snapshot["weeklyRounds"] if e["date"] == "2027-01-01"), None
    )
    assert edition and edition["assessment"]["summary"]
    runs = {r["id"]: r for r in snapshot["runs"]}
    astra = [
        runs[key] for key in edition["runIds"] if runs[key]["model"] == "GPT-6.3 Astra"
    ]
    expected = {
        "low": ("143940", 14),
        "medium": ("144427", 13),
        "high": ("154218", 13),
        "xhigh": ("145153", 14),
        "max": ("155921", 14),
    }
    assert len(astra) == len(expected)
    assert {run["effort"] for run in astra} == set(expected)
    for run in astra:
        effort = run["effort"]
        stamp, passed = expected[effort]
        assert run["publishedOn"] == "2027-01-01"
        assert run["sourceRunId"] == (
            f"support-triage-model-comparison__codex-recorded-maid__r1__20270101T{stamp}Z"
        )
        assert run["status"] == "completed"
        assert run["review"] == (
            "ready" if effort == "low" else "fixed-after-final-review"
        )
        assert list(run["checks"].values()).count("passed") == passed
        assert edition["assessment"]["runs"][run["id"]]
