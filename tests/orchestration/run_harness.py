"""A small project with a run in it, driven by a scripted agent. No model is used."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.orchestration.agent_contract import FakeCli, ScriptedAgent, scripted_step

DRAFT = "manifests/drafts/{}.manifest.yaml"
SKILLS = "maid-plan-review maid-planner maid-implementer maid-implementation-review"


def git(directory, *arguments):
    return subprocess.run(
        ("git", *arguments), cwd=directory, check=True, capture_output=True, text=True
    ).stdout


def make_project(tmp_path, monkeypatch) -> Path:
    """Return a repository. Git reads a private home, not the one of the person."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("MAID_RUN_SESSION", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    main = tmp_path / "project"
    files = {
        "app.py": "def limit():\n    return 1\n",
        "tests/test_app.py": "from app import limit\n\n\ndef test_limit():\n"
        "    assert limit() == 1\n",
        "manifests/drafts/foreign.manifest.yaml": "goal: somebody else's\n",
        ".gitignore": ".maid/\n__pycache__/\n",
        **{f".scripted/skills/{name}/SKILL.md": "text\n" for name in SKILLS.split()},
    }
    for name, text in files.items():
        path = main / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(main, "init", "-q", "-b", "main")
    git(main, "config", "user.name", "Test")
    git(main, "config", "user.email", "test@example.com")
    git(main, "add", ".")
    git(main, "commit", "-q", "-m", "base")
    return main


class RunHarness:
    """One owned run. ``cli`` plans and records the sessions of all roles."""

    def __init__(self, tmp_path, monkeypatch, owner, workspace) -> None:
        self.owner = owner
        self.workspace = workspace
        self.cli = FakeCli(tmp_path, "scripted", monkeypatch)

    @property
    def path(self) -> Path:
        return self.workspace.path

    @property
    def state(self) -> str:
        return self.owner.store.load(self.owner.run_id).position.state.value

    def context(self, *, limits=None, can_resume=True, minutes=1.0, **changes):
        from maid_runner.orchestration.agent_session import AgentRole
        from maid_runner.orchestration.driver_commands import DriverSettings
        from maid_runner.orchestration.role_settings import (
            AgentSettings,
            RoleSettings,
        )
        from maid_runner.orchestration.run_model import RunLimits
        from maid_runner.orchestration.run_session import RunContext

        roles = {
            role: RoleSettings("scripted", model=f"{role.value}-model")
            for role in AgentRole
        }
        values = {
            "owner": self.owner,
            "workspace": self.workspace,
            "agents": AgentSettings(roles, session_minutes=minutes),
            "adapters": {"scripted": ScriptedAgent(can_resume=can_resume)},
            "driver": DriverSettings(),
            "limits": RunLimits(**(limits or {})),
            **changes,
        }
        return RunContext(**values)


def open_run(tmp_path, monkeypatch):
    """Yield a harness for a new run. For use in a fixture."""
    from maid_runner.orchestration.run_store import RunStore, find_run_root
    from maid_runner.orchestration.workspace import create_workspace

    project = make_project(tmp_path, monkeypatch)
    store = RunStore(find_run_root(project))
    store.create("r1")
    workspace = create_workspace(project, "r1")
    with store.own("r1") as owner:
        yield RunHarness(tmp_path, monkeypatch, owner, workspace)


def draft_text(slug="add-limit", extra="", test=""):
    return f"""# draft-kind: implementation
schema: "2"
goal: Add {slug}
type: feature
created: "2026-12-24T00:00:00Z"
files:
  create:
  - path: {slug.replace("-", "_")}.py
    artifacts:
    - kind: function
      name: higher
      args: []
      returns: int
{test}{extra}validate:
- python -m pytest tests -q
"""


def plan_answer(*slugs, questions=(), epic="", **changes):
    return {
        "questions": list(questions),
        "epic": epic,
        "goal": "Higher limits",
        "children": [
            {
                "slug": slug,
                "depends_on": list(slugs[:number]),
                "planned_tests": [f"{slug} returns 2"],
            }
            for number, slug in enumerate(slugs)
        ],
        "criteria": [
            {"id": f"C{number}", "text": f"{slug} works", "child": slug}
            for number, slug in enumerate(slugs)
        ],
        "assumptions": ["Python only"],
        "out_of_scope": ["A user interface"],
        **changes,
    }


def plan_step(*slugs, files=None, **answer):
    """A planner session that writes a valid draft for each child."""
    drafts = {DRAFT.format(slug): draft_text(slug) for slug in slugs}
    return scripted_step(
        plan_answer(*slugs, **answer), write={**drafts, **(files or {})}
    )


def review_step(*blocking, remarks=()):
    findings = [
        {
            "blocking": text in blocking,
            "location": "add-limit",
            "problem": text,
            "suggestion": "Change it.",
        }
        for text in (*blocking, *remarks)
    ]
    return scripted_step({"summary": "Looked at it", "findings": findings})
