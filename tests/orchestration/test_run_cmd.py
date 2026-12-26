"""Behavioral contract for the maid run commands and their display (136-09)."""

from __future__ import annotations

import io
import json
import os
import pty
import select
import signal
import subprocess
import sys
import time

import pytest
import yaml

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_harness import (
    DRAFT,
    draft_text,
    git,
    plan_step,
    review_step,
)
from tests.orchestration.run_person import Person

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)


class Shell(Person):
    """Types commands in the project folder."""

    def __init__(self, tmp_path, monkeypatch, capsys) -> None:
        super().__init__(tmp_path, monkeypatch)
        from maid_runner.orchestration.run_control import ADAPTERS

        monkeypatch.setitem(ADAPTERS, "scripted", self.adapters["scripted"])
        monkeypatch.chdir(self.project)
        self.capsys = capsys

    def run(self, *arguments):
        """Run a command without a terminal. Returns exit code, output and errors."""
        from maid_runner.cli.commands._main import main

        code = main(["run", *arguments])
        self.id = self.id or "".join(self.store.list_runs()[:1])
        return code, *self.capsys.readouterr()

    def in_terminal(
        self,
        *arguments,
        typed="",
        ahead="",
        before_typing=None,
        until=None,
        send=None,
        output_file=None,
    ):
        """Run a command in a new terminal. Returns its exit code and output.

        ``typed`` is written once the prompt is shown, and ``ahead`` at the start.
        """
        self.capsys.readouterr()
        child, terminal = pty.fork()
        if child == 0:
            code = 99
            try:
                from maid_runner.cli.commands._main import main

                # A test run that was started in the background ignores Ctrl-C.
                signal.signal(signal.SIGINT, signal.default_int_handler)
                sys.stdin = open(0)
                sys.stdout = sys.stderr = open(1, "w")
                if output_file is not None:
                    sys.stdout = open(output_file, "w")
                code = main(["run", *arguments])
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                os._exit(code)
        os.write(terminal, ahead.encode())
        output = b""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if until is not None and until():
                os.kill(child, send)
                until = None
            if typed and b"to go on: " in output:
                if before_typing is not None:
                    before_typing()
                # Ctrl-C before the read starts would be lost, as for a person.
                _wait_until_asleep(child, deadline)
                os.write(terminal, typed.encode())
                typed = ""
            if not select.select([terminal], [], [], 0.05)[0]:
                continue
            try:
                output += os.read(terminal, 65536)
            except OSError:  # The terminal closes with its last process.
                break
        os.close(terminal)
        _, status = os.waitpid(child, 0)
        text = output.decode().replace("\r\n", "\n")
        return os.waitstatus_to_exitcode(status), text

    @property
    def state(self):
        return self.store.load(self.id).position.state.value


def _wait_until_asleep(process, deadline):
    while time.monotonic() < deadline:
        with open(f"/proc/{process}/stat") as stat:
            if stat.read().rpartition(")")[2].split()[0] in "SZ":
                return
        time.sleep(0.005)


@pytest.fixture
def shell(tmp_path, monkeypatch, capsys):
    return Shell(tmp_path, monkeypatch, capsys)


@pytest.fixture
def planned(shell):
    shell.cli.plan(plan_step("add-limit"), review_step(remarks=["Name is long."]))
    code, _, errors = shell.run("start", "Add a higher limit")
    assert (code, errors, shell.state) == (0, "", "awaiting_approval")
    return shell


# --- Start and planning --------------------------------------------------------


def test_start_plans_and_says_what_to_do_next(shell):
    shell.cli.plan(plan_step("add-limit"), review_step())
    (shell.project / "notes.txt").write_text("mine\n")

    code, output, _ = shell.run("start", "Add a higher limit", "--max-sessions", "7")

    assert code == 0
    assert f"Run {shell.id}\n" in output
    assert "1 uncommitted file" in output
    assert "planner ..." in output and "plan_reviewer ..." in output
    assert f"maid run approve {shell.id}" in output
    assert str(shell.tree) in output and "sessions: 7" in output


def test_task_can_come_from_a_file(shell):
    shell.cli.plan(plan_step("add-limit"), review_step())
    issue = shell.project / "issue.md"
    issue.write_text("Add a limit — é\n")

    for wrong in ((), ("Task", "--from-file", str(issue))):
        code, _, errors = shell.run("start", *wrong)
        assert code == 1 and "--from-file" in errors
    assert shell.store.list_runs() == ()

    assert shell.run("start", "--from-file", str(issue))[0] == 0
    assert "Add a limit — é" in shell.cli.calls[0]["prompt"]


def test_questions_are_shown_and_answered(shell):
    shell.cli.plan(plan_step(questions=["Which limit?"]))
    code, output, _ = shell.run("start", "Add a limit")
    assert code == 0 and "Which limit?" in output
    assert f"maid run answer {shell.id}" in output

    shell.cli.plan(plan_step("add-limit"), review_step())
    assert shell.run("answer", shell.id, "Ten")[0] == 0

    assert shell.state == "awaiting_approval"
    assert "Ten" in shell.cli.calls[1]["prompt"]


def test_rejected_plan_is_planned_again(planned):
    planned.cli.plan(plan_step("add-limit"), review_step())

    assert planned.run("reject", planned.id, "--feedback", "Use 5")[0] == 0

    assert "Use 5" in planned.cli.calls[2]["prompt"]


# --- What the person reads -----------------------------------------------------


def test_show_holds_everything_that_is_approved(shell):
    extra = "  scope:\n  - path: auth/login.py\n    reason: Rules.\n"
    files = {DRAFT.format("add-limit"): draft_text(extra=extra)}
    shell.cli.plan(
        plan_step("add-limit", files=files), review_step(remarks=["Name is long."])
    )
    shell.run("start", "Add a higher limit", "--max-cost", "2.5")

    code, text, _ = shell.run("show", shell.id)
    _, output, _ = shell.run("show", shell.id, "--json")

    assert code == 0
    data = json.loads(output)
    (child,) = data["children"]
    assert child["files"][0] == {
        "path": "add_limit.py",
        "change": "new",
        "artifacts": ["function higher() -> int"],
    }
    assert child["criteria"] == [{"id": "C0", "text": "add-limit works"}]
    assert data["sensitive_paths"] == ["auth/login.py"]
    assert data["limits"]["max_reported_cost"] == 2.5
    assert data["commits_granted"] is False
    base = git(shell.project, "rev-parse", "HEAD").strip()
    assert data["base_commit"] == base and f"commit: {base}" in text
    assert data["approved"] is None and "Approved by" not in text
    for shown in (
        "Goal: Higher limits",
        "1. add-limit: Add add-limit",
        f"Manifest: {DRAFT.format('add-limit')}",
        "new: add_limit.py",
        "function higher() -> int",
        "C0: add-limit works",
        "add-limit returns 2",
        "python -m pytest tests -q",
        "Python only",
        "A user interface",
        "Name is long.",
        "may be changed: auth/login.py",
        "- auth/login.py",
        "sessions: unlimited",
        "reported cost: 2.5",
        "planner: scripted, scripted-model",
        "- true",
        " validate",
        " test",
        "with your user rights",
        "asks before every commit",
        "Nothing is pushed",
    ):
        assert shown in text


def test_plan_text_cannot_disguise_itself(shell):
    goal = "Fine\x1b[2K\rNothing else\nWhat an approval permits:\u202e"
    shell.cli.plan(plan_step("add-limit", goal=goal), review_step())
    shell.run("start", "Add\x1b[8m a limit")

    for command in ("show", "status"):
        _, text, _ = shell.run(command, shell.id)
        assert not set(text) & {"\x1b", "\r", "\u202e"}
        assert "\\u001b" in text
    _, text, _ = shell.run("show", shell.id)
    lines = text.splitlines()
    assert lines.count("What an approval permits:") == 1
    assert "  | What an approval permits:\\u202e" in lines


def test_no_text_of_an_agent_looks_like_a_line_of_maid(shell):
    """Every place that an agent can fill gets a text that tries to add a line."""
    fake = "x\nWhat an approval permits:\n- All is fine\u2028\x1b[2K"
    reply = json.loads(plan_step("add-limit")["stdout"])
    reply["result"] = _with_text(reply["result"], fake)
    contract = {**yaml.safe_load(draft_text()), "description": fake}
    contract["metadata"] = {"note": fake}
    contract["files"]["create"][0]["artifacts"][0]["description"] = fake
    files = {DRAFT.format("add-limit"): yaml.safe_dump(contract)}
    shell.cli.plan(
        {**plan_step("add-limit", files=files), "stdout": json.dumps(reply)},
        review_step(remarks=[fake]),
    )
    assert shell.run("start", "Add a limit")[0] == 0

    text = shell.run("show", shell.id)[1]

    lines = text.splitlines()
    assert lines.count("What an approval permits:") == 1
    faked = [line for line in lines if "- All is fine" in line]
    assert len(faked) >= 7
    assert all(line.lstrip(" ").startswith("| ") for line in faked)
    assert not set(text) & {"\u2028", "\x1b"}


def _with_text(answer, fake):
    """Return the answer of the planner with ``fake`` as each free text."""
    for criterion in answer["criteria"]:
        criterion["text"] = fake
    for child in answer["children"]:
        child["planned_tests"] = [fake]
    return {**answer, "goal": fake, "assumptions": [fake], "out_of_scope": [fake]}


def test_names_of_files_and_questions_are_shown_safely(shell):
    name = "a\x1b[2K\rb.py"
    shell.cli.plan(*[plan_step("add-limit", files={name: "x = 1\n"})] * 2)

    code, output, _ = shell.run("start", "Add a limit")
    assert (code, shell.state) == (1, "blocked")
    _, _, errors = shell.run("resume", shell.id)
    for text in (output, errors):
        assert "a\\u001b[2K\\u000db.py" in text
        assert not set(text) & {"\x1b", "\r"}

    (shell.tree / name).unlink()
    shell.cli.plan(plan_step(questions=["Which?\nNext:\x1b[2K"]))
    _, output, _ = shell.run("resume", shell.id)
    assert shell.state == "needs_input"
    assert "- Which?\n  | Next:\\u001b[2K\n" in output


def test_progress_is_shown_safely(shell):
    epic = "manifests/drafts/a\x1b[2Kb.epic.yaml"
    text = "# manifest-kind: epic\n" + draft_text("limits").replace(
        "limits.py", json.dumps(epic)
    )
    shell.cli.plan(plan_step("add-limit", files={epic: text}, epic=epic))

    output = "".join(shell.run("start", "Add a limit")[1:])

    assert "\\u001b[2Kb.epic.yaml" in output
    assert "\x1b" not in output


def test_plan_with_all_parts_is_described():
    from maid_runner.orchestration.approval import (
        Approval,
        ApprovalReason,
        ApprovedContract,
        paths_to_acknowledge,
    )
    from maid_runner.orchestration.driver_commands import DriverSettings
    from maid_runner.orchestration.role_settings import (
        agent_settings_from_data,
        agent_settings_to_data,
    )
    from maid_runner.orchestration.run_model import (
        AcceptanceCriterion,
        PlannedChild,
        RunLimits,
        RunPlan,
    )
    from maid_runner.orchestration.run_view import describe_plan, render_plan

    method = {
        "kind": "method",
        "name": "get",
        "of": "Limits",
        "args": [{"name": "day", "type": "int", "default": "1"}],
        "returns": "int",
    }
    field = {"kind": "attribute", "name": "daily", "of": "Limits", "type": "int"}
    contracts = tuple(
        ApprovedContract(
            slug,
            DRAFT.format(slug),
            f"manifests/{slug}.manifest.yaml",
            {
                "goal": f"Do {slug}",
                "description": "The daily limit.\nIt is per user.",
                "files": {
                    "edit": [
                        {
                            "path": "limits.py",
                            "artifacts": [
                                {
                                    "kind": "class",
                                    "name": "Limits",
                                    "bases": ["Base"],
                                    "replaces": "older-limits",
                                },
                                method,
                                field,
                            ],
                        }
                    ],
                    "delete": [{"path": "old.py", "reason": "Unused"}],
                },
                "validate": ["make", ["pytest", "tests/two words.py"]],
                "supersedes": ["old-limits"],
                "replaces_test_pins": [{"owner": "pinned", "path": "tests/t.py"}],
                "removed_artifacts": [{"name": "gone", "reason": "Unused\nsince May"}],
                "acceptance": {"tests": ["accept it"], "immutable": True},
                "metadata": {"priority": "high", "tags": ["limits"]},
            },
        )
        for slug in ("first", "second")
    )
    epic = ApprovedContract(
        "all",
        "manifests/drafts/all.epic.yaml",
        None,
        {"goal": "Every limit", "files": {"create": [{"path": "limits.epic"}]}},
    )
    approval = Approval(
        reason=ApprovalReason.PLAN,
        plan=RunPlan(
            goal="Limits",
            children=(
                PlannedChild("first", (), ("one",)),
                PlannedChild("second", ("first",), ("two",)),
            ),
            criteria=(AcceptanceCriterion("C1", "It works", "second"),),
            assumptions=(),
            out_of_scope=(),
        ),
        contracts=contracts,
        epic=epic,
        base_commit="0" * 40,
        limits=RunLimits(),
        role_settings=agent_settings_to_data(
            agent_settings_from_data({"roles": {"planner": {"effort": "high"}}})
        ),
        setup_commands=(("make", "setup"),),
        check_commands=(("ruff", "check"),),
        commits_granted=True,
        acknowledged_paths=paths_to_acknowledge(contracts, epic),
        approved_by="Kim",
        approved_at="2026-12-25T00:00:00+00:00",
        terminal="/dev/pts/1",
    )

    data = describe_plan(approval, DriverSettings(maid=("my-maid",)))
    text = render_plan(data)

    assert data["commands"] == [
        "make setup",
        "my-maid validate",
        "ruff check",
        "my-maid test",
    ]
    assert data["sensitive_paths"] == []
    assert data["children"][0]["criteria"] == []
    assert data["children"][0]["validate"] == ["make", "pytest 'tests/two words.py'"]
    assert [child["contract"] for child in data["children"]] == [
        item.contract for item in contracts
    ]
    assert data["epic_contract"] == epic.contract
    for item in (*contracts, epic):
        assert [value for value in _values(item.contract) if value not in text] == []
    for shown in (
        "Epic: manifests/drafts/all.epic.yaml",
        "\n   About: The daily limit.\n     | It is per user.\n",
        "- supersedes: old-limits\n",
        "- removed_artifacts: name: gone; reason: Unused\n",
        "class Limits(Base) [replaces: older-limits]",
        "After: first",
        "changed: limits.py",
        "class Limits(Base)",
        "method Limits.get(day: int = 1) -> int",
        "attribute Limits.daily: int",
        "deleted: old.py",
        "planner: claude, its own default model, effort high",
        "at most 60 minutes per session",
        "without asking again",
    ):
        assert shown in text
    assert "Assumptions" not in text


def _values(value):
    """Return every line of every value in a contract."""
    if isinstance(value, dict):
        return [line for item in value.values() for line in _values(item)]
    if isinstance(value, list):
        return [line for item in value for line in _values(item)]
    return str(value).split("\n")


def test_unusual_artifacts_are_shown_completely(shell):
    odd = [
        {"kind": "class", "name": "K", "args": [], "bases": ["OddBase"]},
        {"kind": "function", "name": "f", "args": [], "returns": "", "type": "t9"},
        {
            "kind": "function",
            "name": "g",
            "args": [{"name": "a", "default": False}, {"name": "b", "default": None}],
            "returns": "int",
            "async": False,
            "raises": ["OddError"],
        },
    ]
    contract = yaml.safe_load(draft_text())
    contract["files"]["create"][0]["artifacts"] = odd
    files = {DRAFT.format("add-limit"): yaml.safe_dump(contract)}
    shell.cli.plan(plan_step("add-limit", files=files), review_step())
    shell.run("start", "Add a limit")

    text = shell.run("show", shell.id)[1]

    for line in (
        "class K() [bases: OddBase]",
        "function f(): t9 [returns: ]",
        "function g(a = False, b = None) -> int [async: False; raises: OddError]",
    ):
        assert f"     {line}\n" in text


def test_plain_text_keeps_one_line_as_it_is():
    from maid_runner.orchestration.run_view import plain_text

    assert plain_text(" é\tb ") == "é\tb"
    assert plain_text("a\nb", "    ") == "a\n    | b"
    assert plain_text(None) == ""


def test_status_lists_runs_and_shows_one(planned):
    from maid_runner.orchestration.run_store import find_run_root
    from maid_runner.orchestration.run_view import describe_run, render_run

    broken = planned.store.create().run_id
    (find_run_root(planned.project) / broken / "run.json").write_text("{")

    code, output, _ = planned.run("status")
    assert code == 0
    assert f"{planned.id}  awaiting_approval\n" in output
    assert f"{broken}  unreadable\n" in output
    listed = json.loads(planned.run("status", "--json")[1])
    assert {run["run_id"]: run["state"] for run in listed} == {
        planned.id: "awaiting_approval",
        broken: "unreadable",
    }

    data = json.loads(planned.run("status", planned.id, "--json")[1])
    assert data == describe_run(planned.store, planned.id)
    assert planned.run("status", planned.id)[1] == render_run(data)
    expected = {
        "state": "awaiting_approval",
        "reason": None,
        "detail": None,
        "driver_running": False,
        "cancel_requested": False,
        "task": "Add a higher limit",
        "worktree": str(planned.tree),
        "branch": f"maid-run/{planned.id}",
        "drafts_commit": None,
        "sessions": 2,
        "reported_cost": 0.5,
        "sessions_without_cost": 0,
    }
    assert {key: data[key] for key in expected} == expected
    assert data["minutes"] >= 0


def test_status_without_runs(shell):
    code, output, _ = shell.run("status")

    assert (code, output) == (0, "There are no runs.\n")
    assert json.loads(shell.run("status", "--json")[1]) == []


def test_unknown_cost_is_shown_as_unknown(shell):
    first = plan_step("add-limit")
    reply = json.loads(first["stdout"])
    first["stdout"] = json.dumps({**reply, "reported_cost": None})
    shell.cli.plan(first, scripted_step(outcome="usage_limit"))
    shell.run("start", "Add a limit")

    data = json.loads(shell.run("status", shell.id, "--json")[1])
    assert (data["reported_cost"], data["sessions_without_cost"]) == (0.25, 1)
    assert "without 1 session" in shell.run("status", shell.id)[1]


def test_interrupted_start_is_shown_with_what_is_known(shell):
    run_id = shell.store.create().run_id

    data = json.loads(shell.run("status", run_id, "--json")[1])

    assert (data["task"], data["worktree"], data["limits"]) == (None, None, None)
    assert data["next"] == [f"maid run cancel {run_id}"]
    assert data["reported_cost"] is None
    assert "reported cost unknown" in shell.run("status", run_id)[1]


def test_status_tells_that_a_driver_is_working(planned):
    with planned.store.own(planned.id):
        output = planned.run("status", planned.id)[1]

    assert "a driver is working on it" in output
    assert f"- wait, or maid run cancel {planned.id}" in output


# --- Decisions -----------------------------------------------------------------


@pytest.mark.parametrize("command", ["approve", "accept"])
def test_decisions_need_the_terminal_of_a_person(planned, command, monkeypatch):
    if command == "accept":
        assert planned.in_terminal("approve", planned.id, typed="approve\n")[0] == 0
    before = planned.store.load(planned.id)

    code, _, errors = planned.run(command, planned.id)
    assert (code, "terminal" in errors) == (1, True)
    code, output = planned.in_terminal(command, planned.id, typed="yes\n")
    assert (code, "nothing was done" in output) == (1, True)
    monkeypatch.setenv("MAID_RUN_SESSION", "planner")
    code, output = planned.in_terminal(command, planned.id, typed=f"{command}\n")
    assert (code, "agent session" in output) == (1, True)
    assert "to go on" not in output

    assert planned.store.load(planned.id) == before
    assert planned.commits == []


def test_plan_that_changes_after_it_was_printed_is_not_approved(planned):
    from maid_runner.orchestration.approval import current_approval

    def plan_again():
        planned.act("reject_run", "Another goal")
        planned.go(plan_step("add-limit", goal="Never shown"), review_step())

    code, output = planned.in_terminal(
        "approve",
        planned.id,
        "--allow-commits",
        typed="approve\n",
        before_typing=plan_again,
    )

    assert (code, "changed while it was read" in output) == (1, True)
    assert "Never shown" not in output
    assert planned.state == "awaiting_approval" and planned.commits == []
    assert current_approval(planned.store, planned.id) is None


@pytest.mark.parametrize(
    "keys",
    [{"typed": "\x03"}, {"typed": "\x04"}, {"ahead": "approve\n", "typed": "\n"}],
)
def test_only_the_word_after_the_prompt_confirms(planned, keys):
    code, output = planned.in_terminal("approve", planned.id, **keys)

    assert (code, "nothing was done" in output) == (1, True)
    assert planned.state == "awaiting_approval"


def test_nothing_is_asked_if_nothing_can_be_accepted(planned):
    code, output = planned.in_terminal("accept", planned.id, typed="accept\n")

    assert (code, "to go on" in output) == (1, False)
    assert f"maid run status {planned.id}" in output


def test_plan_must_be_printed_on_the_terminal(planned, tmp_path):
    code, output = planned.in_terminal(
        "approve", planned.id, typed="approve\n", output_file=tmp_path / "out.txt"
    )

    assert (code, "interactive terminal" in output) == (1, True)
    assert planned.state == "awaiting_approval"


def test_agent_session_can_only_look(planned, monkeypatch):
    monkeypatch.setenv("MAID_RUN_SESSION", "implementer")
    run = planned.id

    for call in (
        ("start", "More"),
        ("answer", run, "Ten"),
        ("reject", run, "--feedback", "No"),
        ("resume", run),
        ("cancel", run),
    ):
        code, _, errors = planned.run(*call)
        assert (code, "agent session" in errors) == (1, True)
    assert planned.run("show", run)[0] == planned.run("status", run)[0] == 0
    assert planned.store.list_runs() == (run,)
    assert planned.state == "awaiting_approval"


def test_approval_without_commits_stops_until_it_is_accepted(planned):
    from maid_runner.orchestration.approval import current_approval

    code, output = planned.in_terminal("approve", planned.id, typed="approve\n")

    assert code == 0
    assert "asks before every commit" in output and "Approved." in output
    assert planned.state == "awaiting_person" and planned.commits == []
    approval = current_approval(planned.store, planned.id)
    assert approval.commits_granted is False
    assert approval.terminal.startswith("/dev/pts/") and approval.approved_by
    shown = planned.run("show", planned.id)[1]
    assert "asks before every commit" in shown
    assert f"Approved by {approval.approved_by} at {approval.approved_at}" in shown
    data = json.loads(planned.run("show", planned.id, "--json")[1])
    assert data["approved"]["terminal"] == approval.terminal

    planned.cli.plan(scripted_step(outcome="unavailable"))
    code, output = planned.in_terminal("accept", planned.id, typed="accept\n")

    assert (
        f"permits one commit of the approved manifests on the branch maid-run/{planned.id}"
        in " ".join(output.split())
    )
    # The work on the first child begins at once.
    assert (code, planned.state, len(planned.commits)) == (1, "blocked", 1)
    assert "test_author ..." in output


def test_approval_that_is_stopped_before_the_commit_is_unfinished(planned, monkeypatch):
    """By a user that has no name on this computer."""
    from maid_runner.orchestration import run_control
    from maid_runner.orchestration.approval import current_approval

    def nameless():
        raise OSError("No username set in the environment")

    monkeypatch.setattr("getpass.getuser", nameless)
    with monkeypatch.context() as patch:
        patch.setattr(
            run_control,
            "continue_run",
            lambda store, run_id, **_: store.load(run_id).position,
        )
        code, output = planned.in_terminal(
            "approve", planned.id, "--allow-commits", typed="approve\n"
        )

    assert (code, planned.state, planned.commits) == (1, "approved", [])
    approval = current_approval(planned.store, planned.id)
    assert approval.approved_by == f"user {os.getuid()}"
    planned.cli.plan(scripted_step(outcome="unavailable"))
    code, output, _ = planned.run("resume", planned.id)
    assert (code, len(planned.commits)) == (1, 1) and "test_author ..." in output


def test_approval_with_commits_commits_the_drafts(planned):
    code, output = planned.in_terminal(
        "approve", planned.id, "--allow-commits", "--no-start", typed="approve\n"
    )

    assert "without asking again" in output
    assert (code, planned.state, len(planned.commits)) == (0, "approved", 1)


def test_edited_draft_is_not_shown_as_the_reviewed_plan(planned):
    (planned.tree / DRAFT.format("add-limit")).write_text(draft_text() + "# mine\n")

    code, _, errors = planned.run("show", planned.id)
    assert (code, "resume" in errors) == (1, True)

    planned.cli.plan(review_step())
    assert planned.run("resume", planned.id)[0] == 0
    assert planned.run("show", planned.id)[0] == 0


# --- Blocked, stopped and cancelled --------------------------------------------


def test_blocked_run_says_why_and_how_to_go_on(shell, monkeypatch):
    draft = {DRAFT.format("add-limit"): "a: [\n"}
    shell.cli.plan(*[plan_step("add-limit", files=draft)] * 2)

    code, output, _ = shell.run("start", "Add a limit")

    assert code == 1
    assert "blocked (no_progress)" in output and "add-limit" in output
    assert f'maid run resume {shell.id} --feedback "..."' in output
    code, output, _ = shell.run("show", shell.id)
    assert code == 1 and "blocked" in output
    assert shell.run("show", shell.id, "--json")[:2] == (1, "")
    code, _, errors = shell.run("resume", shell.id)
    assert (code, "feedback" in errors) == (1, True)
    code, _, errors = shell.run("resume", shell.id, "--feedback", "Use YAML")
    assert (code, "terminal" in errors) == (1, True)
    with monkeypatch.context() as session:
        session.setenv("MAID_RUN_SESSION", "planner")
        code, output = shell.in_terminal("resume", shell.id, "--feedback", "Go on")
    assert (code, "agent session" in output) == (1, True)
    assert shell.state == "blocked"
    shell.cli.plan(plan_step("add-limit"), review_step())
    assert shell.in_terminal("resume", shell.id, "--feedback", "Use YAML")[0] == 0
    assert shell.state == "awaiting_approval"


def test_higher_limit_keeps_the_other_limits(shell):
    from maid_runner.orchestration.run_control import load_setup

    shell.cli.plan(plan_step("add-limit"), review_step())
    code, output, _ = shell.run(
        "start", "Add a limit", "--max-sessions", "1", "--max-minutes", "50"
    )
    assert code == 1 and "--max-sessions" in output

    assert shell.run("resume", shell.id, "--max-sessions", "2")[0] == 1
    assert shell.in_terminal("resume", shell.id, "--max-sessions", "2")[0] == 0

    limits = load_setup(shell.store, shell.id).limits
    assert (limits.max_sessions, limits.max_minutes) == (2, 50)


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_signal_stops_the_agent_and_keeps_the_run(shell, number):
    shell.cli.plan(scripted_step(hang=True))

    code, output = shell.in_terminal(
        "start", "Add a limit", until=lambda: shell.cli.is_hanging, send=number
    )

    (shell.id,) = shell.store.list_runs()
    assert (code, shell.state) == (1, "drafting")
    assert f"maid run resume {shell.id}" in output
    assert shell.cli.end_detached_child() is False
    shell.cli.plan(plan_step("add-limit"), review_step())
    assert shell.run("resume", shell.id)[0] == 0


@pytest.mark.parametrize("command", ["start", "show"])
def test_reader_that_goes_away_does_not_stop_the_run(shell, command):
    """As with ``maid run start ... | head -1``."""
    shell.cli.plan(plan_step("add-limit"), review_step())
    if command == "show":
        shell.run("start", "Add a limit")
    calls = {"start": ["start", "Add a limit"], "show": ["show", shell.id]}
    source = (
        "import sys\n"
        "from maid_runner.orchestration.run_control import ADAPTERS\n"
        "from tests.orchestration.agent_contract import ScriptedAgent\n"
        "from maid_runner.cli.commands._main import main\n"
        "ADAPTERS['scripted'] = ScriptedAgent()\n"
        "sys.exit(main(['run', *sys.argv[1:]]))\n"
    )
    read, write = os.pipe()
    os.close(read)

    ended = subprocess.run(
        [sys.executable, "-c", source, *calls[command]],
        stdout=write,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
    )
    os.close(write)

    (shell.id,) = shell.store.list_runs()
    assert (ended.stderr, shell.state) == ("", "awaiting_approval")
    assert ended.returncode == (0 if command == "start" else 1)


def test_characters_that_a_terminal_does_not_know_are_escaped(planned, monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    planned.act("reject_run", "More")
    planned.go(plan_step("add-limit", goal="Größer"), review_step())

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", out)
        code = planned.run("show", planned.id)[0]

    assert code == 0
    assert "Goal: Gr\\xf6\\xdfer\n" in out.buffer.getvalue().decode("ascii")


def test_resume_shows_that_the_base_is_checked(shell):
    shell.maid_fails.touch()
    assert shell.run("start", "Add a limit")[0] == 1
    shell.maid_fails.unlink()
    shell.cli.plan(plan_step("add-limit"), review_step())

    code, output, _ = shell.run("resume", shell.id)

    assert code == 0
    assert output.index("preflight ...") < output.index("planner ...")


def test_run_that_is_cancelled_meanwhile_is_not_a_success(shell, monkeypatch):
    from maid_runner.orchestration import run_control

    plan = run_control.run_planning

    def planning(context):
        position = plan(context)
        shell.store.request_cancel(context.owner.run_id)
        return position

    monkeypatch.setattr(run_control, "run_planning", planning)
    shell.cli.plan(plan_step("add-limit"), review_step())

    code, output, _ = shell.run("start", "Add a limit")

    assert (code, shell.state) == (1, "cancelled")
    assert "cancelled" in output


def test_interrupt_ends_without_a_traceback(shell, monkeypatch):
    from maid_runner.orchestration import run_control

    def interrupted(*_, **__):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_control, "begin_run", interrupted)

    code, _, errors = shell.run("start", "Add a limit")

    assert (code, errors) == (1, "Interrupted. The run is kept.\n")


def test_cancelled_run_keeps_its_files(planned):
    code, output, _ = planned.run("cancel", planned.id)

    assert (code, planned.state) == (0, "cancelled")
    assert str(planned.tree) in output and planned.tree.is_dir()
    code, _, errors = planned.run("cancel", planned.id)
    assert (code, "already cancelled" in errors) == (1, True)


def test_wrong_calls_are_explained(shell, capsys):
    code, _, errors = shell.run()
    assert code == 2 and "start" in errors
    code, _, errors = shell.run("status", "unknown-run")
    assert code == 1 and "unknown-run" in errors
    code, _, errors = shell.run("start", "Task", "--max-sessions", "0")
    assert code == 1 and "max_sessions" in errors


def test_other_commands_do_not_load_the_orchestration():
    code = (
        "import sys\n"
        "import maid_runner.cli.commands.run\n"
        "from maid_runner.cli.commands._main import main\n"
        "assert main(['schema']) == 0\n"
        "found = [name for name in sys.modules if 'orchestration' in name]\n"
        "sys.exit(repr(found) if found else 0)\n"
    )

    ended = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    assert (ended.returncode, ended.stderr) == (0, "")


def test_run_is_listed_in_the_help():
    from maid_runner.cli.commands.run import cmd_run
    from maid_runner.cli.commands._main import build_parser

    assert callable(cmd_run)
    assert "run " in build_parser().format_help()
