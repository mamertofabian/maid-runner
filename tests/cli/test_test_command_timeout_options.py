"""One option bounds every manifest test command that `maid test` and `maid verify` run."""

import json
from pathlib import Path
import time

import pytest

from maid_runner.cli.commands._main import build_parser, main
from maid_runner.cli.commands import verify
from maid_runner.core import test_runner
from maid_runner.core.result import TestRunResult
from maid_runner.core.test_runner import run_manifest_tests, run_tests

MANIFEST = "manifests/{name}.manifest.yaml"


def _project(root: Path, *names: str, body: str = "assert {name}() == 1") -> None:
    for folder in ("manifests", "src", "tests"):
        (root / folder).mkdir()
    for name in names:
        (root / f"src/{name}.py").write_text(f"def {name}() -> int:\n    return 1\n")
        (root / f"tests/test_{name}.py").write_text(
            f"from src.{name} import {name}\n\n\n"
            f"def test_{name}():\n    {body.format(name=name)}\n"
        )
        (root / MANIFEST.format(name=name)).write_text(
            f"""schema: "2"
goal: Return one from {name}
type: feature
files:
  create:
  - path: src/{name}.py
    artifacts:
    - {{kind: function, name: {name}, returns: int}}
  read:
  - tests/test_{name}.py
validate:
- python -m pytest -q tests/test_{name}.py
"""
        )


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record the limit of every manifest test command instead of running it."""
    seen: list[int] = []

    def execute(command, *, timeout=None, manifest_slug="", **_):
        seen.append(timeout)
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=0,
            stdout="",
            stderr="",
            duration_ms=1.0,
        )

    monkeypatch.setattr(test_runner, "run_command", execute)
    return seen


@pytest.mark.parametrize(
    ("args", "commands"),
    [
        ([], 1),
        (["--no-batch"], 2),
        (["--no-batch", "--jobs", "2"], 2),
        (["--no-batch", "--fail-fast"], 2),
        (["--manifest", MANIFEST.format(name="one")], 1),
    ],
)
def test_maid_test_applies_the_chosen_limit_to_every_command(
    args, commands, tmp_path, monkeypatch, capsys, limits
) -> None:
    _project(tmp_path, "one", "two")
    monkeypatch.chdir(tmp_path)

    assert main(["test", *args]) == 0
    assert limits == [600] * commands
    limits.clear()
    assert main(["test", *args, "--command-timeout", "7"]) == 0
    assert limits == [7] * commands


def test_library_callers_can_choose_the_limit(tmp_path, limits) -> None:
    _project(tmp_path, "one")
    path = tmp_path / MANIFEST.format(name="one")

    run_tests(project_root=tmp_path)
    run_tests(project_root=tmp_path, command_timeout=8)
    run_manifest_tests(path, project_root=tmp_path)
    run_manifest_tests(path, project_root=tmp_path, command_timeout=9)

    assert limits == [600, 8, 600, 9]


def test_verify_applies_the_chosen_limit_to_its_tests_stage(
    tmp_path, monkeypatch, capsys, limits
) -> None:
    _project(tmp_path, "one", "two")
    monkeypatch.chdir(tmp_path)
    args = ["verify", "--no-changed-scope", "--advisory"]

    assert main(args) == 0, capsys.readouterr().out
    assert main([*args, "--test-command-timeout", "7"]) == 0
    assert limits == [600, 7]


def test_every_kind_of_tests_stage_uses_the_chosen_limit(
    tmp_path, monkeypatch, limits
) -> None:
    _project(tmp_path, "one", "two")
    selected = [MANIFEST.format(name="one")]
    # Commands without reusable runtime evidence still have to run.
    monkeypatch.setattr(
        verify,
        "_partition_reused_test_commands",
        lambda active, run: (
            [],
            [(m.validate_commands[0], m.slug) for m in active],
        ),
    )
    for scope in ({}, {"manifest_paths": selected}):
        for reuse in ({}, {"evidence_run": object(), "reuse_ordinary_tests": True}):
            stage = verify._tests_stage(
                tmp_path, "manifests/", False, command_timeout=7, **scope, **reuse
            )
            assert stage.success is True, stage

    assert limits == [7] * 4


def test_a_command_over_the_limit_is_stopped_and_fails(
    tmp_path, monkeypatch, capsys
) -> None:
    _project(tmp_path, "slow", body="__import__('time').sleep(60)")
    monkeypatch.chdir(tmp_path)

    started = time.monotonic()
    code = main(["test", "--json", "--command-timeout", "1"])

    assert code == 1
    assert time.monotonic() - started < 30
    assert "Command timed out after 1s" in json.dumps(
        json.loads(capsys.readouterr().out)
    )


@pytest.mark.parametrize(
    "command",
    [["test", "--command-timeout"], ["verify", "--test-command-timeout"]],
)
def test_the_limit_must_be_a_positive_number_of_seconds(command, capsys) -> None:
    parser = build_parser()
    for value in ("0", "-1", "1.5", "none"):
        with pytest.raises(SystemExit) as stopped:
            parser.parse_args([*command, value])
        assert stopped.value.code == 2
        assert "must be a positive integer" in capsys.readouterr().err
