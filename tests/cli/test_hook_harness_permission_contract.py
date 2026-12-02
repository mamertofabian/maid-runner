"""Behavioral tests for harness-specific permission output of `maid hook scope-check`.

Antigravity treats `"decision": "allow"` as an automatic approval that skips its
write review, and Claude Code rejects a top-level `"decision": "allow"` value.
Both harnesses must keep their normal permission flow for non-deny outcomes and
receive a native block signal for out-of-scope writes.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from maid_runner.cli.commands._main import build_parser, main
from maid_runner.cli.commands.hook import cmd_hook


def _write_demo_task(project_root: Path) -> None:
    manifest = project_root / "manifests" / "demo.manifest.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        'schema: "2"\n'
        'goal: "Demo harness hook task"\n'
        "type: feature\n"
        'created: "2026-12-02T09:00:00Z"\n'
        "files:\n"
        "  edit:\n"
        "    - path: src/allowed.py\n"
        "      artifacts:\n"
        "        - kind: function\n"
        "          name: allowed\n"
        "validate:\n"
        "  - pytest -q\n"
    )
    pointer = project_root / ".maid" / "active-manifest"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text("manifests/demo.manifest.yaml\n")


def _antigravity_stdin(path: Path, **extra: object) -> io.StringIO:
    payload: dict[str, object] = {
        "hookEventName": "PreToolUse",
        "toolCall": {"id": "toolu_1", "name": "edit_file", "args": {"Path": str(path)}},
    }
    payload.update(extra)
    return io.StringIO(json.dumps(payload))


def _claude_stdin(path: Path, cwd: Path) -> io.StringIO:
    return io.StringIO(
        json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Edit",
                "cwd": str(cwd),
                "tool_input": {"file_path": str(path)},
            }
        )
    )


def _single_json(output: str) -> dict:
    lines = [line for line in output.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / ".agents").mkdir(parents=True)
    monkeypatch.delenv("MAID_ACTIVE_MANIFEST", raising=False)
    return root


def test_build_parser_accepts_claude_hook_format() -> None:
    parser = build_parser()

    args = parser.parse_args(["hook", "scope-check", "--stdin", "--format", "claude"])

    assert args.format == "claude"


def test_antigravity_format_omits_decision_for_in_scope_and_no_task(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo / ".agents")
    argv = ["hook", "scope-check", "--stdin", "--format", "antigravity"]

    monkeypatch.setattr(
        "sys.stdin", _antigravity_stdin(repo / "src" / "x.py", cwd=str(repo))
    )
    no_task_exit = main(argv)
    no_task_payload = _single_json(capsys.readouterr().out)

    _write_demo_task(repo)
    monkeypatch.setattr(
        "sys.stdin", _antigravity_stdin(repo / "src" / "allowed.py", cwd=str(repo))
    )
    in_scope_exit = main(argv)
    in_scope_payload = _single_json(capsys.readouterr().out)

    assert no_task_exit == 0
    assert no_task_payload == {}
    assert in_scope_exit == 0
    assert in_scope_payload == {}


def test_antigravity_format_denies_out_of_scope_write(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    monkeypatch.chdir(repo / ".agents")
    monkeypatch.setattr(
        "sys.stdin", _antigravity_stdin(repo / "src" / "blocked.py", cwd=str(repo))
    )

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "antigravity"])
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["decision"] == "deny"
    assert "manifests/demo.manifest.yaml" in payload["reason"]


def test_antigravity_format_fail_open_error_reports_reason_without_decision(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo / ".agents")
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "antigravity"])
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert "decision" not in payload
    assert payload["reason"].startswith("internal-error:")


def test_antigravity_stdin_without_cwd_resolves_root_from_workspace_paths(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.setattr(
        "sys.stdin",
        _antigravity_stdin(repo / "src" / "blocked.py", workspacePaths=[str(repo)]),
    )

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "antigravity"])
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["decision"] == "deny"


def test_antigravity_stdin_cwd_takes_precedence_over_workspace_paths(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.setattr(
        "sys.stdin",
        _antigravity_stdin(
            repo / "src" / "blocked.py", cwd=str(repo), workspacePaths=[str(other)]
        ),
    )

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "antigravity"])
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["decision"] == "deny"


@pytest.mark.parametrize("workspace_paths", [{"a": 1}, [""], [7], "repo"])
def test_antigravity_malformed_workspace_paths_is_internal_error(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    workspace_paths: object,
) -> None:
    monkeypatch.chdir(repo / ".agents")
    monkeypatch.setattr(
        "sys.stdin",
        _antigravity_stdin(repo / "src" / "a.py", workspacePaths=workspace_paths),
    )

    exit_code = main(
        ["hook", "scope-check", "--stdin", "--strict", "--format", "antigravity"]
    )
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["decision"] == "deny"
    assert payload["reason"].startswith("internal-error:")


def test_antigravity_empty_workspace_paths_falls_back_to_process_cwd(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "sys.stdin",
        _antigravity_stdin(repo / "src" / "blocked.py", workspacePaths=[]),
    )

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "antigravity"])
    payload = _single_json(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["decision"] == "deny"


def test_claude_format_allows_silently(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", _claude_stdin(repo / "src" / "allowed.py", repo))

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "claude"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""
    assert captured.err == ""


def test_claude_format_blocks_out_of_scope_with_stderr_reason(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", _claude_stdin(repo / "src" / "blocked.py", repo))

    exit_code = main(["hook", "scope-check", "--stdin", "--format", "claude"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert "out-of-scope" in captured.err
    assert "manifests/demo.manifest.yaml" in captured.err


def test_claude_format_internal_error_is_nonblocking_unless_strict(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)

    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    lenient_exit = main(["hook", "scope-check", "--stdin", "--format", "claude"])
    lenient = capsys.readouterr()

    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    strict_exit = main(
        ["hook", "scope-check", "--stdin", "--strict", "--format", "claude"]
    )
    strict = capsys.readouterr()

    assert lenient_exit == 1
    assert lenient.out == ""
    assert "internal-error:" in lenient.err
    assert strict_exit == 2
    assert strict.out == ""
    assert "internal-error:" in strict.err


def test_cmd_hook_claude_format_no_active_task_allows_silently(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", _claude_stdin(repo / "src" / "any.py", repo))
    args = build_parser().parse_args(
        ["hook", "scope-check", "--stdin", "--format", "claude"]
    )

    exit_code = cmd_hook(args)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""


def test_claude_format_outside_project_root_allows_silently(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_demo_task(repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "sys.stdin", _claude_stdin(tmp_path / "notes" / "plan.md", repo)
    )

    exit_code = main(
        ["hook", "scope-check", "--stdin", "--strict", "--format", "claude"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""


def test_claude_format_strict_without_active_task_blocks(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", _claude_stdin(repo / "src" / "a.py", repo))

    exit_code = main(
        ["hook", "scope-check", "--stdin", "--strict", "--format", "claude"]
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert "no-active-task" in captured.err
