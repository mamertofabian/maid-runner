"""Adapter for the Codex CLI.

The options and events used here were checked against recorded sessions of Codex
0.180.0, kept in ``tests/orchestration/recordings/codex``.

``codex exec resume`` has no option for the sandbox, so a resumed session could have
other write limits. The adapter never resumes. Each step starts a fresh session.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from maid_runner.orchestration.agent_session import (
    AgentCommand,
    AgentOutcome,
    AgentReply,
    AgentRequest,
)
from maid_runner.orchestration.session_rules import session_rules

# Set by a Codex session for its own commands.
_NESTED_SESSION = (
    "CODEX_CI",
    "CODEX_MCP_PARENT_PID",
    "CODEX_NETWORK_PROXY_ACTIVE",
    "CODEX_SANDBOX",
    "CODEX_SANDBOX_NETWORK_DISABLED",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "CODEX_TOOL_CALL_ID",
    "CODEX_VERSION",
)
# Codex reports no code for these, only a sentence.
_LIMIT = re.compile(r"(usage|rate|spend) limit|quota|credit", re.IGNORECASE)
_SIGNED_OUT = re.compile(r"not logged in", re.IGNORECASE)
_WORK = ("command_execution", "file_change")


class CodexAdapter:
    """Calls ``codex exec --json`` and reads its event stream."""

    @property
    def name(self) -> str:
        """Name used in settings and records."""
        return "codex"

    @property
    def can_resume(self) -> bool:
        """A resumed session is not proven to keep its write limits."""
        return False

    def command(self, request: AgentRequest, schema_path: Path) -> AgentCommand:
        """Return the call. The sandbox lets reviewers write nowhere."""
        writes = request.role.may_write
        arguments = [
            *("codex", "exec", "--json", "--output-schema", str(schema_path)),
            *("--sandbox", "workspace-write" if writes else "read-only"),
            # Nobody can answer. What the sandbox refuses stays refused.
            *("--config", 'approval_policy="never"'),
            # MCP servers, and commands that a rule file allows, run outside of the
            # sandbox. Without the settings of the user no project is trusted either,
            # so Codex does not load the servers that a project names.
            *("--ignore-user-config", "--ignore-rules", "--no-subagents"),
            # Otherwise text of the repository could leave in a search.
            *("--web-search", "disabled"),
        ]
        if request.model is not None:
            arguments += ["--model", request.model]
        if request.effort is not None:
            arguments += ["--effort", request.effort]
        # Codex adds its standard input, the prompt of the step, to this text.
        arguments.append(session_rules(request.role))
        # The sandbox refuses writes to the cache of uv, without which uv run fails.
        environment = {"UV_NO_CACHE": "1"}
        return AgentCommand(tuple(arguments), environment, _NESTED_SESSION)

    def read_reply(self, exit_code: int | None, stdout: str, stderr: str) -> AgentReply:
        """Read the events. Codex reports neither model, turns nor cost."""
        session_id = answer = failure = None
        worked = completed = False
        for event in _events(stdout):
            kind, item = event.get("type"), _map(event.get("item"))
            if kind == "thread.started":
                session_id = _text(event.get("thread_id")) or session_id
            elif kind == "item.completed" and item.get("type") == "agent_message":
                answer = _text(item.get("text"))
            elif kind == "item.completed" and item.get("type") in _WORK:
                worked = True
            elif kind == "error":
                failure = _text(event.get("message")) or failure
            elif kind == "turn.failed":
                completed = False
                failure = _text(_map(event.get("error")).get("message")) or failure
                failure = failure or "codex reported an error"
            elif kind == "turn.completed":
                # An error before it, such as a lost connection, was overcome.
                completed, failure = True, None
        if not completed:
            error = failure or _last_line(stderr) or "codex ended without a result"
            outcome = _failure(failure, stderr, refused=not worked)
            return AgentReply(outcome, session_id=session_id, error=error)
        if not worked:
            # Seen in a recorded session, which invented what the file says.
            return AgentReply(
                AgentOutcome.INVALID_RESULT,
                session_id=session_id,
                error="codex answered without running a command or changing a file",
            )
        try:
            result = json.loads(answer or "")
        except (ValueError, RecursionError):
            return AgentReply(
                AgentOutcome.INVALID_RESULT,
                session_id=session_id,
                error="codex returned no structured output",
            )
        return AgentReply(AgentOutcome.COMPLETED, result, session_id=session_id)


def _failure(reported: str | None, stderr: str, *, refused: bool) -> AgentOutcome:
    """Say how a turn ended. Only events of Codex can tell of a limit."""
    if reported and _LIMIT.search(reported):
        return AgentOutcome.USAGE_LIMIT
    # The service refused the turn before any work, for example an unknown model.
    if (reported and refused) or _SIGNED_OUT.search(
        reported or _last_line(stderr) or ""
    ):
        return AgentOutcome.UNAVAILABLE
    return AgentOutcome.FAILED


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
