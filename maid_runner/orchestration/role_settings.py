"""Which agent CLI, model and effort each role uses, from ``.maidrc.yaml``.

    orchestration:
      session_minutes: 60
      roles:
        default: {agent: claude}
        implementer: {model: opus, effort: high}

``default`` fills in what a role does not set. A role that names another agent does
not take over model and effort, which belong to the default agent. A value that is
null or not set is left to the CLI, except the agent itself, which is ``claude``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from maid_runner.orchestration.agent_session import AgentRole

_DEFAULT_AGENT = "claude"
_DEFAULT_MINUTES = 60.0
_VALUES = ("agent", "model", "effort")
# Read by driver_commands.
_DRIVER_KEYS = {
    "setup",
    "checks",
    "maid",
    "branch_prefix",
    "worktree_directory",
    "command_minutes",
}


@dataclass(frozen=True)
class RoleSettings:
    """How to run the sessions of one role. ``None`` means the CLI's default."""

    agent: str
    model: str | None = None
    effort: str | None = None


@dataclass(frozen=True)
class AgentSettings:
    """Settings of all roles and the longest time one session may take."""

    roles: dict[AgentRole, RoleSettings]
    session_minutes: float = _DEFAULT_MINUTES


def load_agent_settings(project_root: Path) -> AgentSettings:
    """Read the settings. Raises ValueError for anything that is not understood."""
    path = project_root / ".maidrc.yaml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        document = None
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    section = _mapping("the file", document).get("orchestration")
    own = {
        key: value
        for key, value in _mapping("orchestration", section).items()
        if key not in _DRIVER_KEYS
    }
    return agent_settings_from_data(own)


def agent_settings_from_data(data: Mapping[str, Any]) -> AgentSettings:
    """Return the settings in ``data``, as the config or an approval holds them."""
    _refuse_unknown("orchestration", data, {"session_minutes", "roles"})
    minutes = data.get("session_minutes", _DEFAULT_MINUTES)
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, (int, float))
        or not math.isfinite(minutes)
        or minutes <= 0
    ):
        raise ValueError("orchestration.session_minutes must be a positive number")
    roles = _mapping("orchestration.roles", data.get("roles"))
    _refuse_unknown(
        "orchestration.roles", roles, {"default", *(role.value for role in AgentRole)}
    )
    given = {name: _role(name, value) for name, value in roles.items()}
    default = {"agent": _DEFAULT_AGENT, **given.get("default", {})}

    def merged(own: dict[str, str]) -> RoleSettings:
        same_agent = own.get("agent", default["agent"]) == default["agent"]
        return RoleSettings(**{**(default if same_agent else {}), **own})

    return AgentSettings(
        roles={role: merged(given.get(role.value, {})) for role in AgentRole},
        session_minutes=float(minutes),
    )


def agent_settings_to_data(settings: AgentSettings) -> dict[str, Any]:
    """Return plain JSON values, for the approval record."""
    return {
        "session_minutes": settings.session_minutes,
        "roles": {role.value: asdict(item) for role, item in settings.roles.items()},
    }


def _role(name: str, value: Any) -> dict[str, str]:
    where = f"orchestration.roles.{name}"
    settings = _mapping(where, value)
    _refuse_unknown(where, settings, set(_VALUES))
    for key, text in settings.items():
        if text is not None and (
            not isinstance(text, str) or not text.strip() or text.startswith("-")
        ):
            raise ValueError(f"{where}.{key} must be a name")
    return {key: text for key, text in settings.items() if text is not None}


def _mapping(name: str, value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return value


def _refuse_unknown(name: str, value: Mapping[str, Any], known: set[str]) -> None:
    unknown = sorted(str(key) for key in value if key not in known)
    if unknown:
        raise ValueError(f"{name} has unknown keys: {', '.join(unknown)}")
