"""Release metadata and notes for the 2.29.1 patch version."""

from pathlib import Path
import subprocess

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

from maid_runner import __version__


_ROOT = Path(__file__).resolve().parents[2]
_HEADING = "## [2.29.1] - 2026-12-02"


def _release_section() -> str:
    changelog = (_ROOT / "CHANGELOG.md").read_text()
    _, release = changelog.split(_HEADING, 1)
    return release.split("\n## [", 1)[0]


def test_package_lock_and_cli_report_2_29_1() -> None:
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((_ROOT / "uv.lock").read_text())
    package = next(item for item in lock["package"] if item["name"] == "maid-runner")

    assert project["project"]["version"] == "2.29.1"
    assert package["version"] == "2.29.1"
    assert __version__ == "2.29.1"
    result = subprocess.run(
        ["maid", "--version"], check=True, capture_output=True, text=True
    )
    assert result.stdout.strip() == "maid 2.29.1"


def test_changelog_places_patch_release_after_empty_unreleased_section() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text()

    unreleased, rest = changelog.split(_HEADING, 1)

    assert "## [Unreleased]" in unreleased
    assert "### " not in unreleased.split("## [Unreleased]", 1)[1]
    assert "## [2.29.0] - 2026-11-26" in rest


def test_release_notes_cover_hook_permission_fixes_and_upgrade_note() -> None:
    release = _release_section()

    assert "### Fixed" in release
    for entry in (
        "**Antigravity scope-check no longer auto-approves writes**",
        "**Claude Code scope-check hook output**",
        "**Shared Codex and Antigravity `AGENTS.md` guidance**",
    ):
        assert entry in release
    for detail in (
        '`"decision": "allow"`',
        "`--format claude`",
        '`"$CLAUDE_PROJECT_DIR"/scripts/maid`',
        "`maid init --tool claude --force`",
        "`workspacePaths`",
        "exit 2",
    ):
        assert detail in release


def test_changelog_compare_links_point_at_2_29_1() -> None:
    changelog = (_ROOT / "CHANGELOG.md").read_text()

    assert (
        "[Unreleased]: https://github.com/mamertofabian/maid-runner/compare/v2.29.1...HEAD"
        in changelog
    )
    assert (
        "[2.29.1]: https://github.com/mamertofabian/maid-runner/compare/v2.29.0...v2.29.1"
        in changelog
    )
    assert (
        "[2.29.0]: https://github.com/mamertofabian/maid-runner/compare/v2.28.1...v2.29.0"
        in changelog
    )


def test_roadmap_reports_patch_version() -> None:
    roadmap = (_ROOT / "docs/ROADMAP.md").read_text()

    assert "**Current Version:** 2.29.1" in roadmap
    assert "**Last Updated:** 2026-12-02" in roadmap
    assert "The local CLI reports `maid 2.29.1`." in roadmap
