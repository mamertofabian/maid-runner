"""Regressions for test paths in shell-wrapped validate commands."""

from __future__ import annotations

from pathlib import Path

import yaml

from maid_runner.core import _test_command_targets as command_targets
from maid_runner.core.plan_lock import create_plan_lock

_FRONTEND_TESTS = (
    "apps/frontend/src/lib/shared/services/uploadHold.test.ts",
    "apps/frontend/src/lib/shared/stores/uploadHoldNotice.test.ts",
)


def _write_frontend_tests(root: Path) -> None:
    for path in _FRONTEND_TESTS:
        full = root / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(
            "import { expect, it } from 'vitest';\n"
            "it('holds uploads', () => { expect(1).toBe(1); });\n"
        )


def _inner_script() -> str:
    return "cd apps/frontend && pnpm exec vitest run " + " ".join(
        path.removeprefix("apps/frontend/") for path in _FRONTEND_TESTS
    )


def test_plan_lock_accepts_lc_script_ending_in_test_file(tmp_path: Path) -> None:
    _write_frontend_tests(tmp_path)
    (tmp_path / "manifests").mkdir()
    manifest_path = tmp_path / "manifests" / "upload-hold.manifest.yaml"
    command = f"bash -lc '{_inner_script()}' maid-test-files " + " ".join(
        _FRONTEND_TESTS
    )
    manifest_path.write_text(
        yaml.safe_dump(
            {
                "schema": "2",
                "goal": "Show an upload hold notice",
                "type": "fix",
                "created": "2026-12-12T00:00:00Z",
                "files": {
                    "scope": [
                        {"path": "apps/frontend/src/lib/x.ts", "reason": "Notice"}
                    ]
                },
                "validate": [command],
            },
            sort_keys=False,
        )
    )

    lock = create_plan_lock(manifest_path, tmp_path)

    assert set(lock.test_hashes) == set(_FRONTEND_TESTS)


def test_lc_script_test_paths_resolve_against_script_cd(tmp_path: Path) -> None:
    _write_frontend_tests(tmp_path)
    command = ("bash", "-lc", _inner_script())

    paths = command_targets.test_paths_from_validate_command(command, tmp_path)

    assert sorted(paths) == sorted(_FRONTEND_TESTS)


def test_c_script_test_path_is_discovered(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_hold.py").write_text("def test_x():\n    pass\n")
    command = ("sh", "-c", "python -m pytest -q tests/test_hold.py")

    paths = command_targets.test_paths_from_validate_command(command, tmp_path)

    assert paths == ["tests/test_hold.py"]


def test_unwrapped_runner_command_paths_are_unchanged(tmp_path: Path) -> None:
    _write_frontend_tests(tmp_path)
    command = ("pnpm", "exec", "vitest", "run", *_FRONTEND_TESTS)

    paths = command_targets.test_paths_from_validate_command(command, tmp_path)

    assert paths == list(_FRONTEND_TESTS)


def test_arguments_after_script_are_kept_verbatim(tmp_path: Path) -> None:
    spaced = tmp_path / "tests" / "my dir"
    spaced.mkdir(parents=True)
    (spaced / "test_a.py").write_text("def test_a():\n    assert True\n")
    command = ("bash", "-c", 'pytest "$@"', "name", "tests/my dir/test_a.py")

    paths = command_targets.test_paths_from_validate_command(command, tmp_path)

    assert paths == ["tests/my dir/test_a.py"]


def test_script_glob_expands_to_matching_test_files(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    for name in ("test_a.py", "test_b.py"):
        (tmp_path / "tests" / name).write_text("def test_x():\n    assert True\n")
    command = ("bash", "-c", "python -m pytest -q tests/test_*.py")

    paths = command_targets.test_paths_from_validate_command(command, tmp_path)

    assert paths == ["tests/test_a.py", "tests/test_b.py"]


def test_c_and_lc_wrappers_read_trailing_arguments_alike(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    # Operands after the script are scanned as declared test paths, including
    # the one bash binds to $0; both wrapper spellings must agree on that.
    script = 'pytest "$@"'

    plain = command_targets.test_paths_from_validate_command(
        ("bash", "-c", script, "tests/test_a.py"), tmp_path
    )
    login = command_targets.test_paths_from_validate_command(
        ("bash", "-lc", script, "tests/test_a.py"), tmp_path
    )

    assert plain == login == ["tests/test_a.py"]


def test_shell_wrapper_after_cd_segment_reads_its_script(tmp_path: Path) -> None:
    _write_frontend_tests(tmp_path)
    inner = "pnpm exec vitest run src/lib/shared/services/uploadHold.test.ts"
    commands = (
        ("cd", "apps/frontend", "&&", "bash", "-lc", inner),
        ("bash", "-c", f"cd apps/frontend && bash -lc '{inner}'"),
    )

    results = [
        command_targets.test_paths_from_validate_command(command, tmp_path)
        for command in commands
    ]

    assert results == [[_FRONTEND_TESTS[0]], [_FRONTEND_TESTS[0]]]
