"""Release metadata and user-facing notes for the 2.30.0 minor release."""

import subprocess
from importlib.metadata import version
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from maid_runner import __version__


_ROOT = Path(__file__).resolve().parents[2]


def test_package_lock_and_cli_report_2_30_0() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((_ROOT / "uv.lock").read_text())
    package = next(item for item in lock["package"] if item["name"] == "maid-runner")
    assert (
        project["project"]["version"] == package["version"] == __version__ == "2.30.0"
    )
    assert version("maid-runner") == "2.30.0"
    assert package["source"] == {"editable": "."}

    result = subprocess.run(
        ["maid", "--version"], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "maid 2.30.0"


def test_changelog_records_artifact_supersession() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text()
    unreleased, remaining = changelog.split("## [Unreleased]", 1)[1].split(
        "## [2.30.0] - 2026-12-19", 1
    )
    assert not unreleased.strip()
    release, _ = remaining.split("## [2.29.5] - 2026-12-18", 1)
    assert release.strip().startswith("### Added")
    for topic in ("`replaces`", "files.edit", "parameter", "test pins"):
        assert topic in release


def test_changelog_links_preserve_release_comparisons() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text().splitlines()
    compare = "https://github.com/mamertofabian/maid-runner/compare"
    assert f"[Unreleased]: {compare}/v2.30.0...HEAD" in changelog
    assert f"[2.30.0]: {compare}/v2.29.5...v2.30.0" in changelog
    assert f"[2.29.5]: {compare}/v2.29.4...v2.29.5" in changelog
    assert f"[2.29.4]: {compare}/v2.29.3...v2.29.4" in changelog


def test_roadmap_reports_current_minor_and_date() -> None:
    roadmap = (_ROOT / "docs/ROADMAP.md").read_text().splitlines()
    assert "**Current Version:** 2.30.0" in roadmap
    assert "**Last Updated:** 2026-12-19" in roadmap
    assert "The local CLI reports `maid 2.30.0`." in roadmap
