"""Behavioral contract for test files that no command of a draft runs (136-19a)."""

from __future__ import annotations

import sys

import pytest

from tests.orchestration.run_harness import (
    DRAFT,
    draft_text,
    git,
    open_run,
    plan_step,
    review_step,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

OLD = "tests/test_old.py"
NEW = "python -m pytest tests/test_new.py -q"


@pytest.fixture
def run(tmp_path, monkeypatch):
    from maid_runner.orchestration.planning import start_planning

    for harness in open_run(tmp_path, monkeypatch):
        top = harness.context().workspace.path
        for name in (OLD, "tests/helper.py", "tests/conftest.py"):
            (top / name).parent.mkdir(exist_ok=True)
            (top / name).write_text("def test_old():\n    assert True\n")
        git(top, "add", "-A")
        git(top, "commit", "-qm", "old tests")
        start_planning(harness.owner, "Add a higher limit")
        yield harness


def _plan(run, section, path, *commands, corrected=False, **settings):
    """Let the planner write such a draft, and a usable one if it must correct it."""
    from maid_runner.orchestration.planning import run_planning

    head, _, _ = draft_text().partition("validate:\n")
    head += f"  {section}:\n  - {path}\n"
    text = head + "validate:\n" + "".join(f"- {command}\n" for command in commands)
    bad = plan_step("add-limit", files={DRAFT.format("add-limit"): text})
    run.cli.plan(bad, *([plan_step("add-limit")] if corrected else []), review_step())
    run_planning(run.context(**settings))
    assert run.state == "awaiting_approval"
    return [call["environment"]["MAID_RUN_SESSION"] for call in run.cli.calls]


@pytest.mark.parametrize(
    ("read", "commands"),
    [
        (OLD, [NEW]),
        (OLD, ["[python, -m, pytest, tests/test_new.py]"]),
        (OLD, ["ruff check .", NEW]),
        # Selected tests are not the whole file.
        (OLD, [f"python -m pytest {OLD}::test_old", NEW]),
        ("tests", [NEW]),
        # An earlier child of the plan writes this one.
        ("tests/test_earlier.py", [NEW]),
    ],
)
def test_test_file_that_no_command_runs_goes_back_to_the_planner(run, read, commands):
    roles = _plan(run, "read", read, *commands, corrected=True)

    assert roles == ["planner", "planner", "plan_reviewer"]
    prompt = " ".join(run.cli.calls[1]["prompt"].split())
    assert f"{DRAFT.format('add-limit')}: no command under validate runs all" in prompt
    assert (OLD if read == "tests" else f"(E230): {read}. ") in prompt
    assert "leave it out of files.read" in prompt
    assert "name the whole file, without a selector, in a command" in prompt


def test_declared_test_file_needs_a_command_too(run):
    entry = (
        f"path: {OLD}\n    artifacts:\n    - {{kind: function, name: help, args: []}}"
    )
    _plan(run, "edit", entry, NEW, corrected=True)

    assert OLD in run.cli.calls[1]["prompt"]
    assert "(E230)" in run.cli.calls[1]["prompt"]


def test_long_list_of_test_files_is_cut(run):
    top = run.context().workspace.path
    for number in range(30):
        (top / f"tests/test_n{number:02}.py").write_text(
            "def test_n():\n    assert 1\n"
        )
    git(top, "add", "-A")
    git(top, "commit", "-qm", "more tests")

    _plan(run, "read", "tests", NEW, corrected=True)

    prompt = run.cli.calls[1]["prompt"]
    assert "tests/test_n18.py and 12 more" in prompt
    assert "tests/test_n19.py" not in prompt


@pytest.mark.parametrize("options", ['-m "not slow"', "--ignore=tests/slow", "-k old"])
def test_options_of_the_project_do_not_stop_a_draft_without_its_new_tests(run, options):
    """maid test would collect the tests, but the new file does not exist yet."""
    top = run.context().workspace.path
    (top / "pytest.ini").write_text(f"[pytest]\naddopts = {options}\n")
    (top / "tests/conftest.py").write_text("raise SystemExit('tests were run')\n")
    git(top, "add", "-A")
    git(top, "commit", "-qm", "options")

    assert _plan(run, "read", "app.py", NEW) == ["planner", "plan_reviewer"]


@pytest.mark.parametrize(
    "command",
    [
        f"python -m pytest {OLD} tests/test_new.py",
        f"python -m pytest ./{OLD} -q",
        "python -m pytest tests/ -q",
        "python -m pytest . -q",
        f"[python, -m, pytest, {OLD}]",
    ],
)
def test_test_file_that_a_command_runs_may_be_read(run, command):
    assert _plan(run, "read", OLD, command) == ["planner", "plan_reviewer"]


def test_test_file_may_run_as_an_acceptance_test(run):
    more = f"{NEW}\nacceptance:\n  tests:\n  - python -m pytest {OLD} -q"

    assert _plan(run, "read", OLD, more) == ["planner", "plan_reviewer"]


@pytest.mark.parametrize(
    ("section", "path"),
    [
        ("read", "tests/helper.py"),
        ("read", "tests/conftest.py"),
        ("read", "app.py"),
        ("scope", "{path: tests/helper.py, reason: more helpers}"),
    ],
)
def test_other_files_need_no_command(run, section, path):
    assert _plan(run, section, path, NEW) == ["planner", "plan_reviewer"]


def test_epic_may_name_what_no_command_runs(run):
    from maid_runner.orchestration.planning import run_planning

    epic = "manifests/drafts/limits.epic.yaml"
    text = draft_text("limits").replace(
        "validate:\n", f"  read:\n  - {OLD}\nvalidate:\n"
    )
    text = "# manifest-kind: epic\n" + text.replace(
        "pytest tests -q", "pytest x_test.py"
    )
    run.cli.plan(plan_step("add-limit", epic=epic, files={epic: text}), review_step())

    run_planning(run.context())

    assert run.state == "awaiting_approval" and len(run.cli.calls) == 2


def test_planner_is_told_before_it_writes(run):
    _plan(run, "read", OLD, "python -m pytest tests -q")

    first = " ".join(run.cli.calls[0]["prompt"].split())

    rule = "under files.read or files.edit only if a command under validate runs all"
    assert rule in first


def test_draft_that_only_the_configured_maid_understands_is_left_to_it(run):
    from maid_runner.core.manifest import ManifestSchemaError, load_manifest
    from maid_runner.orchestration.driver_commands import DriverSettings

    newer = DriverSettings(maid=("true",))
    roles = _plan(run, "read", "app.py\nfrom_the_future: true", NEW, driver=newer)

    assert roles == ["planner", "plan_reviewer"]
    with pytest.raises(ManifestSchemaError):
        load_manifest(run.context().workspace.path / DRAFT.format("add-limit"))
