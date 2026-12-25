"""Behavioral contract for driver commands and preflight (136-06)."""

from __future__ import annotations

import subprocess
import sys

import pytest

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="supervision needs Linux"
)

SKILLS = (
    "maid-implementation-review",
    "maid-implementer",
    "maid-plan-review",
    "maid-planner",
)

# Stands in for maid. It records each call and fails where a file says so.
FAKE_MAID = """#!/bin/sh
echo "$@" >> "{log}"
pwd >> "{log}.pwd"
echo "maid $1 output"
test ! -e "fail-$1" || exit 3
test ! -e "write-$1" || echo x > made.txt
test ! -e "commit-$1" || git commit -q --allow-empty -m x
"""


def _git(directory, *arguments):
    subprocess.run(("git", *arguments), cwd=directory, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    main = tmp_path / "project"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.name", "Test")
    _git(main, "config", "user.email", "test@example.com")
    (main / ".gitignore").write_text("*.tmp\n")
    (main / "manifests").mkdir()
    (main / "manifests/first.manifest.yaml").write_text("goal: x\n")
    for skill in SKILLS:
        path = main / ".claude" / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("text\n")
    maid = tmp_path / "bin" / "fake-maid"
    maid.parent.mkdir()
    maid.write_text(FAKE_MAID.format(log=tmp_path / "log"))
    maid.chmod(0o755)
    return main


@pytest.fixture
def preflight(tmp_path, project):
    """Commit the project, create the run worktree and run preflight there."""
    from maid_runner.orchestration.driver_commands import DriverSettings
    from maid_runner.orchestration.preflight import PreflightReport, run_preflight
    from maid_runner.orchestration.workspace import create_workspace

    def run(agents=("claude",), should_stop=None, **settings):
        _git(project, "add", ".")
        _git(project, "commit", "-q", "-m", "base")
        workspace = create_workspace(project, "r1")
        record = tmp_path / "record"
        record.mkdir()
        settings = DriverSettings(
            maid=(str(tmp_path / "bin" / "fake-maid"),), **settings
        )
        report = run_preflight(workspace, settings, agents, record, should_stop)
        assert isinstance(report, PreflightReport)
        assert report.commit == workspace.base_commit
        return report

    return run


def _log(tmp_path):
    log = tmp_path / "log"
    return log.read_text().splitlines() if log.exists() else []


def _say(tmp_path, word):
    return ("sh", "-c", f"echo {word} >> {tmp_path / 'log'}")


@linux_only
def test_good_base_passes_in_order_and_keeps_all_output(tmp_path, preflight):
    report = preflight(
        setup=(_say(tmp_path, "setup"),),
        checks=(_say(tmp_path, "check"),),
    )

    assert report.problem is None
    assert _log(tmp_path) == ["setup", "validate", "check", "test"]
    assert [record.passed for record in report.commands] == [True] * 4
    record = report.commands[1]
    assert record.command[1:] == ("validate",)
    run_folder = str(tmp_path / "project-maid-runs" / "r1")
    assert (tmp_path / "log.pwd").read_text().splitlines() == [run_folder] * 2
    assert (record.exit_code, record.error) == (0, None)
    assert (record.outcome.value, record.duration_seconds > 0) == ("completed", True)
    assert (tmp_path / "record" / "02.txt").read_text() == "maid validate output\n"
    assert len(list((tmp_path / "record").iterdir())) == 8


@linux_only
def test_project_without_manifests_is_a_good_base(tmp_path, project, preflight):
    (project / "manifests/first.manifest.yaml").unlink()
    (project / "manifests/drafts").mkdir()
    (project / "manifests/drafts/idea.manifest.yaml").write_text("goal: x\n")

    assert preflight().problem is None

    assert _log(tmp_path) == ["validate --allow-empty", "test"]


@linux_only
@pytest.mark.parametrize(
    "failing, ran",
    [
        ("setup", ["setup"]),
        ("validate", ["setup", "validate"]),
        ("check", ["setup", "validate", "check"]),
        ("test", ["setup", "validate", "check", "test"]),
    ],
)
def test_first_failure_stops_preflight(tmp_path, project, preflight, failing, ran):
    (project / f"fail-{failing}").write_text("")
    commands = {
        name: ("sh", "-c", f"echo {name} >> {tmp_path / 'log'}; test ! -e fail-{name}")
        for name in ("setup", "check")
    }

    report = preflight(setup=(commands["setup"],), checks=(commands["check"],))

    assert _log(tmp_path) == ran
    assert failing in report.problem and "exit code" in report.problem
    assert [record.passed for record in report.commands] == [
        *[True] * (len(ran) - 1),
        False,
    ]


@linux_only
def test_command_that_changes_tracked_or_new_files_is_a_problem(tmp_path, preflight):
    report = preflight(
        setup=(("touch", "fine.tmp"), ("sh", "-c", "echo x > made.txt")),
    )

    assert "made.txt" in report.problem and "fine.tmp" not in report.problem
    assert len(report.commands) == 2


@linux_only
@pytest.mark.parametrize("gate", ["validate", "test"])
def test_gate_that_changes_files_or_commits_is_noticed(project, preflight, gate):
    (project / f"write-{gate}").write_text("")

    report = preflight()

    assert "made.txt" in report.problem
    assert report.commands[-1].command[1:] == (gate,)


@linux_only
@pytest.mark.parametrize("gate", ["validate", "test"])
def test_gate_that_commits_is_an_error(project, preflight, gate):
    from maid_runner.orchestration.workspace import WorkspaceError

    (project / f"commit-{gate}").write_text("")

    with pytest.raises(WorkspaceError, match=f"{gate} made a commit"):
        preflight()


@linux_only
def test_setup_stops_at_its_first_failure_and_can_install_skills(
    tmp_path, project, preflight
):
    (project / ".gitignore").write_text(".claude/\n")
    folders = " ".join(f".claude/skills/{skill}" for skill in SKILLS)
    install = f"mkdir -p {folders}; for f in {folders}; do echo x > $f/SKILL.md; done"

    report = preflight(setup=(("sh", "-c", install), ("false",), _say(tmp_path, "no")))

    assert report.problem == "false: exit code 1"
    assert len(report.commands) == 2 and _log(tmp_path) == []


@linux_only
def test_skills_are_checked_after_setup(project, preflight):
    (project / ".gitignore").write_text(".claude/\n")
    folders = " ".join(f".claude/skills/{skill}" for skill in SKILLS)
    install = f"mkdir -p {folders}; for f in {folders}; do echo x > $f/SKILL.md; done"

    assert preflight(setup=(("sh", "-c", install),)).problem is None


@linux_only
def test_unreadable_file_of_a_command_is_a_problem(preflight):
    leave = ("sh", "-c", "touch secret.py; chmod 000 secret.py")

    assert "secret.py" in preflight(setup=(leave,)).problem


@linux_only
def test_command_that_commits_is_an_error(preflight):
    from maid_runner.orchestration.workspace import WorkspaceError

    with pytest.raises(WorkspaceError, match="commit"):
        preflight(setup=(("git", "commit", "-q", "--allow-empty", "-m", "x"),))


@linux_only
def test_changed_worktree_is_a_problem_before_any_command(tmp_path, project):
    from maid_runner.orchestration.driver_commands import DriverSettings
    from maid_runner.orchestration.preflight import run_preflight
    from maid_runner.orchestration.workspace import create_workspace

    _git(project, "add", ".")
    _git(project, "commit", "-q", "-m", "base")
    workspace = create_workspace(project, "r1")
    (workspace.path / "left.txt").write_text("")

    report = run_preflight(workspace, DriverSettings(), ["claude"], tmp_path / "no")

    assert "left.txt" in report.problem
    assert report.commands == ()


@linux_only
def test_missing_skills_are_named_before_any_gate(tmp_path, project, preflight):
    (project / ".claude" / "skills" / "maid-planner" / "SKILL.md").unlink()

    report = preflight(agents=("claude", "codex"))

    assert ".claude/skills/maid-planner/SKILL.md" in report.problem
    assert ".codex/skills/maid-implementer/SKILL.md" in report.problem
    assert ".claude/skills/maid-implementer/SKILL.md" not in report.problem
    assert _log(tmp_path) == []


def test_skills_of_each_used_agent_are_needed(project):
    from maid_runner.orchestration.preflight import missing_skills

    assert missing_skills(project, ["claude", "claude"]) == ()
    assert missing_skills(project, ["codex", "codex"]) == tuple(
        f".codex/skills/{name}/SKILL.md" for name in sorted(SKILLS)
    )


@linux_only
def test_missing_tool_is_a_problem(tmp_path, preflight):
    report = preflight(setup=(("no-such-tool-here",),))

    assert "no-such-tool-here" in report.problem
    assert report.commands[0].exit_code is None
    assert report.commands[0].error


@linux_only
def test_slow_command_is_ended(tmp_path, preflight):
    report = preflight(setup=(("sleep", "60"),), command_minutes=0.01)

    assert "timed_out" in report.problem
    assert report.commands[0].outcome.value == "timed_out"
    assert report.commands[0].duration_seconds < 5


@linux_only
def test_stop_request_ends_preflight(tmp_path, preflight):
    started = tmp_path / "started"

    report = preflight(
        setup=(("sh", "-c", f"touch {started}; sleep 60"),), should_stop=started.exists
    )

    assert "stopped" in report.problem


@linux_only
def test_driver_command_does_not_inherit_git_variables(tmp_path, monkeypatch):
    from maid_runner.orchestration.driver_commands import (
        CommandRecord,
        DriverSettings,
        run_driver_command,
    )

    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    output = tmp_path / "out.txt"

    record = run_driver_command(
        iter(["sh", "-c", 'echo "[$GIT_DIR] $LC_ALL"; echo problem >&2; exit 2']),
        tmp_path,
        output,
        DriverSettings(),
    )

    assert isinstance(record, CommandRecord)
    assert (record.passed, record.exit_code) == (False, 2)
    assert output.read_text() == "[] C.UTF-8\n"
    assert (tmp_path / "out.txt.err").read_text() == "problem\n"


def test_settings_are_read_from_the_project_config(tmp_path):
    from maid_runner.orchestration.driver_commands import (
        DriverSettings,
        load_driver_settings,
    )

    assert load_driver_settings(tmp_path) == DriverSettings()
    (tmp_path / ".maidrc.yaml").write_text(
        """
orchestration:
  setup: ["uv sync --group 'dev tools'", [make, assets]]
  checks: [ruff check .]
  maid: uv run maid
  branch_prefix: runs/
  worktree_directory: ../runs
  command_minutes: 5
  roles: {}
"""
    )
    settings = load_driver_settings(tmp_path)

    assert settings.setup == (
        ("uv", "sync", "--group", "dev tools"),
        ("make", "assets"),
    )
    assert settings.checks == (("ruff", "check", "."),)
    assert settings.maid == ("uv", "run", "maid")
    assert settings.branch_prefix == "runs/"
    assert settings.worktree_directory == "../runs"
    assert settings.command_minutes == 5


def test_defaults_are_fixed():
    from maid_runner.orchestration.driver_commands import DriverSettings

    settings = DriverSettings()

    assert (settings.setup, settings.checks) == ((), ())
    assert (settings.branch_prefix, settings.worktree_directory) == ("maid-run/", None)
    assert settings.command_minutes == 60


def test_agent_settings_accept_the_driver_settings_beside_them(tmp_path):
    from maid_runner.orchestration.role_settings import load_agent_settings

    (tmp_path / ".maidrc.yaml").write_text(
        "orchestration: {setup: [], checks: [], maid: maid, branch_prefix: a/,"
        " worktree_directory: b, command_minutes: 5, session_minutes: 7}\n"
    )

    assert load_agent_settings(tmp_path).session_minutes == 7


@pytest.mark.parametrize(
    "text, name",
    [
        ("setup: make", "setup"),
        ("setup: ['']", "setup"),
        ("setup: [[]]", "setup"),
        ("setup: [[make, 5]]", "setup"),
        ("setup: [[make, '']]", "setup"),
        ('checks: ["it\'s"]', "checks"),
        ("checks: [{run: make}]", "checks"),
        ("maid: 5", "maid"),
        ("branch_prefix: ''", "branch_prefix"),
        ("worktree_directory: [a]", "worktree_directory"),
        ("command_minutes: 0", "command_minutes"),
        ("command_minutes: true", "command_minutes"),
        ("command_minutes: .nan", "command_minutes"),
        ("setup: [", "maidrc"),
    ],
)
def test_misunderstood_settings_are_refused(tmp_path, text, name):
    from maid_runner.orchestration.driver_commands import load_driver_settings

    (tmp_path / ".maidrc.yaml").write_text(f"orchestration:\n  {text}\n")

    with pytest.raises(ValueError, match=f"orchestration.{name}|maidrc.yaml: "):
        load_driver_settings(tmp_path)


def test_driver_uses_its_own_maid_unless_the_project_names_one(tmp_path, monkeypatch):
    from maid_runner.orchestration.driver_commands import DriverSettings, maid_command

    for folder in ("own", "other"):
        maid = tmp_path / folder / "maid"
        maid.parent.mkdir()
        maid.write_text("#!/bin/sh\n")
        maid.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "other"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "own" / "python"))
    own = str(tmp_path / "own" / "maid")

    assert maid_command(DriverSettings(), "test", "--json") == (own, "test", "--json")
    named = DriverSettings(maid=("uv", "run", "maid"))
    assert maid_command(named, "validate") == ("uv", "run", "maid", "validate")
    (tmp_path / "own" / "maid").unlink()
    assert maid_command(DriverSettings(), "test") == ("maid", "test")
