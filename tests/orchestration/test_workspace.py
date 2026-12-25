"""Behavioral contract for the worktree and commits of a run (136-06)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="commits run under supervision"
)


def _git(directory, *arguments):
    return subprocess.run(
        ("git", *arguments), cwd=directory, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A repository, and a linked worktree with its own commit and changes.

    Git reads a private home, not the settings of the person.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("PRE_COMMIT_HOME", str(home / "pre-commit"))
    main = tmp_path / "project"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.name", "Test")
    _git(main, "config", "user.email", "test@example.com")
    (main / "app.py").write_text("one = 1\n")
    (main / "old.py").write_text("old = 1\n")
    (main / ".gitignore").write_text("*.log\n")
    _git(main, "add", ".")
    _git(main, "commit", "-q", "-m", "base")
    _git(main, "worktree", "add", "-q", "-b", "other", str(tmp_path / "linked"))
    (tmp_path / "linked" / "app.py").write_text("linked = 1\n")
    _git(tmp_path / "linked", "commit", "-qam", "linked")
    (tmp_path / "linked" / "app.py").write_text("changed = 1\n")
    return main


@pytest.fixture
def workspace(repository):
    from maid_runner.orchestration.workspace import create_workspace

    return create_workspace(repository, "add-limit")


def _state(directory):
    """Everything about a worktree that a run must leave alone."""
    return (
        _git(directory, "rev-parse", "HEAD"),
        _git(directory, "symbolic-ref", "HEAD"),
        _git(directory, "status", "--porcelain"),
        _git(directory, "diff", "HEAD"),
        _git(directory, "stash", "list"),
    )


def _hook(repository, name, text):
    hook = repository / ".git" / "hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{text}\n")
    hook.chmod(0o755)


# --- Creating ----------------------------------------------------------------


@pytest.mark.parametrize("start", ["project", "linked", "project/sub"])
def test_workspace_is_created_beside_the_main_worktree(tmp_path, repository, start):
    from maid_runner.orchestration.workspace import (
        RunWorkspace,
        create_workspace,
        head_commit,
        main_worktree,
    )

    (repository / "sub").mkdir()
    before = _state(repository), _state(tmp_path / "linked")
    head = _git(tmp_path / start, "rev-parse", "HEAD").strip()

    workspace = create_workspace(tmp_path / start, "add-limit")

    assert workspace.path == tmp_path / "project-maid-runs" / "add-limit"
    assert isinstance(workspace, RunWorkspace)
    assert (workspace.branch, workspace.base_commit) == ("maid-run/add-limit", head)
    committed = "linked = 1\n" if start == "linked" else "one = 1\n"
    assert (workspace.path / "app.py").read_text() == committed
    assert head_commit(workspace) == head
    assert main_worktree(workspace.path) == main_worktree(repository) == repository
    assert (_state(repository), _state(tmp_path / "linked")) == before
    assert _git(repository, "config", "--local", "--list").count("branch.") == 0


def test_workspace_can_start_elsewhere_and_from_another_commit(tmp_path, repository):
    from maid_runner.orchestration.workspace import create_workspace

    first = _git(repository, "rev-parse", "HEAD").strip()
    (repository / "app.py").write_text("two = 2\n")
    _git(repository, "commit", "-qam", "second")

    relative = create_workspace(
        repository,
        "r1",
        base="HEAD~1",
        branch_prefix="runs/",
        parent=Path("../deep/er"),
    )
    absolute = create_workspace(repository, "r2", parent=tmp_path / "abs")

    assert relative.path == tmp_path / "deep" / "er" / "r1"
    assert (relative.branch, relative.base_commit) == ("runs/r1", first)
    assert (relative.path / "app.py").read_text() == "one = 1\n"
    # A relative folder does not depend on the directory that asks.
    (repository / "sub").mkdir()
    inner = create_workspace(repository / "sub", "r3", parent=Path("../deep/er"))
    assert inner.path == tmp_path / "deep" / "er" / "r3"
    assert absolute.path == tmp_path / "abs" / "r2"
    assert (absolute.path / "app.py").read_text() == "two = 2\n"


@pytest.mark.parametrize(
    "changes",
    [
        {"run_id": "../escape"},
        {"run_id": "Upper"},
        {"run_id": ""},
        {"run_id": "add-limit\n"},
        {"base": "no-such-commit"},
        {"base": "--all"},
        {"branch_prefix": "bad..prefix/"},
        {"branch_prefix": "-x/"},
        {"parent": Path("runs")},
        {"parent": Path("../linked/runs")},
    ],
)
def test_unusable_workspace_is_refused_and_nothing_is_made(
    tmp_path, repository, changes
):
    from maid_runner.orchestration.workspace import WorkspaceError, create_workspace

    values = {"run_id": "add-limit", **changes}

    with pytest.raises(WorkspaceError):
        create_workspace(repository, **values)

    assert _git(repository, "branch", "--format=%(refname:short)").split() == [
        "main",
        "other",
    ]
    assert not (repository / "runs").exists()
    assert not (tmp_path / "project-maid-runs" / "add-limit").exists()


def test_existing_branch_or_folder_is_never_reused(tmp_path, repository):
    from maid_runner.orchestration.workspace import WorkspaceError, create_workspace

    _git(repository, "branch", "maid-run/taken")
    folder = tmp_path / "project-maid-runs" / "full"
    folder.mkdir(parents=True)

    for run_id in ("taken", "full"):
        with pytest.raises(WorkspaceError, match=run_id):
            create_workspace(repository, run_id)
    assert list(folder.iterdir()) == []


def test_changes_that_a_run_would_not_include_are_listed(repository, tmp_path):
    from maid_runner.orchestration.workspace import uncommitted_paths

    assert uncommitted_paths(repository) == ()
    (repository / "sub").mkdir()
    (repository / "sub" / "néw file.py").write_text("")
    (repository / "noise.log").write_text("")
    (repository / "old.py").unlink()
    (repository / "app.py").write_text("two = 2\n")
    _git(repository, "add", "app.py")

    expected = ("app.py", "old.py", "sub/néw file.py")
    assert uncommitted_paths(repository) == expected
    assert uncommitted_paths(repository / "sub") == expected


def test_git_uses_the_given_directory_whatever_the_environment_says(
    tmp_path, repository, monkeypatch
):
    from maid_runner.orchestration.git_commands import (
        GitError,
        git_environment,
        git_paths,
        run_git,
    )

    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("Git_Config_Key_0", "core.hooksPath")
    monkeypatch.setenv("KEPT", "1")

    top = run_git(repository, "rev-parse", "--show-toplevel").decode().strip()

    assert top == str(repository)
    environment = git_environment()
    assert environment["KEPT"] == "1"
    names = [name for name in environment if name.upper().startswith("GIT_")]
    assert names == ["GIT_TERMINAL_PROMPT"]
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert run_git(repository, "hash-object", "--stdin", stdin=b"x")
    assert git_paths(b"a b\0\xc3\xa9\0") == ("a b", "é")
    assert run_git(repository, "ls-files", "app.py") == b"app.py\n"
    assert run_git(repository, "ls-files", "*.py") == b""
    with pytest.raises(GitError, match="no-such"):
        run_git(repository, "rev-parse", "--verify", "no-such")
    with pytest.raises(GitError):
        run_git(tmp_path / "missing", "status")


def test_git_shows_stored_content_and_not_a_replacement(repository):
    from maid_runner.orchestration.git_commands import run_git

    app, old = (
        _git(repository, "rev-parse", f"HEAD:{name}").strip()
        for name in ("app.py", "old.py")
    )
    _git(repository, "replace", app, old)
    assert run_git(repository, "show", "HEAD:app.py") == b"one = 1\n"


# --- Committing --------------------------------------------------------------


def test_commit_holds_exactly_the_given_paths(tmp_path, repository, workspace):
    from maid_runner.orchestration.workspace import commit_paths, head_commit

    before = _state(repository), _state(tmp_path / "linked")
    main_head = _git(repository, "rev-parse", "main")
    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "old.py").unlink()
    (workspace.path / "sub").mkdir()
    for name in ("new [1].py", "*.py", "é.py"):
        (workspace.path / "sub" / name).write_text("new = 1\n")
    (workspace.path / "left.py").write_text("left = 1\n")
    _git(repository, "config", "commit.cleanup", "strip")
    message = "feat: add limit\n\n# kept line\n"
    paths = ["app.py", "old.py", "sub/new [1].py", "sub/*.py"]

    commit = commit_paths(workspace, iter(paths), message)

    assert commit == head_commit(workspace) != workspace.base_commit
    names = _git(
        workspace.path, "diff", "--name-only", "--no-renames", "-z", "HEAD~1", "HEAD"
    )
    assert sorted(names.strip("\0").split("\0")) == sorted(paths)
    assert _git(workspace.path, "log", "-1", "--format=%P").strip() == (
        workspace.base_commit
    )
    assert _git(workspace.path, "log", "-1", "--format=%B").rstrip("\n") == (
        message.rstrip("\n")
    )
    left = _git(workspace.path, "status", "--porcelain", "-z", "-uall")
    assert sorted(left.strip("\0").split("\0")) == ["?? left.py", "?? sub/é.py"]
    assert (_state(repository), _state(tmp_path / "linked")) == before
    assert _git(repository, "rev-parse", "main") == main_head


def _assert_refused(workspace, paths, before, **options):
    from maid_runner.orchestration.workspace import WorkspaceError, commit_paths

    with pytest.raises(WorkspaceError) as raised:
        commit_paths(workspace, paths, "message", **options)
    assert _git(workspace.path, "rev-parse", "HEAD").strip() == before
    assert _git(workspace.path, "diff", "--cached", "--name-only") == ""
    return raised.value


@pytest.mark.parametrize(
    "paths", [[], ["old.py"], ["app.py", "missing.py"], ["sub"], ["x.log"], ["../y"]]
)
def test_only_changed_files_can_be_committed(workspace, paths):
    from maid_runner.orchestration.workspace import CommitRefusedError

    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "x.log").write_text("")
    (workspace.path / "sub").mkdir()
    (workspace.path / "sub" / "a.py").write_text("")

    error = _assert_refused(workspace, paths, workspace.base_commit)

    # Refused before git commit ran.
    assert not isinstance(error, CommitRefusedError)
    assert (workspace.path / "app.py").read_text() == "two = 2\n"


@pytest.mark.parametrize("name", ["vendor", "vendor/"])
def test_folder_with_its_own_repository_is_refused_before_any_hook(
    repository, workspace, name
):
    from maid_runner.orchestration.workspace import CommitRefusedError

    vendor = workspace.path / "vendor"
    vendor.mkdir()
    _git(vendor, "init", "-q")
    author = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    _git(vendor, *author, "commit", "-q", "--allow-empty", "-m", "x")
    _hook(repository, "pre-commit", "touch hook-ran.py")

    error = _assert_refused(workspace, [name], workspace.base_commit)

    assert not isinstance(error, CommitRefusedError)
    assert "vendor" in str(error)
    assert not (workspace.path / "hook-ran.py").exists()


@pytest.mark.parametrize("end", ["exit 1", "sleep 60"])
def test_files_that_a_failed_hook_changed_are_named(repository, workspace, end):
    """Hook frameworks put other changes away while they run."""
    _hook(repository, "pre-commit", f"git checkout -q -- old.py; {end}")
    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "old.py").write_text("mine = 1\n")

    def stop():
        return "mine" not in (workspace.path / "old.py").read_text()

    error = _assert_refused(
        workspace, ["app.py"], workspace.base_commit, should_stop=stop
    )

    assert "old.py" in str(error)


def test_foreign_staged_content_is_not_committed_and_not_touched(workspace):
    from maid_runner.orchestration.workspace import WorkspaceError, commit_paths

    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "old.py").write_text("two = 2\n")
    _git(workspace.path, "add", "old.py")

    with pytest.raises(WorkspaceError, match="staged"):
        commit_paths(workspace, ["app.py"], "message")

    assert _git(workspace.path, "diff", "--cached", "--name-only") == "old.py\n"


@pytest.mark.parametrize(
    "hook, kept",
    [
        ("echo not good >&2; exit 1", "two = 2\n"),
        ("echo 'fixed = 1' > app.py; exit 1", "fixed = 1\n"),
        ("echo 'fixed = 1' > app.py", "fixed = 1\n"),
        ("echo 'fixed = 1' > app.py; git add app.py", "fixed = 1\n"),
        ("echo 'more = 1' > more.py; git add more.py", "two = 2\n"),
        ("echo 'more = 1' > more.py", "two = 2\n"),
        ("echo 'changed = 1' > left.py", "two = 2\n"),
        ("git log -1 --format=%s | grep -q message && git add left.py", "two = 2\n"),
    ],
)
def test_failing_or_changing_hook_leaves_no_commit_and_nothing_staged(
    repository, workspace, hook, kept
):
    from maid_runner.orchestration.workspace import CommitRefusedError

    _hook(repository, "post-commit" if "git log" in hook else "pre-commit", hook)
    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "left.py").write_text("left = 1\n")

    error = _assert_refused(workspace, ["app.py"], workspace.base_commit)

    assert isinstance(error, CommitRefusedError)
    assert "not good" in str(error) or "not good" not in hook
    assert (workspace.path / "app.py").read_text() == kept
    left = "changed = 1\n" if "> left.py" in hook else "left = 1\n"
    assert (workspace.path / "left.py").read_text() == left


def test_unfinished_merge_is_not_committed(repository, workspace):
    _git(workspace.path, "merge", "-q", "-s", "ours", "--no-commit", "other")
    (workspace.path / "app.py").write_text("two = 2\n")

    assert _assert_refused(workspace, ["app.py"], workspace.base_commit)
    # It is still there for the person to finish.
    assert _git(workspace.path, "rev-parse", "MERGE_HEAD")


def _stopping():
    raise RuntimeError("the run cannot be read")


@pytest.mark.parametrize(
    "message, options, expected",
    [
        ("update \udcff", {}, "UnicodeEncodeError"),
        ("update", {"timeout": 0}, "ValueError"),
        ("update", {"should_stop": _stopping}, "RuntimeError"),
        ("update", {}, "SupervisionUnavailableError"),
    ],
)
def test_error_after_staging_leaves_nothing_staged(
    repository, workspace, monkeypatch, message, options, expected
):
    from maid_runner.orchestration.workspace import commit_paths

    if "should_stop" in options:  # It is asked only while git works.
        _hook(repository, "pre-commit", "sleep 60")
    (workspace.path / "app.py").write_text("two = 2\n")

    with monkeypatch.context() as patch, pytest.raises(Exception) as raised:
        if expected == "SupervisionUnavailableError":
            patch.setattr(sys, "platform", "unknown")
        commit_paths(workspace, ["app.py"], message, **options)

    assert type(raised.value).__name__ == expected
    assert _git(workspace.path, "diff", "--cached", "--name-only") == ""
    assert _git(workspace.path, "rev-parse", "HEAD").strip() == workspace.base_commit
    if "should_stop" in options:
        _hook(repository, "pre-commit", "exit 0")
    assert commit_paths(workspace, ["app.py"], "update")


@pytest.mark.skipif(not hasattr(os, "geteuid") or not os.geteuid(), reason="not root")
@pytest.mark.parametrize("by_hook", [False, True])
def test_commit_beside_an_unreadable_file_is_refused(repository, workspace, by_hook):
    from maid_runner.orchestration.workspace import (
        CommitRefusedError,
        commit_paths,
        uncommitted_paths,
    )

    if by_hook:
        _hook(repository, "post-commit", "touch secret.py; chmod 000 secret.py")
    else:
        (workspace.path / "secret.py").touch(mode=0o000)
    (workspace.path / "app.py").write_text("two = 2\n")

    with pytest.raises(CommitRefusedError, match="secret.py"):
        commit_paths(workspace, ["app.py"], "message")

    assert uncommitted_paths(workspace.path) == ("app.py", "secret.py")
    assert _git(workspace.path, "rev-parse", "HEAD").strip() == workspace.base_commit
    assert _git(workspace.path, "diff", "--cached", "--name-only") == ""


def test_message_hook_may_change_the_message(repository, workspace):
    from maid_runner.orchestration.workspace import commit_paths

    _hook(repository, "commit-msg", 'echo "Ticket: 1" >> "$1"')
    (workspace.path / "app.py").write_text("two = 2\n")

    commit_paths(workspace, ["app.py"], "message\n")

    assert "Ticket: 1" in _git(workspace.path, "log", "-1", "--format=%B")


def test_commit_added_by_a_hook_is_taken_back(repository, workspace):
    from maid_runner.orchestration.workspace import CommitRefusedError

    _hook(
        repository,
        "post-commit",
        'test "$(git log -1 --format=%s)" = more ||'
        " git commit -q --allow-empty -m more",
    )
    (workspace.path / "app.py").write_text("two = 2\n")

    error = _assert_refused(workspace, ["app.py"], workspace.base_commit)

    assert isinstance(error, CommitRefusedError)


def test_hook_that_switches_the_branch_does_not_move_that_branch(repository, workspace):
    from maid_runner.orchestration.workspace import (
        CommitRefusedError,
        WorkspaceError,
        commit_paths,
    )

    _hook(
        repository,
        "post-commit",
        "git switch -q -c elsewhere && git commit -q --allow-empty -m x; exit 0",
    )
    (workspace.path / "app.py").write_text("two = 2\n")

    with pytest.raises(WorkspaceError, match="elsewhere") as raised:
        commit_paths(workspace, ["app.py"], "message")

    # The commit exists, so this must not say that it was refused.
    assert not isinstance(raised.value, CommitRefusedError)

    assert _git(repository, "rev-parse", "elsewhere~1") == _git(
        repository, "rev-parse", workspace.branch
    )


def test_nothing_is_undone_while_a_hook_may_still_run(tmp_path, repository, workspace):
    from maid_runner.orchestration.workspace import (
        CommitRefusedError,
        WorkspaceError,
        commit_paths,
    )

    # The parent of git is the supervisor.
    _hook(
        repository,
        "pre-commit",
        f"echo $$ > {tmp_path}/hook; read -r _ _ _ up _ < /proc/$PPID/stat;"
        " kill -9 $up; exec sleep 60",
    )
    (workspace.path / "app.py").write_text("two = 2\n")

    try:
        with pytest.raises(WorkspaceError, match="unproven") as raised:
            commit_paths(workspace, ["app.py"], "message", timeout=20)
        staged = _git(workspace.path, "diff", "--cached", "--name-only")
    finally:
        os.kill(int((tmp_path / "hook").read_text()), signal.SIGKILL)

    assert not isinstance(raised.value, CommitRefusedError)
    assert staged == "app.py\n"


def test_hook_runs_in_the_run_worktree_without_a_terminal(
    tmp_path, repository, workspace, monkeypatch
):
    from maid_runner.orchestration.workspace import commit_paths

    _hook(
        repository,
        "pre-commit",
        f"git rev-parse --show-toplevel > {tmp_path}/seen; test -t 0 && exit 1; exit 0",
    )
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "foreign-index"))
    (workspace.path / "app.py").write_text("two = 2\n")

    commit_paths(workspace, ["app.py"], "message")

    assert (tmp_path / "seen").read_text() == f"{workspace.path}\n"
    assert not (tmp_path / "foreign-index").exists()


@pytest.mark.parametrize("hook", ["pre-commit", "post-commit"])
def test_slow_hook_can_time_out_or_be_stopped(tmp_path, repository, workspace, hook):
    _hook(repository, hook, f"touch {tmp_path}/started; exec sleep 60")
    (workspace.path / "app.py").write_text("two = 2\n")

    began = time.monotonic()
    error = _assert_refused(workspace, ["app.py"], workspace.base_commit, timeout=0.5)
    assert time.monotonic() - began < 15
    assert "timed_out" in str(error)
    (tmp_path / "started").unlink()
    error = _assert_refused(
        workspace,
        ["app.py"],
        workspace.base_commit,
        should_stop=(tmp_path / "started").exists,
    )
    assert "stopped" in str(error)


def test_run_never_commits_on_another_branch(workspace):
    from maid_runner.orchestration.workspace import (
        WorkspaceError,
        commit_paths,
        head_commit,
    )

    (workspace.path / "app.py").write_text("two = 2\n")
    for switch in (("switch", "-qc", "else"), ("switch", "-q", "--detach")):
        _git(workspace.path, *switch)
        with pytest.raises(WorkspaceError):
            commit_paths(workspace, ["app.py"], "message")
        with pytest.raises(WorkspaceError):
            head_commit(workspace)
    assert _git(workspace.path, "rev-parse", "else").strip() == workspace.base_commit


def test_hook_framework_commits_only_on_the_run_branch(tmp_path, repository, workspace):
    """The hook framework of this repository, which sets changes aside itself."""
    from maid_runner.orchestration.workspace import commit_paths

    pytest.importorskip("pre_commit")
    (workspace.path / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n"
        "  - {id: one, name: one, language: system, types: [python],"
        " entry: python3 -m py_compile}\n"
        "  - {id: two, name: two, language: system, pass_filenames: false,"
        " entry: grep -q one old.py}\n"
    )
    _hook(
        repository,
        "pre-commit",
        f"exec '{sys.executable}' -m pre_commit hook-impl --hook-type=pre-commit"
        ' --config=.pre-commit-config.yaml --hook-dir "$(dirname "$0")" -- "$@"',
    )
    (workspace.path / ".gitignore").write_text("*.log\n__pycache__/\n")
    (workspace.path / "old.py").write_text("one = 1\n")
    first = [".gitignore", ".pre-commit-config.yaml", "old.py"]
    commit_paths(workspace, first, "first")
    before = _state(repository), _state(tmp_path / "linked")
    (workspace.path / "app.py").write_text("two = 2\n")
    (workspace.path / "old.py").write_text("changed = 1\n")

    commit = commit_paths(workspace, ["app.py"], "message")

    assert (_state(repository), _state(tmp_path / "linked")) == before
    assert _git(repository, "rev-parse", workspace.branch).strip() == commit
    assert _git(workspace.path, "status", "--porcelain") == " M old.py\n"
    assert (workspace.path / "old.py").read_text() == "changed = 1\n"


def test_fingerprint_changes_with_content_kind_link_and_mode(tmp_path):
    from maid_runner.orchestration.workspace import fingerprint, uncommitted_files

    path, link = tmp_path / "a", tmp_path / "link"
    values = [fingerprint(path)]
    path.write_text("one")
    values.append(fingerprint(path))
    path.write_text("two")
    values.append(fingerprint(path))
    path.chmod(0o755)
    values.append(fingerprint(path))
    link.symlink_to(path)
    values.append(fingerprint(link))
    assert fingerprint(link, follow_links=True) == fingerprint(path)
    values.append(fingerprint(tmp_path))
    path.unlink()
    values.append(fingerprint(tmp_path))
    path.mkdir()
    values.append(fingerprint(path))

    assert len(set(values)) == len(values)
    _git(tmp_path, "init", "-q")
    author = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    _git(tmp_path, *author, "commit", "-q", "--allow-empty", "-m", "x")
    assert uncommitted_files(tmp_path) == {"link": fingerprint(link)}
