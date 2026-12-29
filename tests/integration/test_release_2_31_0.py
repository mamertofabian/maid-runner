"""Release metadata, skill installation and notes for MAID Runner 2.31.0."""

import json
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from maid_runner import __version__

_ROOT = Path(__file__).resolve().parents[2]


def test_release_version() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((_ROOT / "uv.lock").read_text())
    package = next(p for p in lock["package"] if p["name"] == "maid-runner")
    assert project["project"]["version"] == package["version"] == "2.31.0"
    assert package["source"] == {"editable": "."}
    assert version("maid-runner") == __version__ == "2.31.0"
    assert (
        subprocess.check_output(["maid", "--version"], text=True).strip()
        == "maid 2.31.0"
    )


def test_release_notes() -> None:
    notes = (_ROOT / "CHANGELOG.md").read_text()
    pending, releases = notes.split("## [Unreleased]", 1)[1].split(
        "## [2.31.0] - 2026-12-29", 1
    )
    assert not pending.strip()
    current, _ = releases.split("## [2.30.1] - 2026-12-21", 1)
    for topic in (
        "### Added",
        "### Changed",
        ".agents/skills",
        "--tool",
        "maid init --migrate-skills --dry-run",
        "maid init --check",
        "outdated",
        "maid-planner",
        "maid-plan-review",
        "subagent",
        "macOS",
        "test_execution.macos_parallel",
        "knockout",
    ):
        assert topic in current
    compare = "https://github.com/mamertofabian/maid-runner/compare"
    assert f"[Unreleased]: {compare}/v2.31.0...HEAD" in notes.splitlines()
    assert f"[2.31.0]: {compare}/v2.30.1...v2.31.0" in notes.splitlines()


def test_release_roadmap() -> None:
    roadmap = (_ROOT / "docs/ROADMAP.md").read_text().splitlines()
    assert "**Current Version:** 2.31.0" in roadmap
    assert "**Last Updated:** 2026-12-29" in roadmap
    assert "The local CLI reports `maid 2.31.0`." in roadmap


def test_release_skill_installation() -> None:
    with tempfile.TemporaryDirectory() as root:
        subprocess.run(
            [
                "maid",
                "init",
                "--tool",
                "claude",
                "--tool",
                "codex",
                "--tool",
                "antigravity",
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )
        result = json.loads(
            subprocess.check_output(["maid", "init", "--check", "--json"], cwd=root)
        )
        assert result["status"] == "current"
        assert result["maid_runner_version"] == "2.31.0"
        for folder in (".claude", ".codex", ".agents"):
            data = json.loads((Path(root) / folder / "manifest.json").read_bytes())
            assert data["metadata"]["maid_runner_version"] == "2.31.0"
            assert data["metadata"]["instruction_payload_version"] == "2026.12.29.2"
        assert len(list((Path(root) / ".agents/skills").glob("maid-*/SKILL.md"))) == 10
