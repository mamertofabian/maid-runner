import json
from pathlib import Path


def test_december_22_selected_recordings_and_reruns() -> None:
    snapshot = json.loads(
        Path("website/data/benchmarks-support-triage.json").read_text()
    )
    edition = next(
        (e for e in snapshot["weeklyRounds"] if e["date"] == "2026-12-22"), None
    )
    assert edition and edition["assessment"]["summary"]
    runs = [r for r in snapshot["runs"] if r.get("publishedOn") == "2026-12-22"]
    batches = {
        "GPT-6.3 Astra": "010320 010805 011320 012450 014631",
        "Claude Opus 5.5": "024519 025016 030251 051923",
        "Claude Sonnet 5.5": "050214 050543 061938 063526",
        "Claude Sonnet 5.6": "074021 074733 075517 080827",
        "Claude Opus 5.6": "084003 085124 090752 092720",
    }
    expected = {
        (
            model,
            effort,
        ): f"support-triage-model-comparison__{client}-recorded-maid__r1__20261222T{stamp}Z"
        for model, stamps in batches.items()
        for client in ["codex" if model.startswith("GPT") else "claude"]
        for effort, stamp in zip(
            ("low", "medium", "high", "xhigh", "max"), stamps.split()
        )
    }
    assert len(runs) == 21
    assert {(r["model"], r["effort"]): r["sourceRunId"] for r in runs} == expected
    assert set(edition["runIds"]) == {
        r["id"] for r in runs if not r["model"].endswith("5.6")
    }
    opus = {r["effort"]: r for r in runs if r["model"] == "Claude Opus 5.5"}
    assert opus["high"]["review"] == "changes-requested" and opus["high"]["notes"]
    timeout = opus["xhigh"]
    assert timeout["status"] == "timed-out" and timeout["notes"]
    assert timeout["freshTokensLowerBound"] and timeout["freshTokens"] == 302882
    assert sum(r["status"] == "completed" for r in runs) == 20
