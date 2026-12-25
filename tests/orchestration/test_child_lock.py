"""Behavioral contract for the red check, the lock and the promotion (136-10b)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.orchestration.run_harness import DRAFT, draft_text, open_run

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="needs pidfd"
)

SLUG = "add-limit"
TEST = "tests/test_add_limit.py"
LOCK = f".maid/plan-locks/{SLUG}.lock.json"
PROMOTED = f"manifests/{SLUG}.manifest.yaml"
RED = (
    "def test_higher():\n    from add_limit import higher\n\n    assert higher() == 2\n"
)
# Prints the answers of its table, or runs the real maid.
MAID = """\
import json, os, pathlib, subprocess, sys
table = json.loads(pathlib.Path({table!r}).read_text())
name = " ".join(sys.argv[1:3])
real = [str(pathlib.Path(sys.executable).parent / "maid"), *sys.argv[1:]]
answer = table.get(name, {{}})
done = subprocess.run(real) if answer.get("run", True) else None
for path, text in answer.get("write", {{}}).items():
    pathlib.Path(path).write_text(text)
print(answer.get("print", ""), end="")
sys.exit(answer.get("exit", done.returncode if done else 0))
"""


class Child:
    """A run whose approved draft and tests are in the worktree."""

    def __init__(self, harness, tmp_path) -> None:
        self.harness, self._folder = harness, tmp_path
        self.answers: dict[str, dict] = {}
        self.write(DRAFT.format(SLUG), self.contract())
        self.write(TEST, RED)

    @staticmethod
    def contract(*commands):
        listed = commands or (f"python -m pytest {TEST} -q",)
        head = draft_text(SLUG).partition("validate:\n")[0]
        test = f"  - path: {TEST}\n    artifacts:\n"
        test += "    - kind: test_function\n      name: test_higher\n"
        return f"{head}{test}validate:\n" + "".join(f"- {item}\n" for item in listed)

    def write(self, name, text) -> Path:
        path = self.harness.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def read(self, name):
        path = self.harness.path / name
        return path.read_text() if path.exists() else None

    def context(self, **changes):
        from maid_runner.orchestration.driver_commands import DriverSettings

        table = self._folder / "answers.json"
        table.write_text(json.dumps(self.answers))
        script = self._folder / "maid.py"
        script.write_text(MAID.format(table=str(table)))
        driver = DriverSettings(maid=(sys.executable, str(script)))
        return self.harness.context(**{"driver": driver, **changes})

    @property
    def files(self):
        names = (DRAFT.format(SLUG), PROMOTED, LOCK)
        return {name: self.read(name) for name in names}


@pytest.fixture
def child(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for harness in open_run(tmp_path, monkeypatch):
        yield Child(harness, tmp_path)


def _blocked(function, *arguments):
    from maid_runner.orchestration.run_session import RunBlockedError

    with pytest.raises(RunBlockedError) as caught:
        function(*arguments)
    return caught.value.reason.value, caught.value.detail


def test_files_of_a_child_follow_its_slug():
    from maid_runner.orchestration.child_lock import ChildFiles, child_files

    files = child_files(SLUG)

    assert files == ChildFiles(draft=DRAFT.format(SLUG), promoted=PROMOTED, lock=LOCK)
    assert (files.draft, files.promoted, files.lock) == (
        DRAFT.format(SLUG),
        PROMOTED,
        LOCK,
    )


# --- The red check -------------------------------------------------------------


def test_failing_test_is_red(child):
    from maid_runner.orchestration.child_lock import RedCheck, check_red

    check = check_red(child.context(), SLUG)

    assert isinstance(check, RedCheck)
    assert check.problems == ()
    assert f"$ python -m pytest {TEST} -q\nexit code 1\n" in check.output
    assert "No module named 'add_limit'" in check.output
    assert child.read(LOCK) is None


FIXTURE = """\
import pytest

@pytest.fixture
def higher():
    from add_limit import higher
    return higher

def test_higher(higher):
    assert higher() == 2
"""


def test_error_in_a_fixture_is_red(child):
    from maid_runner.orchestration.child_lock import check_red

    child.write(TEST, FIXTURE)

    assert check_red(child.context(), SLUG).problems == ()


LONG = "tests/test_long.py"
LONG_FAILURE = """\
import unittest


class TestLong(unittest.TestCase):
    def test_long(self):
        self.fail("a long line of text\\n" * 1500)
"""


def test_long_output_is_read_as_a_whole(child):
    from maid_runner.orchestration.child_lock import check_red

    child.write(TEST, LONG_FAILURE)
    command = f"python -m unittest {TEST}"
    child.write(DRAFT.format(SLUG), child.contract(command))

    check = check_red(child.context(), SLUG)

    assert check.problems == ()
    assert "FAIL: test_long" in check.output and "FAILED (failures=1)" in check.output


# pytest cannot load this class, but the rest of its file.
BROKEN_CLASS = """\
import pytest


class TestBroken:
    @pytest.mark.parametrize("limit", [1])
    def test_limit(self):
        assert limit
"""


@pytest.mark.parametrize(
    "test, commands, expected",
    [
        ("def test_higher():\n    assert True\n", (), "no test command fails"),
        ("import add_limit\n", (), "exit code 2"),
        (
            "import add_limit\n",
            (f"python -m pytest {TEST} -q -n 2",),
            "found and loaded",
        ),
        *(
            (test, (f"python -m pytest {TEST} -q {options}",), "found and loaded")
            for test, options in (
                ("import add_limit\n", "-n 2 --tb=no"),
                ("import add_limit\n", "-n 2 --tb=no --no-summary"),
                ("import add_limit\n", "--continue-on-collection-errors --tb=no"),
                (BROKEN_CLASS, "--continue-on-collection-errors --tb=no"),
                (f"{BROKEN_CLASS}\n\n{RED}", "-n 2 --tb=no"),
                (f"{BROKEN_CLASS}\n\n{RED}", "-n 2 --tb=no -rf"),
            )
        ),
        (RED, (f"python -m pytest {TEST} -qq",), "how many tests failed"),
        # The long message of the second file hides what the first one says.
        (
            "import add_limit\n",
            (f"python -m unittest {TEST} {LONG}",),
            "found and loaded",
        ),
        ("X = 1\n", (), "exit code 5"),
        (None, (), "exit code 4"),
        (
            "def test_higher():\n    assert True\n",
            (f"python -m pytest {TEST} -q", "python -c 'raise SystemExit(1)'"),
            "no test command fails",
        ),
        (
            RED,
            (f"python -m pytest {TEST} -q", "python -c 'raise SystemExit(3)'"),
            "exit code 3",
        ),
        (RED, (f"python -m pytest {TEST} -q", "no-such-tool x"), "no-such-tool"),
        (
            "import os\n\n\ndef test_higher():\n    os.abort()\n",
            (),
            "did not run to its end",
        ),
    ],
)
def test_what_is_not_red_goes_back(child, test, commands, expected):
    from maid_runner.orchestration.child_lock import check_red

    if test is None:
        (child.harness.path / TEST).unlink()
    else:
        child.write(TEST, test)
    child.write(LONG, LONG_FAILURE)
    child.write(DRAFT.format(SLUG), child.contract(*commands))

    problems = check_red(child.context(), SLUG).problems

    assert problems and expected in "\n".join(problems)


@pytest.mark.parametrize("options", ["-x", "-q -n 2", "-v --color=yes", "--tb=no"])
def test_options_that_only_change_the_output_keep_a_test_red(child, options):
    from maid_runner.orchestration.child_lock import check_red, lock_child

    child.write(
        DRAFT.format(SLUG), child.contract(f"python -m pytest {TEST} {options}")
    )
    context = child.context()

    assert check_red(context, SLUG).problems == ()
    assert lock_child(context, SLUG)


def test_configured_wrapper_of_a_test_runner_counts(child):
    from maid_runner.orchestration.child_lock import check_red

    child.answers["test --manifest"] = _answer(
        _result("scripts/check a", 1, err="FAILED (failures=1)")
    )
    child.write("scripts/check", "#!/bin/sh\n")
    before = check_red(child.context(), SLUG).problems
    child.write(
        ".maidrc.yaml",
        "test_runner_wrappers:\n- command: scripts/check\n  runner: django\n",
    )

    assert before and check_red(child.context(), SLUG).problems == ()


def _result(command, code, out="", err=""):
    return {
        "command": command.split(),
        "exit_code": code,
        "stdout_tail": out,
        "stderr_tail": err,
    }


def _answer(*results, **changes):
    text = json.dumps({"chain_errors": [], "results": list(results), **changes})
    return {"run": False, "print": f"{text}\n", "exit": 1}


@pytest.mark.parametrize(
    "command, out, err, red",
    [
        ("npx vitest run a.test.ts", " Test Files  1 failed (1)\n Tests  2 failed | 1 passed (3)", "", True),
        ("npx vitest run a.test.ts", "\x1b[2m      Tests \x1b[22m \x1b[31m1 failed\x1b[39m (1)", "", True),
        ("npx vitest run a.test.ts", " Test Files  1 failed (1)\n      Tests  no tests", "", False),
        ("npx jest a.test.js", "", "Test Suites: 1 failed\nTests:       1 failed, 1 total", True),
        ("npx jest a.test.js", "", "Test Suites: 1 failed, 1 total\nTests:       0 total", False),
        ("npx jest a.test.js", "", "Test Suites: 1 failed\nTests:       3 passed, 3 total", False),
        ("pytest a.py", "_ ERROR collecting a.py _\n1 failed, 1 error in 1s", "", False),
        ("pytest a.py", "_ ERROR collecting a.py _\n1 failed in 1s", "", True),
        ("pytest a.py", "FAILED b.py::test_x\nERROR a.py\n1 failed, 1 error in 1s", "", False),
        ("pytest a.py", "FAILED b.py::test_x\nERROR a.py - ImportError\n1 failed, 1 error in 1s", "", False),
        ("pytest a.py", "1 failed, 1 error in 1s", "", False),
        ("pytest a.py", "ERROR a.py::test_y\n1 failed, 1 error in 1s", "", True),
        ("pytest a.py", "ERROR collecting data\n1 failed in 1s", "", True),
        ("pytest a.py", "x says 1 failed in 2s", "", False),
        ("pytest a.py", "x says 1 failed in 2s\n3 passed in 1s", "", False),
        ("pytest a.py", "ERROR    root:a.py:3 no\n1 failed in 1s", "", True),
        ("pytest a.py", "FAILED a.py::test_x[_FailedTest] - Test suite failed to run\n1 failed in 1s", "", True),
        ("pytest a.py", "E  Failed Suites 1, 1 error during collection\n1 failed in 1s", "", True),
        ("pytest a.py", "3 passed in 1s", "", False),
        ("pytest a.py", "== \x1b[31m1 failed\x1b[0m, 2 passed in 61.2s (0:01:01) ==", "", True),
        ("pytest a.py", "2 passed, 1 error in 0.1s", "", False),
        ("pytest a.py", "FAILED a.py::test_x - assert 1", "", False),
        ("pytest a.py", "ERROR a.py", "", False),
        ("pytest a.py", "ERROR a.py::TestX - Failed\n1 passed, 1 error in 1s", "", False),
        ("pytest a.py", "ERROR a.py::TestX::test_y - E\n1 passed, 1 error in 1s", "", True),
        ("pytest a.py", "ERROR a.py::test_y\nERROR a.py::test_z\n2 errors in 1s", "", True),
        ("pytest a.py", "FAILED a.py::test_x\n1 failed, 1 error in 1s", "", False),
        ("pytest a.py", "1 failed in 1s\n3 passed in 1s", "", False),
        ("pytest a.py", "1 failed, 1 warning, 2 subtests passed in 1s", "", True),
        ("npx jest a.test.js", "", "Tests:  1 failed\nTests:  3 passed", False),
        ("python -m unittest t", "", "OK (skipped=1)", False),
        ("pytest a.py", "a.py::test_x[1 failed] PASSED\n3 passed in 1s", "", False),
        ("python -m unittest t", "", "FAILED (failures=1)", True),
        ("python -m unittest t", "", "ERROR: t (unittest.loader._FailedTest.t)\nFAILED (errors=1)", False),
        ("python -m unittest t", "", "ERROR: t (unittest.loader._FailedTest)\nFAILED (errors=1)", False),
        ("python -m unittest t", "", "AssertionError: _FailedTest\nFAILED (failures=1)", True),
        ("python -m unittest t", "", "Fatal Python error", False),
        ("npx jest a.test.js", "", "  ● Test suite failed to run\nTests:       1 failed, 1 total", False),
        ("npx jest a.test.js", "", "  ● shows Test suite failed to run\nTests:       1 failed, 1 total", True),
        ("npx vitest run a.test.ts", " Tests  1 failed (1)", "⎯⎯ Failed Suites 1 ⎯⎯", False),
        ("npx vitest run a.test.ts", " Tests  1 failed (1)", "Error: Failed Suites 1", True),
        ("pytest a.py", "0 failed, 3 passed in 1s", "", False),
        ("npx playwright test a.spec.ts", "", "", True),
        ("maid validate x --mode behavioral", "", "1 failed", False),
        ("ruff check a.py", "1 failed", "", False),
    ],
)  # fmt: skip
def test_output_shows_whether_a_test_failed(child, command, out, err, red):
    from maid_runner.orchestration.child_lock import check_red

    child.answers["test --manifest"] = _answer(_result(command, 1, out, err))

    assert (check_red(child.context(), SLUG).problems == ()) is red


def test_one_failing_command_is_enough_in_any_order(child):
    from maid_runner.orchestration.child_lock import check_red

    results = [
        _result("pytest a.py", 1, "1 failed in 1s"),
        _result("ruff check a.py", 1),
        _result("pytest b.py", 0, "1 passed in 1s"),
    ]
    child.answers["test --manifest"] = _answer(*results)
    first = check_red(child.context(), SLUG).problems
    child.answers["test --manifest"] = _answer(*reversed(results))

    assert first == check_red(child.context(), SLUG).problems == ()


@pytest.mark.parametrize(
    "command, output",
    [
        ("npx vitest run b.test.ts", "Failed Suites 1\n Tests  no tests"),
        ("pytest b.py -n 2", "ERROR b.py\n1 error in 1s"),
    ],
)
def test_file_that_cannot_be_loaded_is_not_hidden_by_another_command(
    child, command, output
):
    from maid_runner.orchestration.child_lock import check_red

    failed = _result("pytest a.py", 1, "1 failed in 1s")
    child.answers["test --manifest"] = _answer(failed, _result(command, 1, output))

    (problem,) = check_red(child.context(), SLUG).problems

    assert command in problem and output in problem


def test_red_check_reports_a_missing_maid_and_a_stop(child):
    from maid_runner.orchestration.child_lock import check_red
    from maid_runner.orchestration.driver_commands import DriverSettings
    from maid_runner.orchestration.run_session import RunStoppedError

    missing = child.context(driver=DriverSettings(maid=("no-such-maid",)))
    assert _blocked(check_red, missing, SLUG)[0] == "environment"

    with pytest.raises(RunStoppedError):
        check_red(child.context(should_stop=lambda: True), SLUG)


@pytest.mark.parametrize(
    "answer",
    [
        {"run": False, "print": "Traceback", "exit": 1},
        {"run": False, "print": '{"error": "x"}', "exit": 2},
        {"run": False, "print": "[]", "exit": 1},
        {"run": False, "print": '{"results": [1]}', "exit": 1},
        _answer({"command": ["pytest", "a.py"], "exit_code": None}),
        _answer({"command": "pytest a.py", "exit_code": 1}),
        _answer(),
        _answer(
            _result("pytest a.py", 1, "1 failed in 1s"), chain_errors=[{"code": "E1"}]
        ),
        {**_answer(_result("pytest a.py", 1, "1 failed in 1s")), "exit": 2},
    ],
)
def test_answer_of_maid_that_is_no_test_result_is_a_problem(child, answer):
    from maid_runner.orchestration.child_lock import check_red

    child.answers["test --manifest"] = answer

    (problem,) = check_red(child.context(), SLUG).problems

    assert problem.startswith("maid test could not run")


# --- Lock and promotion --------------------------------------------------------


def test_child_is_locked_and_promoted_with_valid_evidence(child):
    from maid_runner.orchestration.child_lock import lock_child, lock_problem

    draft = child.files[DRAFT.format(SLUG)]
    context = child.context()

    created = lock_child(context, SLUG)

    files = child.files
    assert files[DRAFT.format(SLUG)] is None
    assert f"created: {created!r}" in files[PROMOTED].replace('"', "'")
    lock = json.loads(files[LOCK])
    assert lock["manifest_path"] == PROMOTED and lock["red_evidence"]["red"] is True
    assert lock_problem(context, SLUG) is None
    store = child.harness.owner.store
    assert store.read_file("r1", f"locks/{SLUG}.manifest.yaml").decode() == draft


@pytest.mark.parametrize(
    "test",
    [
        "import atexit, os\n\n"
        "atexit.register(os.write, 2, b'still busy\\n' * 30)\n\n\n" + RED,
        FIXTURE.replace(
            "def test_higher(higher)",
            '@pytest.mark.parametrize("number", range(25))\n'
            "def test_higher(higher, number)",
        ),
    ],
    ids=["after", "errors"],
)
def test_result_that_a_lock_cuts_off_needs_the_red_check(child, test):
    from maid_runner.orchestration.child_lock import (
        check_red,
        lock_child,
        lock_problem,
    )

    child.write(TEST, test)
    context = child.context()

    assert check_red(context, SLUG).problems == ()
    assert lock_child(context, SLUG)
    assert lock_problem(context, SLUG, checked=True) is None
    assert "does not show" in lock_problem(context, SLUG)


PASSED = {"command": f"python -m pytest {TEST} -q", "output_tail": "1 passed"}


def _status(**changes):
    failed = {**PASSED, "exit_code": 1, "output_tail": "1 failed in 0.1s"}
    status = {
        "locked": True,
        "red_evidence_valid": True,
        "red_evidence_problem": None,
        "red_evidence": {"commands": [failed]},
        **changes,
    }
    return {"run": False, "print": json.dumps(status), "exit": 0}


def _failed(command, text, code=1):
    item = {"command": command, "exit_code": code, "output_tail": text}
    return _status(red_evidence={"commands": [item]})


@pytest.mark.parametrize(
    "command, answer, reason, expected",
    [
        ("plan lock", {"exit": 1, "print": "no evidence"}, "evidence", "no evidence"),
        ("manifest promote", {"exit": 2, "print": "no way"}, "evidence", "no way"),
        (
            "plan status",
            _status(red_evidence_valid=False, red_evidence_problem="too green"),
            "evidence",
            "too green",
        ),
        ("plan status", {**_status(), "exit": 1}, "evidence", "does not match"),
        ("plan status", _status(locked=False), "evidence", "is not locked"),
        ("plan status", _status(red_evidence=None), "evidence", "no failing test"),
        *(
            ("plan status", _failed("pytest x", text, 0), "evidence", "no failing test")
            for text in ("1 failed in 1s", "warning\n" * 30)
        ),
        (
            "plan status",
            _status(red_evidence={"commands": [{**PASSED, "exit_code": 1}]}),
            "evidence",
            "does not show failed tests",
        ),
        (
            "plan status",
            _status(
                red_evidence={
                    "commands": [
                        {"command": "maid validate x", "exit_code": 1}
                        | {"output_tail": "1 failed"}
                    ]
                }
            ),
            "evidence",
            "no failing test",
        ),
        (
            "plan status",
            _status(
                red_evidence={
                    "commands": [
                        {**PASSED, "exit_code": 1, "output_tail": "1 failed in 1s"},
                        {**PASSED, "exit_code": 1, "output_tail": "1 error in 1s"},
                    ]
                }
            ),
            "evidence",
            "does not show failed tests",
        ),
        (
            "plan status",
            _status(red_evidence={"commands": [{"command": "pytest 'x"}]}),
            "evidence",
            "cannot be read",
        ),
        (
            "plan status",
            _failed("maid validate x", "E\n" * 30),
            "evidence",
            "no failing",
        ),
        *(
            ("plan status", _failed(command, text), "evidence", "does not show")
            for command, text in (
                ("python -m pytest x", "No module named pytest"),
                ("python -m pytest x", "warning\n" * 10),
                ("python -m pytest x", "warning\n" * 30 + "3 passed in 1s"),
                ("npx jest x", "warning\n" * 30 + "Tests:  0 total"),
                ("python -m pytest x", "_ ERROR collecting x.py _\n" * 30),
            )
        ),
        ("plan status", {"run": False, "exit": 2}, "evidence", "plan status failed"),
        (
            "plan status",
            {"run": False, "print": '{"locked": true}'},
            "environment",
            "too old",
        ),
        (
            "manifest promote",
            {"write": {PROMOTED: "a: ["}, "print": ""},
            "evidence",
            SLUG,
        ),
        (
            "plan status",
            {**_status(), "write": {PROMOTED: "goal: no time\n"}},
            "evidence",
            "no created value",
        ),
    ],
)
def test_everything_is_put_back_without_valid_evidence(
    child, command, answer, reason, expected
):
    from maid_runner.orchestration.child_lock import lock_child

    child.answers[command] = answer
    before = child.files

    blocked, detail = _blocked(lock_child, child.context(), SLUG)

    assert blocked.startswith(reason) and expected in detail
    assert child.files == before
    assert before[PROMOTED] is None and before[LOCK] is None


def test_passing_tests_cannot_be_locked(child):
    from maid_runner.orchestration.child_lock import lock_child

    child.write("add_limit.py", "def higher():\n    return 2\n")
    before = child.files

    reason, _ = _blocked(lock_child, child.context(), SLUG)

    assert (reason, child.files) == ("evidence_unavailable", before)


@pytest.mark.parametrize("name", [LOCK, PROMOTED])
def test_earlier_lock_or_manifest_is_never_touched(child, name):
    from maid_runner.orchestration.child_lock import lock_child

    child.write(name, "somebody else's\n")
    before = child.files

    reason, detail = _blocked(lock_child, child.context(), SLUG)

    assert (reason, child.files) == ("recovery_ambiguous", before)
    assert name in detail


def test_link_that_leads_nowhere_is_not_touched(child):
    from maid_runner.orchestration.child_lock import lock_child

    link = child.harness.path / LOCK
    link.parent.mkdir(parents=True)
    link.symlink_to("nowhere")

    reason, _ = _blocked(lock_child, child.context(), SLUG)

    assert reason == "recovery_ambiguous" and link.is_symlink()


@pytest.mark.parametrize("linked", [False, True])
def test_draft_that_is_no_file_is_not_locked(child, linked):
    from maid_runner.orchestration.child_lock import lock_child

    draft = child.harness.path / DRAFT.format(SLUG)
    draft.rename(draft.with_name("moved.yaml"))
    if linked:
        draft.symlink_to("moved.yaml")

    reason, detail = _blocked(lock_child, child.context(), SLUG)

    assert reason == "recovery_ambiguous" and draft.name in detail
    assert draft.is_symlink() is linked


def test_stop_puts_everything_back(child):
    from maid_runner.orchestration.child_lock import lock_child
    from maid_runner.orchestration.run_session import RunStoppedError

    before = child.files

    def after_the_lock():
        return child.read(LOCK) is not None

    with pytest.raises(RunStoppedError):
        lock_child(child.context(should_stop=after_the_lock), SLUG)

    assert child.files == before


def test_interruption_puts_everything_back(child, monkeypatch):
    from maid_runner.orchestration import child_lock

    before = child.files

    def interrupted(context, slug, **options):
        raise KeyboardInterrupt

    monkeypatch.setattr(child_lock, "lock_problem", interrupted)

    with pytest.raises(KeyboardInterrupt):
        child_lock.lock_child(child.context(), SLUG)

    assert child.files == before


def test_open_step_keeps_the_files_for_recovery(child, monkeypatch):
    from maid_runner.orchestration import child_lock
    from maid_runner.orchestration.run_model import BlockReason

    run = child_lock.run_command

    def unproven(context, purpose, command):
        if purpose.startswith("promote"):
            context.owner.record_intent("command", {"purpose": purpose})
            raise child_lock.RunBlockedError(BlockReason.ENVIRONMENT, "may still run")
        return run(context, purpose, command)

    monkeypatch.setattr(child_lock, "run_command", unproven)

    reason, _ = _blocked(child_lock.lock_child, child.context(), SLUG)

    assert reason == "environment"
    assert child.read(LOCK) is not None and child.read(DRAFT.format(SLUG)) is not None


@pytest.mark.parametrize(
    "change, expected",
    [
        (lambda child: child.write(TEST, f"{RED}\n\nX = 1\n"), "does not match"),
        (
            lambda child: child.write(PROMOTED, child.contract("python -m pytest -q")),
            "does not match",
        ),
        (lambda child: (child.harness.path / PROMOTED).unlink(), "is missing"),
        (lambda child: (child.harness.path / LOCK).unlink(), "is not locked"),
        (lambda child: child.write(LOCK, "{"), "plan status failed"),
    ],
)
def test_later_change_of_the_lock_is_found(child, change, expected):
    from maid_runner.orchestration.child_lock import lock_child, lock_problem

    context = child.context()
    lock_child(context, SLUG)

    change(child)

    assert expected in lock_problem(context, SLUG)
