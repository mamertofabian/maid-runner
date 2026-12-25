"""Behavioral contract for the agent settings in .maidrc.yaml (136-04)."""

from __future__ import annotations

import json

import pytest


def _load(tmp_path, text):
    from maid_runner.orchestration.role_settings import load_agent_settings

    if text is not None:
        (tmp_path / ".maidrc.yaml").write_text(text)
    return load_agent_settings(tmp_path)


@pytest.mark.parametrize(
    "text",
    [None, "", "test_execution: {}\n", "orchestration:\n", "orchestration: {}\n"],
)
def test_without_settings_every_role_uses_claude_with_its_own_defaults(tmp_path, text):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import AgentSettings, RoleSettings

    settings = _load(tmp_path, text)

    plain = RoleSettings(agent="claude", model=None, effort=None)
    assert settings == AgentSettings(roles={role: plain for role in AgentRole})
    assert settings.session_minutes == 60


def test_role_values_win_over_default_values(tmp_path):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import RoleSettings

    settings = _load(
        tmp_path,
        """
orchestration:
  session_minutes: 7.5
  roles:
    default: {agent: codex, model: big}
    planner: {effort: high}
    plan_reviewer: {agent: claude, model: small}
""",
    )

    assert settings.session_minutes == 7.5
    assert settings.roles[AgentRole.PLANNER] == RoleSettings("codex", "big", "high")
    reviewer = settings.roles[AgentRole.PLAN_REVIEWER]
    assert (reviewer.agent, reviewer.model, reviewer.effort) == (
        "claude",
        "small",
        None,
    )
    assert settings.roles[AgentRole.IMPLEMENTER] == RoleSettings("codex", "big")


def test_role_with_another_agent_does_not_take_over_a_foreign_model(tmp_path):
    from maid_runner.orchestration.agent_session import AgentRole
    from maid_runner.orchestration.role_settings import RoleSettings

    settings = _load(
        tmp_path,
        """
orchestration:
  roles:
    default: {agent: codex, model: big, effort: high}
    test_reviewer: {agent: claude}
    planner: {agent: codex}
    implementer: {agent: null, model: null}
""",
    )

    assert settings.roles[AgentRole.TEST_REVIEWER] == RoleSettings("claude")
    for role in (AgentRole.PLANNER, AgentRole.IMPLEMENTER):
        assert settings.roles[role] == RoleSettings("codex", "big", "high")


def test_settings_survive_the_approval_record(tmp_path):
    from maid_runner.orchestration.role_settings import (
        agent_settings_from_data,
        agent_settings_to_data,
    )

    settings = _load(
        tmp_path,
        "orchestration: {session_minutes: 5, roles: {planner: {model: big}}}\n",
    )
    data = agent_settings_to_data(settings)

    assert json.loads(json.dumps(data)) == data
    assert data["roles"]["planner"] == {
        "agent": "claude",
        "model": "big",
        "effort": None,
    }
    assert agent_settings_from_data(data) == settings


@pytest.mark.parametrize(
    "text, name",
    [
        ("orchestration: 5", "orchestration"),
        ("orchestration: {role: {}}", "role"),
        ("orchestration: {roles: [planner]}", "roles"),
        ("orchestration: {roles: {plannr: {}}}", "plannr"),
        ("orchestration: {roles: {planner: big}}", "planner"),
        ("orchestration: {roles: {planner: {modle: big}}}", "modle"),
        ("orchestration: {roles: {planner: {model: 5}}}", "model"),
        ("orchestration: {roles: {planner: {model: ''}}}", "model"),
        ("orchestration: {roles: {planner: {effort: --yolo}}}", "effort"),
        ("orchestration: {roles: {planner: {agent: 5}}}", "agent"),
        ("orchestration: {roles: {planner: {agent: ''}}}", "agent"),
        ("orchestration: {session_minutes: 0}", "session_minutes"),
        ("orchestration: {session_minutes: true}", "session_minutes"),
        ("orchestration: {session_minutes: .inf}", "session_minutes"),
        ("orchestration: {session_minutes: long}", "session_minutes"),
        ("[a, b]", "mapping"),
        ("orchestration: {", ".maidrc.yaml"),
    ],
)
def test_misunderstood_settings_are_refused(tmp_path, text, name):
    assert _load(tmp_path, "orchestration: {}").session_minutes == 60
    with pytest.raises(ValueError, match=name):
        _load(tmp_path, text)
