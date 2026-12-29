"""Compatibility checks for the 2.30.1 release and its successors."""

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
from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION


_ROOT = Path(__file__).resolve().parents[2]


def test_package_lock_and_cli_report_2_30_1() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((_ROOT / "uv.lock").read_text())
    package = next(item for item in lock["package"] if item["name"] == "maid-runner")
    assert project["project"]["version"] == package["version"] == __version__
    assert version("maid-runner") == __version__
    assert tuple(map(int, __version__.split("."))) >= (2, 30, 1)
    assert package["source"] == {"editable": "."}

    result = subprocess.run(
        ["maid", "--version"], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == f"maid {__version__}"


def test_changelog_records_supersession_guidance() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text()
    remaining = changelog.split("## [2.30.1] - 2026-12-21", 1)[1]
    release, _ = remaining.split("## [2.30.0] - 2026-12-19", 1)
    assert release.strip().startswith("### Fixed")
    for topic in (
        "`replaces`",
        "`replaces_test_pins`",
        "maid-evolver",
        "maid init --check",
    ):
        assert topic in release


def test_changelog_links_preserve_release_comparisons() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text().splitlines()
    compare = "https://github.com/mamertofabian/maid-runner/compare"
    assert f"[Unreleased]: {compare}/v{__version__}...HEAD" in changelog
    assert f"[2.30.1]: {compare}/v2.30.0...v2.30.1" in changelog
    assert f"[2.30.0]: {compare}/v2.29.5...v2.30.0" in changelog
    assert f"[2.29.5]: {compare}/v2.29.4...v2.29.5" in changelog


def test_roadmap_reports_current_patch_and_date() -> None:
    roadmap = (_ROOT / "docs/ROADMAP.md").read_text().splitlines()
    assert f"**Current Version:** {__version__}" in roadmap
    date = next(
        line.split()[-1] for line in roadmap if line.startswith("**Last Updated:**")
    )
    assert date >= "2026-12-21"
    assert f"The local CLI reports `maid {__version__}`." in roadmap


def test_init_detects_outdated_supersession_guidance() -> None:
    for tool, folder in (
        ("claude", ".claude"),
        ("codex", ".codex"),
        ("antigravity", ".agents"),
    ):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["maid", "init", "--tool", tool], cwd=root, check=True)
            agent = Path(root) / folder
            skill = (Path(root) / ".agents/skills/maid-evolver/SKILL.md").read_text()
            assert "`replaces`" in skill and "`replaces_test_pins`" in skill
            check = ["maid", "init", "--check", "--json"]
            current = subprocess.run(check, cwd=root, capture_output=True, check=True)
            assert json.loads(current.stdout)["installed"][tool]["status"] == "current"
            manifest = agent / "manifest.json"
            data = json.loads(manifest.read_text())
            assert (
                data["metadata"]["instruction_payload_version"]
                == INSTRUCTION_PAYLOAD_VERSION
            )
            data["metadata"]["instruction_payload_version"] = "2026.09.18.1"
            manifest.write_text(json.dumps(data))
            stale = subprocess.run(check, cwd=root, capture_output=True)
            assert stale.returncode == 1
            assert json.loads(stale.stdout)["installed"][tool]["status"] == "stale"
            data["metadata"]["instruction_payload_version"] = "2026.12.21.1"
            manifest.write_text(json.dumps(data))
            stale = subprocess.run(check, cwd=root, capture_output=True)
            assert stale.returncode == 1
            assert json.loads(stale.stdout)["installed"][tool]["status"] == "stale"
    assert tuple(map(int, INSTRUCTION_PAYLOAD_VERSION.split("."))) >= (2026, 12, 29, 1)
