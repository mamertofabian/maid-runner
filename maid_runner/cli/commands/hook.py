"""CLI handler for `maid hook` subcommands."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import sys

from maid_runner.core.active_task import resolve_active_manifest
from maid_runner.core.scope_check import ScopeCheckDecision, scope_check_path


_VALID_HOOK_FORMATS = frozenset({"default", "antigravity", "claude"})
_ANTIGRAVITY_ARG_PATH_KEYS = ("Path", "TargetFile", "path", "file_path")


def cmd_hook(args: argparse.Namespace) -> int:
    subcommand = getattr(args, "hook_command", None)
    if subcommand != "scope-check":
        decision = ScopeCheckDecision(
            decision="allow",
            reason="internal-error: unknown-hook-subcommand",
            active_manifest=None,
        )
        print(json.dumps(asdict(decision)))
        return 1

    strict = bool(getattr(args, "strict", False))
    raw_format = getattr(args, "format", "default")
    output_format = "default" if raw_format is None else raw_format
    if not isinstance(output_format, str) or output_format not in _VALID_HOOK_FORMATS:
        decision = ScopeCheckDecision(
            decision="deny" if strict else "allow",
            reason=f"internal-error: ValueError: unsupported hook format: {output_format!r}",
            active_manifest=None,
        )
        print(json.dumps(asdict(decision)))
        return 1

    active_manifest = None
    try:
        candidate_path, project_root = _resolve_hook_inputs(args)
        active_manifest = resolve_active_manifest(project_root)
        decision = scope_check_path(
            candidate_path,
            active_manifest,
            project_root=project_root,
            strict=strict,
        )
    except Exception as exc:
        decision = ScopeCheckDecision(
            decision="deny" if strict else "allow",
            reason=f"internal-error: {type(exc).__name__}: {exc}",
            active_manifest=active_manifest,
        )
        return _emit_decision(decision, output_format, internal_error=True)

    return _emit_decision(
        decision,
        output_format,
        internal_error=decision.reason.startswith("internal-error:"),
    )


def _emit_decision(
    decision: ScopeCheckDecision, output_format: str, *, internal_error: bool
) -> int:
    if output_format == "antigravity":
        print(json.dumps(_antigravity_payload(decision, internal_error)))
        return 0
    if output_format == "claude":
        return _emit_claude_decision(decision, internal_error)
    print(json.dumps(asdict(decision)))
    if internal_error:
        return 1
    return 0 if decision.decision == "allow" else 2


def _antigravity_payload(
    decision: ScopeCheckDecision, internal_error: bool
) -> dict[str, str]:
    """Build an Antigravity PreToolUse result that never auto-approves.

    Antigravity treats ``"decision": "allow"`` as an automatic approval that
    skips its own write review, so non-deny outcomes omit ``decision`` and
    leave Antigravity's normal permission flow in place.
    """
    if decision.decision == "deny":
        return {"decision": "deny", "reason": decision.reason}
    if internal_error:
        return {"reason": decision.reason}
    return {}


def _emit_claude_decision(decision: ScopeCheckDecision, internal_error: bool) -> int:
    """Follow Claude Code's command-hook exit-code protocol.

    Exit 0 with no output keeps Claude's normal permission flow, exit 2 blocks
    the tool call and feeds stderr back, and exit 1 is a visible non-blocking
    error.
    """
    if decision.decision == "deny":
        print(f"maid scope-check: {decision.reason}", file=sys.stderr)
        return 2
    if internal_error:
        print(f"maid scope-check: {decision.reason}", file=sys.stderr)
        return 1
    return 0


def _resolve_hook_inputs(args: argparse.Namespace) -> tuple[str, str]:
    if getattr(args, "stdin", False):
        payload = json.loads(sys.stdin.read())
        path = _stdin_payload_path(payload)
        if not isinstance(path, str) or not path:
            raise ValueError("stdin JSON object must contain a non-empty path field")
        project_root = _stdin_project_root(payload)
        return path, project_root

    path = getattr(args, "path", None)
    if not isinstance(path, str) or not path:
        raise ValueError("--path is required unless --stdin is used")
    return path, "."


def _stdin_project_root(payload: object) -> str:
    if not isinstance(payload, dict):
        return "."
    if payload.get("cwd") is None:
        return _workspace_paths_root(payload.get("workspacePaths"))
    cwd = payload["cwd"]
    if not isinstance(cwd, str) or not cwd.strip():
        raise ValueError("stdin JSON object cwd field must be a non-empty string")
    return cwd


def _workspace_paths_root(workspace_paths: object) -> str:
    """Use Antigravity's explicit workspace root when stdin carries no cwd."""
    if workspace_paths is None or workspace_paths == []:
        return "."
    if not isinstance(workspace_paths, list):
        raise ValueError("stdin JSON object workspacePaths field must be a list")
    first = workspace_paths[0]
    if not isinstance(first, str) or not first.strip():
        raise ValueError(
            "stdin JSON object workspacePaths[0] must be a non-empty string"
        )
    return first


def _stdin_payload_path(payload: object) -> object:
    if not isinstance(payload, dict):
        return None
    if "path" in payload and payload["path"] is not None:
        return payload["path"]
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict) and "file_path" in tool_input:
        if tool_input["file_path"] is not None:
            return tool_input["file_path"]
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        tool_args = tool_call.get("args")
        if isinstance(tool_args, dict):
            for key in _ANTIGRAVITY_ARG_PATH_KEYS:
                if key in tool_args and tool_args[key] is not None:
                    return tool_args[key]
    return None
