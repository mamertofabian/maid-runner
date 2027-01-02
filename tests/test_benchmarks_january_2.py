import json
from pathlib import Path


def test_january_2_opus_reruns() -> None:
    snapshot = json.loads(
        Path("website/data/benchmarks-support-triage.json").read_text()
    )
    edition = next(
        (e for e in snapshot["weeklyRounds"] if e["date"] == "2027-01-02"), None
    )
    assert edition and edition["assessment"]["summary"]
    runs = {r["id"]: r for r in snapshot["runs"]}
    opus = [
        runs[key]
        for key in edition["runIds"]
        if runs[key]["model"] == "Claude Opus 5.6"
    ]
    expected = {
        "low": ("173717", 14),
        "medium": ("175123", 15),
        "high": ("235408", 15),
        "xhigh": ("180617", 14),
    }
    assert len(opus) == len(expected)
    assert {run["effort"] for run in opus} == set(expected)
    for run in opus:
        effort = run["effort"]
        stamp, passed = expected[effort]
        assert run["publishedOn"] == "2027-01-02"
        assert run["sourceRunId"] == (
            f"support-triage-model-comparison__claude-recorded-maid__r1__20270101T{stamp}Z"
        )
        assert run["status"] == "completed"
        assert run["review"] == "fixed-after-final-review"
        assert list(run["checks"].values()).count("passed") == passed
        assert edition["assessment"]["runs"][run["id"]]
