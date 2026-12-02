"""Behavioral tests for init-installed harness hooks and shared AGENTS.md guidance."""

from __future__ import annotations

import io
import json
import shlex
from pathlib import Path

import pytest

from maid_runner.cli.commands._main import main

CLAUDE_SCOPE_COMMAND = "maid hook scope-check --stdin --format claude"
CLAUDE_LAUNCHER_SCOPE_COMMAND = (
    '"$CLAUDE_PROJECT_DIR"/scripts/maid hook scope-check --stdin --format claude'
)
MAID_SECTION_START = "<!-- BEGIN MAID RUNNER -->"
MAID_SECTION_END = "<!-- END MAID RUNNER -->"
CODEX_HEADING = "MAID Codex Skills Workflow"
ANTIGRAVITY_HEADING = "MAID Antigravity Skills Workflow"


def _hook_commands(value: object) -> list[str]:
    if isinstance(value, dict):
        commands = [value["command"]] if isinstance(value.get("command"), str) else []
        for child in value.values():
            commands.extend(_hook_commands(child))
        return commands
    if isinstance(value, list):
        return [command for child in value for command in _hook_commands(child)]
    return []


def _claude_settings(project_root: Path) -> dict:
    return json.loads((project_root / ".claude" / "settings.json").read_text())


def _add_launcher(project_root: Path) -> None:
    scripts = project_root / "scripts"
    scripts.mkdir()
    (scripts / "maid").write_text('#!/bin/sh\nexec maid "$@"\n')


def test_init_claude_installs_claude_format_scope_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MAID_ACTIVE_MANIFEST", raising=False)
    assert main(["init", "--tool", "claude"]) == 0
    capsys.readouterr()

    commands = _hook_commands(_claude_settings(tmp_path))
    argv = shlex.split(commands[0])
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Write",
                    "cwd": str(tmp_path),
                    "tool_input": {"file_path": str(tmp_path / "src" / "a.py")},
                }
            )
        ),
    )
    exit_code = main(argv[1:])
    captured = capsys.readouterr()

    assert commands == [CLAUDE_SCOPE_COMMAND]
    assert exit_code == 0
    assert captured.out == ""


def test_init_claude_launcher_hook_uses_project_dir_and_migrates_legacy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--tool", "claude"]) == 0
    settings_path = tmp_path / ".claude" / "settings.json"
    legacy = _claude_settings(tmp_path)
    legacy["hooks"]["PreToolUse"][0]["hooks"] = [
        {"type": "command", "command": "./scripts/maid hook scope-check --stdin"},
        {"type": "command", "command": "python user-audit.py"},
    ]
    settings_path.write_text(json.dumps(legacy))
    _add_launcher(tmp_path)

    assert main(["init", "--tool", "claude", "--force"]) == 0
    commands = _hook_commands(_claude_settings(tmp_path))

    assert commands.count(CLAUDE_LAUNCHER_SCOPE_COMMAND) == 1
    assert "./scripts/maid hook scope-check --stdin" not in commands
    assert CLAUDE_SCOPE_COMMAND not in commands
    assert "python user-audit.py" in commands


def test_uninstall_claude_removes_claude_format_scope_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _add_launcher(tmp_path)
    assert main(["init", "--tool", "claude"]) == 0
    settings_path = tmp_path / ".claude" / "settings.json"
    settings = _claude_settings(tmp_path)
    installed_commands = _hook_commands(settings)
    settings["permissions"] = {"allow": ["Bash(pytest:*)"]}
    settings_path.write_text(json.dumps(settings))

    assert main(["init", "--uninstall", "--tool", "claude"]) == 0
    remaining = json.loads(settings_path.read_text())

    assert installed_commands == [CLAUDE_LAUNCHER_SCOPE_COMMAND]
    assert CLAUDE_LAUNCHER_SCOPE_COMMAND not in _hook_commands(remaining)
    assert remaining["permissions"] == {"allow": ["Bash(pytest:*)"]}


@pytest.mark.parametrize(
    "legacy_command",
    ["maid hook scope-check --stdin", "./scripts/maid hook scope-check --stdin"],
)
def test_uninstall_claude_removes_legacy_scope_hook_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy_command: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--tool", "claude"]) == 0
    settings_path = tmp_path / ".claude" / "settings.json"
    legacy = _claude_settings(tmp_path)
    legacy["hooks"]["PreToolUse"][0]["hooks"] = [
        {"type": "command", "command": legacy_command}
    ]
    legacy["hooks"]["PreToolUse"].append(
        {"matcher": "Read", "hooks": [{"type": "command", "command": "python r.py"}]}
    )
    settings_path.write_text(json.dumps(legacy))

    assert main(["init", "--uninstall", "--tool", "claude"]) == 0
    remaining = _hook_commands(json.loads(settings_path.read_text()))

    assert legacy_command not in remaining
    assert remaining == ["python r.py"]


@pytest.mark.parametrize("order", [("codex", "antigravity"), ("antigravity", "codex")])
def test_codex_and_antigravity_share_one_combined_agents_md_block(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, str],
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Project prefix\n")

    assert main(["init", "--tool", order[0]]) == 0
    assert main(["init", "--tool", order[1], "--force"]) == 0
    agents_md = (tmp_path / "AGENTS.md").read_text()

    assert agents_md.count(MAID_SECTION_START) == 1
    assert agents_md.count(MAID_SECTION_END) == 1
    assert agents_md.startswith("Project prefix\n")
    assert CODEX_HEADING in agents_md
    assert ANTIGRAVITY_HEADING in agents_md
    assert "maid hook scope-check --path <file>" in agents_md
    assert ".agents/hooks.json" in agents_md


@pytest.mark.parametrize(
    ("removed", "kept_heading", "removed_heading"),
    [
        ("antigravity", CODEX_HEADING, ANTIGRAVITY_HEADING),
        ("codex", ANTIGRAVITY_HEADING, CODEX_HEADING),
    ],
    ids=["remove-antigravity", "remove-codex"],
)
def test_uninstalling_one_agents_md_owner_keeps_only_remaining_tool_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    removed: str,
    kept_heading: str,
    removed_heading: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Project prefix\n")
    assert main(["init", "--tool", "codex"]) == 0
    assert main(["init", "--tool", "antigravity", "--force"]) == 0

    assert main(["init", "--uninstall", "--tool", removed]) == 0
    agents_md = (tmp_path / "AGENTS.md").read_text()

    assert agents_md.startswith("Project prefix\n")
    assert agents_md.count(MAID_SECTION_START) == 1
    assert agents_md.count(MAID_SECTION_END) == 1
    assert kept_heading in agents_md
    assert removed_heading not in agents_md


def test_combined_agents_md_block_is_idempotent_and_uses_project_launcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _add_launcher(tmp_path)
    assert main(["init", "--tool", "codex"]) == 0
    assert main(["init", "--tool", "antigravity", "--force"]) == 0
    first = (tmp_path / "AGENTS.md").read_text()

    assert main(["init", "--tool", "codex", "--force"]) == 0
    assert main(["init", "--tool", "antigravity", "--force"]) == 0
    second = (tmp_path / "AGENTS.md").read_text()

    assert second == first
    assert second.count(CODEX_HEADING) == 1
    assert second.count(ANTIGRAVITY_HEADING) == 1
    assert "./scripts/maid hook scope-check --path <file>" in second


def test_init_single_agents_md_owner_renders_only_its_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["init", "--tool", "codex"]) == 0
    agents_md = (tmp_path / "AGENTS.md").read_text()

    assert CODEX_HEADING in agents_md
    assert ANTIGRAVITY_HEADING not in agents_md


def test_uninstalling_absent_agents_md_owner_leaves_agents_md_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--tool", "antigravity"]) == 0
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("User note\n\n" + agents_md.read_text())
    before = agents_md.read_bytes()
    capsys.readouterr()

    exit_code = main(["init", "--uninstall", "--tool", "codex"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert agents_md.read_bytes() == before
    assert "AGENTS.md#maid-managed-block" not in output
