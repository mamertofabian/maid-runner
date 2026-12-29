import json
import os
import shutil
from pathlib import Path

from _shared_wheel import _sources, _sync, _wheel

_REVIEW = "maid-implementation-review"


def _inventory(folder: Path):
    return {
        p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


def test_shared_wheel_inventory(tmp_path: Path) -> None:
    from scripts.sync_claude_files import sync_shared_skills

    root = _sources(tmp_path / "src")
    _sync(root, "--require-shared")
    shutil.rmtree(root / "maid_runner/shared_skills", ignore_errors=True)
    original = Path.cwd()
    try:
        os.chdir(root)
        sync_shared_skills()
    finally:
        os.chdir(original)
    contents = _inventory(root / "maid_runner/shared_skills")
    assert contents == _inventory(_wheel(root) / "maid_runner/shared_skills")
    names = json.loads((root / ".claude/manifest.json").read_text())["skills"][
        "distributable"
    ]
    assert len(names) == 10 and len(contents) == 23
    for name in names:
        side = Path(name) / "agents/openai.yaml"
        assert contents[side] == (root / ".codex/skills" / side).read_bytes()
        if name != _REVIEW:
            body = Path(name) / "SKILL.md"
            assert contents[body] == (root / ".claude/skills" / body).read_bytes()


def test_review_runtime_selection(tmp_path: Path) -> None:
    root = _sources(tmp_path / "src")
    _sync(root, "--require-shared")
    skill = root / "maid_runner/shared_skills" / _REVIEW
    body = (skill / "SKILL.md").read_text()
    assert "Unknown runtimes must never guess" in body
    for tool in ("claude", "codex", "antigravity"):
        ref = f"references/{tool}.md"
        assert f"{tool} loads `{ref}`" in body
        original = (
            root / "maid_runner" / tool / "skills" / _REVIEW / "SKILL.md"
        ).read_text()
        before, rest = original.split("for the turn:\n\n", 1)
        section, after = rest.split("\n\nDo not skip the subagent", 1)
        assert (skill / ref).read_text().strip() == section
        assert body.startswith(before) and body.endswith(
            "Do not skip the subagent" + after
        )


def test_sync_rejects_drift(tmp_path: Path) -> None:
    root = _sources(tmp_path / "src")
    _sync(root, "--require-shared")
    output = root / "maid_runner/shared_skills"
    shutil.rmtree(output, ignore_errors=True)
    _sync(root)
    assert (output / "maid-planner/SKILL.md").exists()
    side = root / ".codex/skills/maid-planner/agents/openai.yaml"
    data = side.read_bytes()
    side.unlink()
    assert _sync(root, "--require-shared", check=False).returncode != 0
    side.write_bytes(data)
    manifest = root / ".claude/manifest.json"
    data = manifest.read_bytes()
    info = json.loads(data)
    info["skills"]["distributable"].pop()
    manifest.write_text(json.dumps(info))
    assert _sync(root, "--require-shared", check=False).returncode != 0
    manifest.write_bytes(data)
    for name in ("maid-planner", _REVIEW):
        path = root / ".codex/skills" / name / "SKILL.md"
        original = path.read_text()
        path.write_text(
            original.replace("agent_type=explorer", "unrecognized")
            if name == _REVIEW
            else original + "drift"
        )
        assert _sync(root, "--require-shared", check=False).returncode != 0
        path.write_text(original)
    shutil.rmtree(root / ".codex")
    assert _sync(root, "--require-shared", check=False).returncode != 0
    _sync(root)
