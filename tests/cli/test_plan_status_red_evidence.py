"""Whether ``maid plan status`` agrees with ``maid verify`` about red evidence (136-10a)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.core.chain import ManifestChain
from maid_runner.core.plan_lock import PlanLock, enforce_plan_locks

TEST = "tests/test_demo.py"
COMMAND = f"{sys.executable} -m pytest -q {TEST}"
OTHER = f"{sys.executable} -m pytest -q tests/test_other.py"
LOCK = ".maid/plan-locks/demo-task.lock.json"


def _command(command, exit_code, classification=None):
    names = {0: "not_red", 1: "red"}
    return {
        "command": command,
        "exit_code": exit_code,
        "output_tail": "",
        "classification": classification or names.get(exit_code, "invalid"),
    }


def _evidence(*commands, **changes):
    return {
        "red": any(command["classification"] == "red" for command in commands),
        "captured_at": "2026-12-25T00:00:00+00:00",
        "commands": list(commands),
        **changes,
    }


class Project:
    """A project with one locked manifest whose recorded evidence can be replaced."""

    def __init__(self, root: Path, capsys, validate=(COMMAND,), files=None) -> None:
        self.root, self._capsys = root, capsys
        self.manifest = root / "manifests/demo-task.manifest.yaml"
        self.lock = root / LOCK
        for folder in ("manifests", "src", "tests"):
            (root / folder).mkdir()
        (root / TEST).write_text(
            "def test_demo():\n    from src.demo import demo\n\n    assert demo() == 1\n"
        )
        (root / "tests/test_other.py").write_text("def test_x():\n    assert 1\n")
        contract = {
            "schema": "2",
            "goal": "Demo task",
            "type": "feature",
            "created": "2026-12-25T00:00:00Z",
            "files": files
            or {
                "create": [
                    {
                        "path": "src/demo.py",
                        "artifacts": [
                            {
                                "kind": "function",
                                "name": "demo",
                                "args": [],
                                "returns": "int",
                            }
                        ],
                    }
                ],
                "read": [TEST],
            },
            "validate": list(validate),
        }
        self.manifest.write_text(yaml.safe_dump(contract))
        assert self.plan("lock", "--no-run")[0] == 0

    def plan(self, action, *options):
        self._capsys.readouterr()
        code = main(["plan", action, str(self.manifest), *options])
        return code, self._capsys.readouterr().out

    def record(self, **changes):
        self.lock.write_text(
            json.dumps({**json.loads(self.lock.read_text()), **changes})
        )

    def status(self):
        code, output = self.plan("status", "--json")
        return code, json.loads(output)

    def verify_accepts(self):
        return not enforce_plan_locks(
            ManifestChain(self.root / "manifests", self.root), self.root, True, True
        )


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    return Project(tmp_path, capsys)


@pytest.mark.parametrize(
    "evidence, problem",
    [
        (_evidence(_command(COMMAND, 1)), None),
        (None, "no red evidence is recorded"),
        (_evidence(_command(COMMAND, 0)), "no command failed"),
        (_evidence(_command(COMMAND, 2)), f"`{COMMAND}` ended with exit code 2"),
        (_evidence(_command(COMMAND, 124)), "exit code 124, which is not a failing"),
        (_evidence(_command(COMMAND, 0, "red")), "malformed"),
        (_evidence(_command(COMMAND, 1), red=False), "malformed"),
        (_evidence(_command(COMMAND, 1), mode="other"), "malformed"),
        (_evidence(_command(OTHER, 1)), "do not match the locked validate commands"),
        (_evidence(), "do not match the locked validate commands"),
        ({"red": True}, "malformed"),
        (
            _evidence(_command(COMMAND, 0), mode="test_only_green"),
            "non-test writable path",
        ),
    ],
)
def test_status_judges_evidence_as_verify_does(project, evidence, problem):
    project.record(red_evidence=evidence)

    code, status = project.status()
    text_code, text = project.plan("status")

    assert status["red_evidence_valid"] is (problem is None)
    assert status["red_evidence_valid"] is project.verify_accepts()
    if problem is None:
        assert status["red_evidence_problem"] is None
        assert "  Accepted by --require-red-evidence: yes\n" in text
    else:
        assert problem in status["red_evidence_problem"]
        assert f"-red-evidence: no, {status['red_evidence_problem']}\n" in text
    # The exit code still reports only whether the plan was changed.
    assert (code, text_code) == (0, 0)
    assert status["red_evidence"] == evidence


def test_one_unusable_command_spoils_a_red_one(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    project = Project(tmp_path, capsys, validate=(COMMAND, OTHER))
    project.record(red_evidence=_evidence(_command(COMMAND, 1), _command(OTHER, 4)))

    status = project.status()[1]

    assert status["red_evidence_valid"] is project.verify_accepts() is False
    assert status["red_evidence_problem"] == (
        f"`{OTHER}` ended with exit code 4, which is not a failing test"
    )


def test_evidence_of_a_stashed_revision_is_accepted(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    project = Project(tmp_path, capsys, validate=(COMMAND, OTHER))
    attributed = {"phase": "stashed", "command": COMMAND, "test_files": [TEST]}
    evidence = _evidence(
        _command(COMMAND, 1),
        _command(OTHER, 2),
        mode="stash_restoration",
        restored_captured_at="2026-12-25T00:00:01+00:00",
        restored_commands=[_command(COMMAND, 0), _command(OTHER, 0)],
        behavioral_red_commands=[attributed],
    )
    project.record(red_evidence=evidence)

    status = project.status()[1]

    assert status["red_evidence_valid"] is project.verify_accepts() is True


def test_legacy_baseline_is_accepted(project):
    (project.root / "src/demo.py").write_text("def demo() -> int:\n    return 1\n")
    (project.root / ".gitignore").write_text("__pycache__/\n")
    project.lock.unlink()
    for command in (
        "init -q",
        "add .gitignore manifests src tests",
        "-c user.name=T -c user.email=t@example.com commit -q -m base",
    ):
        subprocess.run(["git", *command.split()], cwd=project.root, check=True)
    assert project.plan("lock", "--legacy-baseline", "--reason", "older")[0] == 0

    status = project.status()[1]

    assert status["red_evidence"] is None and status["legacy_baseline"]
    assert status["red_evidence_valid"] is project.verify_accepts() is True


@pytest.mark.parametrize("also_red", [False, True])
def test_unusable_legacy_baseline_is_not_accepted(project, also_red):
    red = _evidence(_command(COMMAND, 1)) if also_red else None
    project.record(red_evidence=red, legacy_baseline={"kind": "legacy_baseline"})

    status = project.status()[1]

    assert status["red_evidence_valid"] is project.verify_accepts() is False
    assert status["red_evidence_problem"] == (
        "red evidence and a legacy baseline are both recorded"
        if also_red
        else "the legacy baseline is invalid"
    )


def test_passing_tests_are_accepted_if_only_tests_may_change(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    tests = [{"kind": "test_function", "name": "test_demo"}]
    files = {"edit": [{"path": TEST, "artifacts": tests}]}
    project = Project(tmp_path, capsys, files=files)
    project.record(red_evidence=_evidence(_command(COMMAND, 0), mode="test_only_green"))

    status = project.status()[1]

    assert status["red_evidence_valid"] is project.verify_accepts() is True


def test_evidence_of_a_plain_revision_after_the_implementation_is_reported(project):
    """It is saved and exits 0 although no changed test failed."""
    assert project.plan("revise", "--reason", "capture")[0] == 0
    assert project.status()[1]["red_evidence_valid"] is True
    (project.root / "src/demo.py").write_text("def demo() -> int:\n    return 1\n")
    test = project.root / TEST
    test.write_text(f"{test.read_text()}    assert demo() < 2\n")

    assert project.plan("revise", "--reason", "again")[0] == 0

    code, status = project.status()
    assert (code, status["red_evidence_valid"]) == (0, False)
    assert "no command failed" in status["red_evidence_problem"]


def test_changed_plan_and_evidence_are_reported_separately(project):
    project.record(red_evidence=_evidence(_command(COMMAND, 1)))
    (project.root / TEST).write_text("def test_demo():\n    assert True\n")

    code, status = project.status()

    assert (code, status["red_evidence_valid"]) == (1, True)
    assert status["test_files"][TEST]["match"] is False


def test_plan_without_a_lock_has_no_evidence_to_judge(project):
    project.lock.unlink()

    assert project.status() == (
        0,
        {
            "manifest_path": str(project.manifest),
            "lock_path": LOCK,
            "locked": False,
        },
    )


def test_problem_can_be_asked_for_a_loaded_lock(project):
    from maid_runner.core.plan_lock import red_evidence_problem

    project.record(red_evidence=_evidence(_command(COMMAND, 0)))
    lock = PlanLock.load(project.lock)

    problem = red_evidence_problem(lock, project.lock, project.root)

    assert problem == "no command failed before the implementation"
