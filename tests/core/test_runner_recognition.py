"""Behavioral contract for the public recognition of test commands and test files."""

from __future__ import annotations

import shlex
from dataclasses import FrozenInstanceError

import pytest

# (words before the runner's own arguments, runner, the runner's arguments)
RECOGNISED = [
    ("pytest", "pytest", "tests/test_a.py -v"),
    ("pytest", "pytest", ""),
    ("py.test", "py.test", "tests/test_a.py"),
    ("uv run python -m pytest", "pytest", "tests/test_a.py tests/test_b.py -q"),
    ("uv run --group dev pytest", "pytest", "tests/test_a.py"),
    ("poetry run pytest", "pytest", "tests/test_a.py"),
    ("python3 -m unittest", "unittest", "tests/test_a.py"),
    ("python manage.py test", "django", "app.tests"),
    ("npx vitest", "vitest", "run src/a.test.ts"),
    ("pnpm -C web exec vitest", "vitest", "run src/a.test.ts"),
    ("npx jest", "jest", "src/a.test.ts"),
    ("node --test", "node", "src/a.test.mjs"),
    ("cargo test", "cargo", "--test api"),
    ("forge test", "forge", "--match-path test/A.t.sol"),
    ("pdm run pytest", "pytest", "tests/test_a.py"),
    ("coverage run -m pytest", "pytest", "tests/test_a.py"),
    ("dotenv -- pytest", "pytest", "tests/test_a.py"),
    ("django-admin test", "django", "app.tests"),
    ("npm exec vitest", "vitest", "run src/a.test.ts"),
    ("yarn vitest", "vitest", "run src/a.test.ts"),
    ("bunx vitest", "vitest", "run src/a.test.ts"),
    ("node node_modules/vitest/vitest.mjs", "vitest", "run src/a.test.ts"),
    ("npx playwright test", "playwright", "e2e/a.spec.ts"),
    ("bun test", "bun", "src/a.test.ts"),
    ("deno test", "deno", "src/a.test.ts"),
    # Recognised, but the launcher shows why a caller must not wave them through.
    ("/tmp/other/pytest", "pytest", "tests/test_a.py"),
    ("PYTEST_ADDOPTS=-kfast pytest", "pytest", "tests/test_a.py"),
    ("env -u HOME PYTHONPATH=other pytest", "pytest", "tests/test_a.py"),
    ("uv run --with other pytest", "pytest", "tests/test_a.py"),
    ("docker exec box pytest", "pytest", "tests/test_a.py"),
    # Options are reported, not judged.
    ("pytest", "pytest", "tests/test_a.py -k fast --collect-only -p other"),
]


@pytest.mark.parametrize(("launcher", "runner", "arguments"), RECOGNISED)
def test_recognised_command_is_split_without_losing_a_word(launcher, runner, arguments):
    from maid_runner.core.runner_recognition import (
        RunnerCommand,
        recognize_runner_command,
    )

    command = tuple(shlex.split(f"{launcher} {arguments}"))
    recognised = recognize_runner_command(command)

    assert recognised == RunnerCommand(
        runner=runner,
        launcher=tuple(shlex.split(launcher)),
        arguments=tuple(shlex.split(arguments)),
    )
    assert recognised.runner == runner
    assert recognised.launcher + recognised.arguments == command
    with pytest.raises(FrozenInstanceError):
        recognised.arguments = ()


@pytest.mark.parametrize(
    "command",
    [
        (),
        ("",),
        ("uv", "run", "maid", "validate", "manifests/a.manifest.yaml"),
        ("make", "test"),
        ("python", "tests/test_a.py"),
        ("python", "-c", "import pytest"),
        ("echo", "pytest", "tests/test_a.py"),
        ("bash", "-c", "pytest tests/test_a.py"),
    ],
)
def test_other_commands_are_not_recognised(command):
    from maid_runner.core.runner_recognition import recognize_runner_command

    assert recognize_runner_command(("pytest", "tests/test_a.py")) is not None
    assert recognize_runner_command(command) is None


@pytest.mark.parametrize(
    "command",
    [
        ("pytest", "tests/test_a.py", "&&", "make", "clean"),
        ("pytest", "tests/test_a.py", "||", "true"),
        ("pytest", "tests/test_a.py;", "make", "clean"),
        ("pytest", "tests/test_a.py", "&"),
        ("pytest", "tests/test_a.py", "|", "tee", "log"),
        ("pytest", "tests/test_a.py", ">", "log"),
        ("pytest", "<", "list"),
        ("pytest", "tests/test_a.py&"),
        ("pytest", "tests/test_a.py>log"),
        ("pytest", "tests/test_a.py", "2>&1"),
        ("pytest", "tests/test_a.py<list"),
        ("pytest", "-k", "a|b"),
        ("pytest", "-k", "(a"),
        ("pytest", "-k", "a)"),
        ("pytest", "$TESTS"),
        ("pytest", "`make list`"),
        ("pytest", "tests/test_a.py\nmake clean"),
        ("pytest", "tests/test_a.py\rmake clean"),
        ("PYTHONPATH=$OTHER", "pytest", "tests/test_a.py"),
        ("uv", "run", "--with", "$OTHER", "pytest", "tests/test_a.py"),
        ("docker", "exec", "`id`", "pytest", "tests/test_a.py"),
        ("docker", "exec", "box;id", "pytest", "tests/test_a.py"),
        ("make", "clean", "&&", "pytest", "tests/test_a.py"),
    ],
)
def test_command_with_shell_syntax_is_not_recognised(command):
    from maid_runner.core.runner_recognition import recognize_runner_command

    assert recognize_runner_command(("pytest", "tests/test_a.py")) is not None
    assert recognize_runner_command(command) is None


def test_registered_wrapper_is_recognised_only_when_passed():
    from maid_runner.core.config import TestRunnerWrapperConfig as WrapperConfig
    from maid_runner.core.runner_recognition import (
        RunnerCommand,
        recognize_runner_command,
    )

    command = ("scripts/check", "tests/test_a.py")
    wrapper = WrapperConfig(command="scripts/check", runner="django")
    nested = ("uv", "run", *command)

    assert recognize_runner_command(command) is None
    assert recognize_runner_command(command, (wrapper,)) == RunnerCommand(
        runner="django", launcher=("scripts/check",), arguments=("tests/test_a.py",)
    )
    assert recognize_runner_command(nested, (wrapper,)) == RunnerCommand(
        runner="django",
        launcher=("uv", "run", "scripts/check"),
        arguments=("tests/test_a.py",),
    )


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_limit.py",
        "./tests/test_limit.py",
        "tests\\test_limit.py",
        "tests/limit_test.py",
        "app/tests.py",
        "src/limit.test.ts",
        "src/limit.spec.tsx",
        "e2e/limit.cy.ts",
        "Api/LimitTests.cs",
        "test/Limit.t.sol",
        "tests/limit.rs",
        "crates/api/tests/limit.rs",
        "tests/conftest_limits/test_limit.py",
    ],
)
def test_file_a_runner_collects_by_name_is_a_test_file(path):
    from maid_runner.core.runner_recognition import is_collected_test_path

    assert is_collected_test_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "conftest.py",
        "tests/conftest.py",
        "tests\\conftest.py",
        "tests/helpers.py",
        "tests/__init__.py",
        "tests/fixtures/test_data.json",
        "pytest.ini",
        "vitest.config.ts",
        "src/limit.py",
        "src/limit.rs",
        # Cargo treats files in folders below tests/ as shared modules.
        "tests/common/mod.rs",
        "tests/common/limit.rs",
        "tests/support/limit.rs",
        "crates/api/tests/support/limit.rs",
        "tests/mod.rs",
        # Not a path inside the repository.
        "",
        "/repo/tests/test_limit.py",
        "../tests/test_limit.py",
        "tests/../../test_limit.py",
        "..\\test_limit.py",
        "C:\\repo\\tests\\test_limit.py",
        "C:test_limit.py",
        "d:/repo/test_limit.py",
        "//server/share/test_limit.py",
        "a/../tests/test_limit.py",
        "tests/test_limit.py\n",
        "tests/a\x00/test_limit.py",
        "tests/a\x7f/test_limit.py",
        "tests/a\x80/test_limit.py",
        "tests/a\x9f/test_limit.py",
    ],
)
def test_helper_configuration_or_outside_path_is_not_a_test_file(path):
    from maid_runner.core.runner_recognition import is_collected_test_path

    assert is_collected_test_path("tests/test_limit.py") is True
    assert is_collected_test_path(path) is False
