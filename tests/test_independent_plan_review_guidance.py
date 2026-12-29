"""Independent plan review instructions installed in downstream projects."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION

ROOT = Path(__file__).resolve().parents[1]


def _skill(name: str) -> str:
    return " ".join((ROOT / ".claude/skills" / name / "SKILL.md").read_text().split())


def test_planner_requires_review_before_both_handoffs(tmp_path: Path) -> None:
    text = _skill("maid-planner")
    handoff = text.split("## Planning Handoff Mode")[1].split("## Prerequisites")[0]
    assert "stops after Phase 3 and the adversarial self-review" not in handoff
    assert handoff.index("independent reviewer subagent") < handoff.index(
        "emit the handoff"
    )
    assert "inventory approval cannot authorize promotion" in handoff
    full = text.split("## Phase 7")[1].split("## Phase 8")[0]
    assert "must use a fresh independent reviewer subagent" in full
    assert "when available" not in full
    assert "even with user preapproval" in full
    assert "before approval, lock or promotion" in full


def test_direct_review_delegates_without_recursion(tmp_path: Path) -> None:
    review = _skill("maid-plan-review").split("## Phase 1")[0]
    for instruction in (
        "including direct invocation",
        "must spawn a fresh read-only reviewer subagent",
        "do not spawn another reviewer",
        "fork_context=false",
        "Explore",
        "invoke_subagent",
        "research",
        "complete diff",
        "untracked files",
        "without prior verdicts",
        "red evidence",
        "wait for the verdict",
        "release the reviewer",
        "inventory approval cannot authorize promotion",
    ):
        assert instruction in review


def test_missing_or_stale_plan_review_cannot_approve(tmp_path: Path) -> None:
    for name in ("maid-planner", "maid-plan-review"):
        text = _skill(name)
        for clause in (
            "unavailable, disabled or missing a verdict",
            "local critique is advisory only",
            "block handoff, approval, lock and promotion",
            "new reviewer after changes",
            "unresolved findings",
        ):
            assert clause in text


def test_plan_review_guidance_reaches_project_payloads(tmp_path: Path) -> None:
    for directory in (".claude", ".codex", "docs"):
        shutil.copytree(ROOT / directory, tmp_path / directory)
    script = Path("scripts/sync_claude_files.py")
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / script, tmp_path / script)
    subprocess.run([sys.executable, str(script)], cwd=tmp_path, check=True)
    for skill in ("maid-planner", "maid-plan-review"):
        path = Path("skills") / skill / "SKILL.md"
        expected = (ROOT / ".claude" / path).read_bytes()
        assert (ROOT / ".codex" / path).read_bytes() == expected
        for tool in ("claude", "codex", "antigravity"):
            file = Path("maid_runner") / tool / path
            assert (tmp_path / file).read_bytes() == expected
            if tool != "claude":
                assert (ROOT / file).read_bytes() == expected
    version = tuple(map(int, INSTRUCTION_PAYLOAD_VERSION.split(".")))
    assert len(version) == 4 and version >= (2026, 12, 29, 1)
    (tmp_path / ".codex/manifest.json").write_text(
        json.dumps({"metadata": {"instruction_payload_version": "2026.12.21.1"}})
    )
    result = subprocess.run(
        ["maid", "init", "--check", "--json"], cwd=tmp_path, capture_output=True
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["installed"]["codex"]["status"] == "stale"
