"""Generate and publish a local AI assessment for a dated benchmark round."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
from urllib.request import Request, urlopen

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.import_benchmark_run import _write
from scripts.render_agent_surfaces import _GENERATED_PATHS
from scripts.render_benchmarks_page import (
    _run_name,
    composite_score,
    hidden_check_totals,
    update_benchmarks_page,
    validate_benchmark_campaign,
    weekly_rounds,
)

_DEFAULT_URL = "http://localhost:1234/v1/chat/completions"
_INSTRUCTIONS = """Write the AI quality assessment for one rerun round of a public Support Triage benchmark.
Rounds are held when the operator chooses, not weekly: say "this round", never "this week".
Quality here means the recorded composite score for the SAME model and effort versus its previous
scored attempt. Use the supplied change in points. Never call an unscored run a numerical decline.
Write a two-sentence summary (at most 55 words). Lead with the overall direction and identify the
standout improvement and decline using the exact configurations in score_extremes. Copy their effort
labels exactly. Use the supplied direction counts.
For each run write at most two short sentences, around 30 words total. The page already prints
the model and effort as a heading: omit them from the note. Start with the change in plain language
(e.g. "Quality dropped 2.40 points.") and explain what the software handled better or worse.
Use natural terms like "missed reports of exposed card data" or "needed a fix after final review".
When check totals stayed level or improved but the score fell, explain the changed cases, review
outcome or efficiency. Describe time and tokens only when they explain the score. Do not dump
every metric, speculate about model updates, or equate a ready verdict with a review count.
Write review verdicts in plain English, such as "needed a fix after final review".
Use "newly missed" for a check that previously passed. H means acceptance; R means robustness.
A gain of one check is not a full pass unless the numerator equals the denominator. Do not invent
an explanation for a change. Use plain text, no headings, colons, semicolons or Markdown.
Return JSON with summary (text) and runs (one note for each exact supplied run ID)."""


def _result(run: dict, campaign: dict) -> dict:
    acceptance, robustness = hidden_check_totals(run, campaign["checks"])
    return {
        "recorded": run["recordedAt"][:10],
        "status": run["status"],
        "score": (
            round(composite_score(run, campaign), 2)
            if run["status"] == "completed"
            else None
        ),
        "acceptance": f"{acceptance}/{sum(c['kind'] == 'acceptance' for c in campaign['checks'])}",
        "robustness": f"{robustness}/{sum(c['kind'] == 'robustness' for c in campaign['checks'])}",
        "checks_passed": f"{acceptance + robustness}/{len(campaign['checks'])}",
        "review": run["review"],
        "active_seconds": run["activeSeconds"],
        "fresh_tokens": run["freshTokens"],
        "tokens_are_lower_bound": run["freshTokensLowerBound"],
    }


def _evidence(campaign: dict, edition: dict) -> dict:
    comparisons = []
    directions = Counter()
    checks = campaign["checks"]
    for group in edition["families"].values():
        for pair in group["comparisons"]:
            previous, run = pair["previous"], pair["run"]
            old, new = _result(previous, campaign), _result(run, campaign)
            change = None
            gained, missed = [], []
            if new["score"] is not None:
                change = round(new["score"] - old["score"], 2)
                directions[
                    "improved" if change > 0 else "declined" if change < 0 else "steady"
                ] += 1
            else:
                directions["unscored"] += 1
            for check in checks:
                cid = check["id"]
                if previous["checks"][cid] != run["checks"][cid]:
                    bucket = gained if run["checks"][cid] == "passed" else missed
                    bucket.append(f"{cid} ({check['kind']}): {check['description']}")
            comparisons.append(
                {
                    "id": run["id"],
                    "model": run["model"],
                    "effort": run["effort"],
                    "previous": old,
                    "rerun": new,
                    "change": change,
                    "newly_passed": gained,
                    "newly_missed": missed,
                }
            )
    scored = [row for row in comparisons if row["change"] is not None]
    extremes = {}
    for key, pick in (("largest_gain", max), ("largest_drop", min)):
        if not scored:
            break
        delta = pick(row["change"] for row in scored)
        if (key == "largest_gain" and delta > 0) or (
            key == "largest_drop" and delta < 0
        ):
            extremes[key] = {
                "points": delta,
                "configurations": [
                    _run_name(row) for row in scored if row["change"] == delta
                ],
            }
    return {
        "date": edition["date"],
        "weights": campaign["scoring"]["weights"],
        "check_counts": dict(Counter(check["kind"] for check in checks)),
        "direction_counts": dict(directions),
        "score_extremes": extremes,
        "comparisons": comparisons,
    }


def _generate(evidence: dict, api_url: str, model: str) -> dict:
    ids = [pair["id"] for pair in evidence["comparisons"]]
    schema = {
        "type": "object",
        "required": ["summary", "runs"],
        "additionalProperties": False,
        "properties": {
            "summary": {"type": "string"},
            "runs": {
                "type": "object",
                "required": ids,
                "additionalProperties": False,
                "properties": {rid: {"type": "string"} for rid in ids},
            },
        },
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _INSTRUCTIONS},
            {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "max_tokens": 3200,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "weekly_quality", "strict": True, "schema": schema},
        },
    }
    request = Request(
        api_url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=180) as response:
        result = json.load(response)
    try:
        choice = result["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError(
                f"Weekly assessment generation ended with {choice['finish_reason']!r}"
            )
        content = json.loads(choice["message"]["content"])
        if not isinstance(content, dict) or set(content) != {"summary", "runs"}:
            raise ValueError("Weekly assessment response needs summary and runs")
        return {**content, "model": result["model"]}
    except (TypeError, KeyError, IndexError) as exc:
        raise ValueError("Invalid weekly assessment model response") from exc


def publish_weekly_assessment(
    website_dir: Path, day: str, api_url: str, model: str
) -> dict:
    """Generate one edition from its recorded evidence, then save it and render the site."""
    snapshot = website_dir / "data/benchmarks-support-triage.json"
    original = snapshot.read_bytes()
    campaign = json.loads(original)
    target = next(
        (entry for entry in campaign.get("weeklyRounds", []) if entry["date"] == day),
        None,
    )
    if target is None:
        raise ValueError(f"No weekly benchmark round for {day}")
    # A partial round may have gained another run since its last assessment.
    target.pop("assessment", None)
    validate_benchmark_campaign(campaign)
    edition = next(item for item in weekly_rounds(campaign) if item["date"] == day)
    target["assessment"] = _generate(_evidence(campaign, edition), api_url, model)
    validate_benchmark_campaign(campaign)
    # Keep the original generated files for rollback if a later output fails.
    outputs = [
        website_dir / name for name in ("benchmarks/index.html", *_GENERATED_PATHS)
    ]
    before = {p: p.read_bytes() if p.exists() else None for p in outputs}
    if snapshot.read_bytes() != original:
        raise RuntimeError(
            "The benchmark snapshot changed during generation. Run the weekly update again."
        )
    _write(snapshot, json.dumps(campaign, ensure_ascii=False, indent=2) + "\n")
    try:
        return update_benchmarks_page(website_dir)
    except BaseException:
        _write(snapshot, original.decode("utf-8"))
        for path, prior in before.items():
            if prior is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != prior:
                _write(path, prior.decode("utf-8"))
        raise


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", help="Publication date in weeklyRounds (YYYY-MM-DD)")
    parser.add_argument(
        "--api-url", default=os.getenv("LLAMA_SERVER_API_URL", _DEFAULT_URL)
    )
    parser.add_argument(
        "--model", default="", help="Model name (default: the model loaded locally)"
    )
    args = parser.parse_args()
    website = Path(__file__).resolve().parents[1] / "website"
    try:
        publish_weekly_assessment(website, args.date, args.api_url, args.model)
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(1, f"Weekly assessment failed: {exc}\n")
    print(f"Published AI quality assessment for {args.date}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
