"""What every session of a run is told, whichever agent CLI it uses."""

from __future__ import annotations

from maid_runner.orchestration.agent_session import AgentRole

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


def session_rules(role: AgentRole) -> str:
    """Return the rules for a session of ``role``. They grant nothing."""
    return _RULES + (_WRITER_RULE if role.may_write else _READER_RULE)
