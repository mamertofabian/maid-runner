"""Local approved counterexample replay command."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from maid_runner.core.counterexample_replay import replay_counterexample


def cmd_replay(args: argparse.Namespace) -> int:
    try:
        # Path() drops a trailing "/" or "/." that the kernel would reject.
        if str(args.packet).endswith(("/", "/.")):
            raise ValueError("Packet path names a directory")
        result = replay_counterexample(
            Path.cwd(), Path(args.packet), args.counterexample_id, 30.0, 65536
        )
    except Exception:
        message = "Invalid or unavailable replay. Check the local packet, approval, test pins and source."
        print(json.dumps({"version": 1, "error": message}) if args.json else message)
        return 2
    data = {
        "version": 3 if result.counterexample_id.startswith("ce3-") else 1,
        **asdict(result),
    }
    if result.transition is None:
        data.pop("transition")
    else:
        if result.counterexample_id.startswith("ce4-"):
            data["version"] = 4
            data["selected_rule_only"] = True
        else:
            data["version"] = 2
    print(
        json.dumps(data, indent=2)
        if args.json
        else "\n".join(f"{k}={v}" for k, v in data.items())
    )
    return 0 if result.status == "satisfied" else 1
