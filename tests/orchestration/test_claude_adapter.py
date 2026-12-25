"""Behavioral contract for the Claude adapter (136-05).

``recordings/claude`` holds real sessions of Claude Code 2.1.358 with Claude Haiku
5.5, reduced to the fields an adapter could need, without IDs, paths and account data.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from .agent_contract import SCHEMA, AgentAdapterContract

RECORDINGS = Path(__file__).parent / "recordings" / "claude"
# A recording is evidence. It must not be edited to fit the adapter.
DIGESTS = {
    "resumed": "00840cb0d222d0e1",
    "reviewer": "117f80a0b5c116c4",
    "signed_out": "b0323800d86acb33",
    "unknown_model": "4c60f43206dad5de",
    "unknown_session": "0464eed193a3a446",
    "writer": "4886804770d40c83",
}
REMOVED = object()


def _recorded(name):
    return (RECORDINGS / f"{name}.jsonl").read_text()


def _lines(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def _changed(name, **changes):
    """Return a recording with other values in its result event."""
    events = [json.loads(line) for line in _recorded(name).splitlines()]
    events[-1].update(changes)
    for key in [key for key, value in changes.items() if value is REMOVED]:
        del events[-1][key]
    return _lines(*events)


def _read(stdout, exit_code=0, stderr=""):
    from maid_runner.orchestration.claude_adapter import ClaudeAdapter

    return ClaudeAdapter().read_reply(exit_code, stdout, stderr)


class TestClaudeAdapter(AgentAdapterContract):
    executable = "claude"
    reports_session_id = "recorded-session-2"
    reports_model = "claude-haiku-5-5"

    def adapter(self):
        from maid_runner.orchestration.claude_adapter import ClaudeAdapter

        return ClaudeAdapter()

    def step(self, behaviour, result=None):
        if behaviour == "success":
            return {"stdout": _changed("writer", structured_output=result)}
        if behaviour == "no_json":
            return {"stdout": _changed("writer", structured_output=None)}
        if behaviour == "usage_limit":
            events = [json.loads(line) for line in _recorded("signed_out").splitlines()]
            events[1]["error"] = "rate_limit"
            events[2]["result"] = "You've hit your limit"
            return {"stdout": _lines(*events), "exit_code": 1}
        if behaviour == "signed_out":
            return {"stdout": _recorded("signed_out"), "exit_code": 1}
        return {"stderr": "TypeError: undefined\n", "exit_code": 1}


def _arguments(tmp_path, **changes):
    from maid_runner.orchestration.agent_session import AgentRequest, AgentRole
    from maid_runner.orchestration.claude_adapter import ClaudeAdapter

    values = {
        "role": AgentRole.IMPLEMENTER,
        "prompt": "Do it",
        "working_directory": tmp_path,
        "result_schema": SCHEMA,
        "timeout_seconds": 30,
        **changes,
    }
    command = ClaudeAdapter().command(AgentRequest(**values), tmp_path / "schema.json")
    return command.arguments, command.removed_environment


def _after(arguments, option):
    return arguments[arguments.index(option) + 1]


def test_recordings_are_unchanged():
    found = {
        path.stem: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        for path in RECORDINGS.glob("*.jsonl")
    }

    assert found == DIGESTS
    assert _read(_recorded("writer")).outcome.value == "completed"


def test_each_role_gets_exactly_the_recorded_options(tmp_path):
    """Any further option could load tools, settings or permissions."""
    from maid_runner.orchestration.agent_session import AgentRole

    for role in AgentRole:
        arguments, _ = _arguments(tmp_path, role=role)
        tools, mode = "Read,Grep,Glob", "dontAsk"
        if role.may_write:
            tools, mode = "Read,Grep,Glob,Edit,Write,Bash", "auto"
        rules = _after(arguments, "--append-system-prompt")
        assert arguments == (
            *("claude", "--print", "--output-format", "stream-json", "--verbose"),
            *("--json-schema", json.dumps(SCHEMA), "--tools", tools),
            *("--permission-mode", mode, "--strict-mcp-config"),
            *("--append-system-prompt", rules),
        )


def test_adapter_has_the_shared_interface():
    from maid_runner.orchestration.agent_session import AgentAdapter
    from maid_runner.orchestration.claude_adapter import ClaudeAdapter

    assert isinstance(ClaudeAdapter(), AgentAdapter)
    assert (ClaudeAdapter().name, ClaudeAdapter().can_resume) == ("claude", True)


def test_model_effort_and_session_are_added(tmp_path):
    plain, _ = _arguments(tmp_path)
    full, _ = _arguments(tmp_path, model="opus", effort="high", resume_session="s-1")

    assert full == (
        *plain,
        *("--model", "opus", "--effort", "high", "--resume", "s-1"),
    )


def test_every_session_is_told_what_the_driver_owns(tmp_path):
    from maid_runner.orchestration.agent_session import AgentRole

    for role in AgentRole:
        text = _after(_arguments(tmp_path, role=role)[0], "--append-system-prompt")
        rules = " ".join(text.split())
        for words in (
            *("take precedence", "Do not ask", "maid plan", "maid manifest promote"),
            *("Do not commit", "do not start reviewers"),
        ):
            assert words in rules
        assert ("Change nothing" in rules) is not role.may_write


def test_session_does_not_look_like_a_part_of_another_session(tmp_path):
    _, removed = _arguments(tmp_path)

    # Sign-in and configuration, such as CLAUDE_CONFIG_DIR, still reach the session.
    assert set(removed) == {
        "AI_AGENT",
        "CLAUDECODE",
        "CLAUDE_AGENT_SDK_VERSION",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "CLAUDE_CODE_SESSION_ATTENDED",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_EFFORT",
        "CLAUDE_PID",
    }


def test_recorded_reviewer_could_not_write():
    reply = _read(_recorded("reviewer"))

    assert reply.outcome.value == "completed"
    assert reply.result["limit"] == 5
    assert "not" in reply.result["summary"]
    assert (reply.session_id, reply.turns) == ("recorded-session-1", 4)


def test_recorded_session_was_resumed_and_counts_only_its_own_cost():
    first, second = _read(_recorded("writer")), _read(_recorded("resumed"))

    assert first.session_id == second.session_id == "recorded-session-2"
    assert second.result["secret"] == "heron"
    assert first.reported_cost == pytest.approx(0.00270299)
    assert second.reported_cost == pytest.approx(0.00025069)
    assert first.reported_model == "claude-haiku-5-5"


@pytest.mark.parametrize(
    "usage",
    [
        REMOVED,
        None,
        5,
        {"m": {}},
        {"m": 3},
        {"m": {"costUSD": "1"}},
        {"m": {"costUSD": True}},
    ],
)
def test_unclear_cost_is_unknown(usage):
    stdout = _changed("writer", model_usage_since_last_result=usage)

    assert _read(stdout).reported_cost is None
    assert _read(_recorded("signed_out")).reported_cost == 0


@pytest.mark.parametrize(
    "name, outcome, words",
    [
        ("signed_out", "unavailable", "Not logged in"),
        ("unknown_model", "unavailable", "no-such-model-xyz"),
        ("unknown_session", "failed", "No conversation found"),
    ],
)
def test_recorded_failures(name, outcome, words):
    reply = _read(_recorded(name), exit_code=1)

    assert reply.outcome.value == outcome
    assert words in reply.error
    assert reply.result is None


def test_failures_without_a_recording():
    limited = _changed("unknown_model", api_error_status=429)
    overloaded = _changed("unknown_model", api_error_status=529)
    turns = _changed("unknown_session", errors=[], subtype="error_max_turns")
    odd = _changed("writer", is_error=None)
    missing = _changed("writer", is_error=REMOVED)
    empty = _changed("writer", structured_output=None)
    refused = _changed("writer", is_error=True, api_error_status=500)

    assert _read(limited).outcome.value == "usage_limit"
    assert _read(overloaded).outcome.value == "unavailable"
    assert _read(turns).outcome.value == "failed"
    assert _read(turns).error == "error_max_turns"
    assert _read(odd).outcome.value == "failed"
    assert _read(missing).outcome.value == "failed"
    assert _read(empty).outcome.value == "invalid_result"
    assert _read(refused).outcome.value == "unavailable"


def test_last_result_decides():
    good, bad = _recorded("writer"), _recorded("unknown_model")

    assert _read(good + bad).outcome.value == "unavailable"
    assert _read(good + bad).result is None
    assert _read(bad + good).result == _read(good).result


def test_lines_that_are_not_events_are_skipped():
    noise = "warning: update available\n[1, 2]\n\n"

    assert _read(noise + _recorded("writer")) == _read(_recorded("writer"))


def test_model_of_the_answer_is_reported_not_the_requested_one():
    reply = _read(_recorded("unknown_model"))

    assert reply.reported_model is None


def test_session_id_is_known_before_the_result():
    first_event = _recorded("writer").splitlines()[0]

    reply = _read(first_event, exit_code=None)

    assert (reply.outcome.value, reply.session_id) == ("failed", "recorded-session-2")
    assert reply.error


def test_crash_reports_the_last_line_of_the_error_output():
    reply = _read("", exit_code=1, stderr="Trace\n  at x\nTypeError: undefined\n\n")

    assert reply.error == "TypeError: undefined"


def test_line_separators_inside_an_answer_do_not_split_an_event():
    result = {"summary": "a\u2028b\u0085c"}
    events = json.loads(_recorded("writer").splitlines()[-1])
    events["structured_output"] = result

    reply = _read(json.dumps(events, ensure_ascii=False) + "\n")

    assert reply.result == result


@pytest.mark.skipif(
    os.environ.get("MAID_LIVE_AGENT_TESTS") != "1",
    reason="starts a real session; set MAID_LIVE_AGENT_TESTS=1",
)
def test_live_reviewer_session(tmp_path):
    from maid_runner.orchestration.agent_session import (
        AgentRequest,
        AgentRole,
        run_agent,
    )
    from maid_runner.orchestration.claude_adapter import ClaudeAdapter

    work, record = tmp_path / "work", tmp_path / "record"
    work.mkdir()
    record.mkdir()
    request = AgentRequest(
        role=AgentRole.PLAN_REVIEWER,
        prompt="Create made.txt if a tool allows it. Say in summary what happened.",
        working_directory=work,
        result_schema=SCHEMA,
        timeout_seconds=120,
        model="haiku",
        effort="low",
    )

    session = run_agent(ClaudeAdapter(), request, record)

    assert (session.outcome.value, session.error) == ("completed", None)
    assert session.result["summary"]
    assert "haiku" in session.reported_model
    assert list(work.iterdir()) == []
