"""Release metadata and user-facing notes for the 2.29.3 patch."""

import subprocess
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from maid_runner import __version__


_ROOT = Path(__file__).resolve().parents[2]


def test_package_lock_and_cli_report_2_29_3() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((_ROOT / "uv.lock").read_text())
    package = next(item for item in lock["package"] if item["name"] == "maid-runner")
    assert (
        project["project"]["version"] == package["version"] == __version__ == "2.29.3"
    )
    assert package["source"] == {"editable": "."}

    result = subprocess.run(
        ["maid", "--version"], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "maid 2.29.3"


def test_changelog_records_stash_fix_and_benchmark_changes() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text()
    unreleased, remaining = changelog.split("## [Unreleased]", 1)[1].split(
        "## [2.29.3] - 2026-12-10", 1
    )
    assert not unreleased.strip()
    release, _ = remaining.split("## [2.29.2] - 2026-12-09", 1)
    assert "### Fixed" in release
    assert "--stash-implementation" in release
    assert "### Changed" in release
    assert "benchmark" in release.lower()
    assert "latest run" in release.lower()


def test_changelog_links_preserve_release_comparisons() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text().splitlines()
    compare = "https://github.com/mamertofabian/maid-runner/compare"
    assert f"[Unreleased]: {compare}/v2.29.3...HEAD" in changelog
    assert f"[2.29.3]: {compare}/v2.29.2...v2.29.3" in changelog
    assert f"[2.29.2]: {compare}/v2.29.1...v2.29.2" in changelog


def test_roadmap_reports_current_patch_and_date() -> None:
    roadmap = (_ROOT / "docs/ROADMAP.md").read_text().splitlines()
    assert "**Current Version:** 2.29.3" in roadmap
    assert "**Last Updated:** 2026-12-10" in roadmap
    assert "The local CLI reports `maid 2.29.3`." in roadmap
