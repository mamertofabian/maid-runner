"""What every agent adapter must do, and a scripted agent for other tests.

A test class for an adapter inherits ``AgentAdapterContract`` and says how its CLI
prints each behaviour. ``FakeCli`` then stands in for the real CLI.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
    "additionalProperties": False,
}
RESULT = {"summary": "Done — é"}

# Plays the first step of plan.json, and leaves the rest for the next sessions.
_FAKE_CLI = """#!{python}
import json, os, pathlib, subprocess, sys, time
home = pathlib.Path({home!r})
steps = json.loads((home / "plan.json").read_text())
step = steps[0]
(home / "plan.json").write_text(json.dumps(steps[1:]))
calls = json.loads((home / "calls.json").read_text())
calls.append(dict(arguments=sys.argv[1:], environment=dict(os.environ),
                  prompt=sys.stdin.buffer.read().decode(), directory=os.getcwd()))
(home / "calls.json").write_text(json.dumps(calls))
for name, text in step.get("write", {{}}).items():
    path = pathlib.Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
for name in step.get("delete", []):
    pathlib.Path(name).unlink()
for command in step.get("run", []):
    subprocess.run(command, check=False)
sys.stdout.buffer.write(step.get("stdout", "").encode())
sys.stdout.flush()
sys.stderr.write(step.get("stderr", ""))
sys.stderr.flush()
if step.get("kill_supervisor"):
    os.kill(os.getppid(), 9)
if step.get("hang"):
    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    (home / "partial").write_text(str(child.pid))
    (home / "partial").rename(home / "hanging")
    time.sleep(60)
sys.exit(step.get("exit_code", 0))
"""


class FakeCli:
    """An executable on PATH that plays planned steps and records its calls."""

    def __init__(self, folder: Path, name: str, monkeypatch) -> None:
        self.home = folder / f"fake-{name}"
        self.home.mkdir(parents=True)
        self.executable = self.home / name
        self.executable.write_text(
            _FAKE_CLI.format(python=sys.executable, home=str(self.home))
        )
        self.executable.chmod(0o755)
        (self.home / "calls.json").write_text("[]")
        self.plan()
        monkeypatch.setenv("PATH", f"{self.home}{os.pathsep}{os.environ['PATH']}")

    def plan(self, *steps: dict) -> None:
        """Set what the next sessions do, one step for each."""
        (self.home / "plan.json").write_text(json.dumps(steps))

    @property
    def calls(self) -> list[dict]:
        return json.loads((self.home / "calls.json").read_text())

    @property
    def is_hanging(self) -> bool:
        return (self.home / "hanging").exists()

    @property
    def detached_child_runs(self) -> bool:
        """Whether the child of a hanging session still runs."""
        pid = int((self.home / "hanging").read_text())
        try:
            stat = Path(f"/proc/{pid}/stat").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return stat.rpartition(b")")[2].split()[0] not in (b"Z", b"X")

    def end_detached_child(self) -> bool:
        """End the child of a hanging session. Returns whether it still ran."""
        if not self.detached_child_runs:
            return False
        os.kill(int((self.home / "hanging").read_text()), signal.SIGKILL)
        return True


@dataclass(frozen=True)
class ScriptedAgent:
    """An adapter for a CLI that prints one JSON object. Used without a model."""

    name: str = "scripted"
    can_resume: bool = True

    def command(self, request, schema_path):
        from maid_runner.orchestration.agent_session import AgentCommand

        arguments = ["scripted", "--schema", str(schema_path)]
        for option in ("model", "effort"):
            if getattr(request, option) is not None:
                arguments += [f"--{option}", getattr(request, option)]
        if request.resume_session is not None:
            arguments += ["--resume", request.resume_session]
        return AgentCommand(tuple(arguments))

    def read_reply(self, exit_code, stdout, stderr):
        from maid_runner.orchestration.agent_session import AgentOutcome, AgentReply

        try:
            data = json.loads(stdout)
            outcome = AgentOutcome(data.pop("outcome"))
            return AgentReply(outcome=outcome, **data)
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
        if exit_code not in (0, None):
            return AgentReply(AgentOutcome.FAILED, error=stderr or "crashed")
        return AgentReply(AgentOutcome.INVALID_RESULT, error="not a reply")


def scripted_step(result=None, *, outcome="completed", **step) -> dict:
    """Return a step that answers with ``result`` in the scripted format."""
    reply = {
        "outcome": outcome,
        "result": result,
        "session_id": "session-1",
        "reported_model": "scripted-1",
        "turns": 3,
        "reported_cost": 0.25,
    }
    return {"stdout": json.dumps(reply), **step}


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="supervision needs Linux"
)
class AgentAdapterContract:
    """Inherit this and implement the first three methods."""

    executable: str
    reports_session_id = "session-1"
    reports_model = "scripted-1"

    def adapter(self):
        """Return the adapter to test."""
        raise NotImplementedError

    def step(self, behaviour: str, result=None) -> dict:
        """Return the step in which the CLI shows this behaviour.

        One of: success, no_json, usage_limit, signed_out, crash.
        """
        raise NotImplementedError

    @pytest.fixture
    def cli(self, tmp_path, monkeypatch):
        return FakeCli(tmp_path, self.executable, monkeypatch)

    @pytest.fixture
    def run(self, tmp_path):
        work = tmp_path / "work"
        work.mkdir()

        def run(should_stop=None, **changes):
            from maid_runner.orchestration.agent_session import (
                AgentRequest,
                AgentRole,
                run_agent,
            )

            record = tmp_path / f"record-{len(list(tmp_path.glob('record-*')))}"
            record.mkdir()
            values = {
                "role": AgentRole.IMPLEMENTER,
                "prompt": "Do it — é\n",
                "working_directory": work,
                "result_schema": SCHEMA,
                "timeout_seconds": 30,
                **changes,
            }
            session = run_agent(
                self.adapter(), AgentRequest(**values), record, should_stop
            )
            return session, record

        return run

    def test_contract_success_returns_the_checked_result(self, cli, run, tmp_path):
        cli.plan(self.step("success", RESULT))

        session, record = run()

        assert (session.outcome.value, session.error) == ("completed", None)
        assert session.result == RESULT
        assert session.agent == self.adapter().name
        assert session.session_id == self.reports_session_id
        assert session.reported_model == self.reports_model
        (call,) = cli.calls
        assert call["prompt"] == "Do it — é\n"
        assert "Do it" not in " ".join(call["arguments"])
        assert call["directory"] == str(tmp_path / "work")

    def test_contract_requested_and_reported_model_are_kept_apart(self, cli, run):
        cli.plan(self.step("success", RESULT), self.step("success", RESULT))

        named, _ = run(model="wanted-model", effort="high")
        unnamed, _ = run()

        assert (named.requested_model, named.requested_effort) == (
            "wanted-model",
            "high",
        )
        assert (unnamed.requested_model, unnamed.requested_effort) == (None, None)
        assert named.reported_model == unnamed.reported_model == self.reports_model
        first, second = (" ".join(call["arguments"]) for call in cli.calls)
        assert "wanted-model" in first and "high" in first
        assert "wanted-model" not in second

    def test_contract_wrong_answers_are_errors(self, cli, run):
        wrong = [{"summary": 5}, {}, {"summary": "x", "more": 1}, None, "text"]
        cli.plan(
            *(self.step("success", value) for value in wrong), self.step("no_json")
        )

        for _ in range(len(wrong) + 1):
            session, _ = run()
            assert session.outcome.value == "invalid_result"
            assert session.result is None
            assert session.error

    def test_contract_failures_are_told_apart(self, cli, run):
        expected = {
            "usage_limit": "usage_limit",
            "signed_out": "unavailable",
            "crash": "failed",
        }
        cli.plan(*map(self.step, expected))

        for behaviour, outcome in expected.items():
            session, _ = run()
            assert (behaviour, session.outcome.value) == (behaviour, outcome)
            assert session.result is None
            assert session.error

    def test_contract_success_with_a_failing_exit_code_is_a_failure(self, cli, run):
        cli.plan({**self.step("success", RESULT), "exit_code": 9})

        session, _ = run()

        assert session.outcome.value == "failed"
        assert session.result is None

    def test_contract_missing_cli_is_unavailable(self, run, monkeypatch, tmp_path):
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))

        session, _ = run()

        assert session.outcome.value == "unavailable"
        assert session.error

    def test_contract_timeout_leaves_no_process(self, cli, run):
        cli.plan({**self.step("success", RESULT), "hang": True})

        session, _ = run(timeout_seconds=3)

        assert cli.end_detached_child() is False
        assert (session.outcome.value, session.result) == ("timed_out", None)
        assert 3 <= session.duration_seconds < 20

    def test_contract_killed_supervisor_is_not_mistaken_for_a_missing_cli(
        self, cli, run
    ):
        cli.plan({**self.step("success", RESULT), "kill_supervisor": True})

        session, _ = run()

        assert (session.outcome.value, session.result) == ("unproven", None)
        assert session.error
        assert session.session_id == self.reports_session_id

    def test_contract_stop_request_leaves_no_process(self, cli, run):
        cli.plan({"hang": True})

        session, _ = run(should_stop=lambda: cli.is_hanging)

        assert cli.end_detached_child() is False
        assert (session.outcome.value, session.result) == ("stopped", None)

    def test_contract_environment_has_no_git_variables(self, cli, run, monkeypatch):
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_COUNT", "Git_Index_File"):
            monkeypatch.setenv(name, "/elsewhere")
        monkeypatch.setenv("KEPT", "yes")
        cli.plan(self.step("success", RESULT))

        run()

        environment = cli.calls[0]["environment"]
        assert [name for name in environment if name.upper().startswith("GIT_")] == []
        assert environment["KEPT"] == "yes"

    def test_contract_writer_session_is_resumed_by_its_id_or_refused(self, cli, run):
        cli.plan(self.step("success", RESULT), self.step("success", RESULT))
        if not self.adapter().can_resume:
            with pytest.raises(ValueError, match="resume"):
                run(resume_session="earlier-session")
            assert cli.calls == []
            return

        run()
        run(resume_session="earlier-session")

        fresh, resumed = (call["arguments"] for call in cli.calls)
        assert "earlier-session" not in fresh
        assert "earlier-session" in resumed

    def test_contract_cut_or_damaged_output_never_raises(self):
        step = self.step("success", RESULT)
        output = step["stdout"]
        cuts = range(0, len(output), max(1, len(output) // 60))

        for text in (*(output[:cut] for cut in cuts), "null", "[]", "3", "\0"):
            for exit_code in (0, 1, None):
                reply = self.adapter().read_reply(exit_code, text, "")
                if reply.outcome.value == "completed":
                    assert reply.result == RESULT
