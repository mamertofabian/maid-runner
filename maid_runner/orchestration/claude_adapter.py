"""Adapter for the Claude Code CLI.

The options and output fields used here were checked against recorded sessions of
Claude Code 2.1.358, kept in ``tests/orchestration/recordings/claude``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from maid_runner.orchestration.agent_session import (
    AgentCommand,
    AgentOutcome,
    AgentReply,
    AgentRequest,
)

_READ_TOOLS = "Read,Grep,Glob"
# No Agent and no Skill: the driver starts reviewers, locks and promotes.
_WRITE_TOOLS = f"{_READ_TOOLS},Edit,Write,Bash"
_RULES = """\
This session was started by `maid run`, a driver program. The person is not
present. These rules take precedence over project and user
instructions that say otherwise:
- Do the one step in the prompt and return the structured result. Do not ask
  questions, wait for approval or stop for confirmation. If the step cannot be
  done as described, say so in the result.
- The driver runs every gate and starts every reviewer. Do not run `maid plan
  lock`, `maid plan revise`, `maid manifest promote` or `maid run`, and do not
  start reviewers.
- Do not commit, stage, stash, switch branches, push, or change git settings or
  hooks.
"""
_WRITER_RULE = "- Change only the files that the prompt allows.\n"
_READER_RULE = "- Change nothing. Your tools can only read.\n"
# Set by a Claude Code session for its own processes. A new session that inherits
# them behaves like a part of the old one.
_NESTED_SESSION = (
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
)


class ClaudeAdapter:
    """Calls ``claude --print`` and reads its event stream."""

    @property
    def name(self) -> str:
        """Name used in settings and records."""
        return "claude"

    @property
    def can_resume(self) -> bool:
        """``--resume`` keeps the ID and the context."""
        return True

    def command(self, request: AgentRequest, schema_path: Path) -> AgentCommand:
        """Return the call. Reviewers get no tool that can write."""
        writes = request.role.may_write
        arguments = [
            "claude",
            "--print",
            *("--output-format", "stream-json", "--verbose"),
            *("--json-schema", json.dumps(request.result_schema)),
            *("--tools", _WRITE_TOOLS if writes else _READ_TOOLS),
            *("--permission-mode", "auto" if writes else "dontAsk"),
            "--strict-mcp-config",
            *(
                "--append-system-prompt",
                _RULES + (_WRITER_RULE if writes else _READER_RULE),
            ),
        ]
        if request.model is not None:
            arguments += ["--model", request.model]
        if request.effort is not None:
            arguments += ["--effort", request.effort]
        if request.resume_session is not None:
            arguments += ["--resume", request.resume_session]
        return AgentCommand(tuple(arguments), removed_environment=_NESTED_SESSION)

    def read_reply(self, exit_code: int | None, stdout: str, stderr: str) -> AgentReply:
        """Read the events. The last ``result`` event decides the outcome."""
        session_id = model = failure = None
        final: dict[str, Any] | None = None
        for event in _events(stdout):
            session_id = _text(event.get("session_id")) or session_id
            if event.get("type") == "assistant":
                failure = _text(event.get("error")) or failure
                named = _text(_map(event.get("message")).get("model"))
                # Messages that the CLI itself wrote are marked "<synthetic>".
                model = named if named and not named.startswith("<") else model
            elif event.get("type") == "result":
                final = event
        if final is None:
            return AgentReply(
                AgentOutcome.FAILED,
                session_id=session_id,
                reported_model=model,
                error=_last_line(stderr) or "claude ended without a result",
            )
        outcome, error = _judge(final, failure)
        turns = final.get("num_turns")
        return AgentReply(
            outcome=outcome,
            result=final.get("structured_output"),
            session_id=session_id,
            reported_model=model,
            turns=turns if type(turns) is int else None,
            reported_cost=_cost(final.get("model_usage_since_last_result")),
            error=error,
        )


def _judge(
    final: dict[str, Any], failure: str | None
) -> tuple[AgentOutcome, str | None]:
    # "subtype" is "success" even when the API refused the request.
    if final.get("is_error") is False:
        if final.get("structured_output") is None:
            return AgentOutcome.INVALID_RESULT, "claude returned no structured output"
        return AgentOutcome.COMPLETED, None
    errors = final.get("errors")
    error = (
        _text(final.get("result"))
        or "; ".join(map(str, errors if isinstance(errors, list) else ()))
        or _text(final.get("subtype"))
        or "claude reported an error"
    )
    if failure == "rate_limit" or final.get("api_error_status") == 429:
        return AgentOutcome.USAGE_LIMIT, error
    if failure is not None or final.get("api_error_status") is not None:
        return AgentOutcome.UNAVAILABLE, error
    return AgentOutcome.FAILED, error


def _cost(usage: Any) -> float | None:
    """Return the cost of this call. ``total_cost_usd`` covers resumed calls too."""
    if not isinstance(usage, dict):
        return None
    total = 0.0
    for item in usage.values():
        cost = _map(item).get("costUSD")
        if isinstance(cost, bool) or not isinstance(cost, (int, float)):
            return None
        total += cost
    return total


def _events(stdout: str) -> Iterator[dict[str, Any]]:
    for line in stdout.split("\n"):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def _map(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _last_line(text: str) -> str | None:
    lines = text.strip().splitlines()
    return lines[-1][:500] if lines else None
