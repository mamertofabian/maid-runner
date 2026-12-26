"""The worktree and branch of one orchestrated run.

Implements the paragraph on worktrees in "Storage and recovery" of
``docs/plans/orchestrated-maid-runs.md``. Nothing here deletes a branch, a
worktree or a file, except what ``replace_file`` left.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from maid_runner.core.command_supervision import (
    CommandOutcome,
    run_supervised_command,
)
from maid_runner.orchestration.git_commands import (
    GitError,
    git_environment,
    git_paths,
    run_git,
)

_LEFTOVER = ".maid-tmp"
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class WorkspaceError(Exception):
    """The worktree cannot be created or used as asked."""


class CommitRefusedError(WorkspaceError):
    """Git or a hook refused the commit. Nothing was committed or left staged.

    ``by_hook`` says that a hook ended with an error or changed something.
    """

    def __init__(self, message: str, by_hook: bool = False) -> None:
        super().__init__(message)
        self.by_hook = by_hook


@dataclass(frozen=True)
class RunWorkspace:
    """Where the run works. ``base_commit`` is the commit it started from."""

    path: Path
    branch: str
    base_commit: str


def main_worktree(directory: Path) -> Path:
    """Return the main worktree of the repository, also from a linked one."""
    output = run_git(directory, "worktree", "list", "--porcelain", "-z")
    first = output.split(b"\0", 1)[0]
    return Path(*git_paths(first.removeprefix(b"worktree ")))


def uncommitted_paths(directory: Path) -> tuple[str, ...]:
    """Return changed and untracked files, which a run would not include."""
    return _changed(_top(directory))


def uncommitted_files(directory: Path) -> dict[str, str]:
    """Return the same paths, each with the fingerprint of its content.

    Raises OSError for a file that cannot be read.
    """
    top = _top(directory)
    return {path: fingerprint(top / path) for path in _changed(top)}


def _changed(top: Path) -> tuple[str, ...]:
    changed = run_git(top, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
    new = run_git(top, "ls-files", "--others", "--exclude-standard", "-z")
    return tuple(sorted({*git_paths(changed), *git_paths(new)}))


def fingerprint(path: Path, follow_links: bool = False) -> str:
    """Return a value that changes with content, kind, link or executable bit.

    ``follow_links`` follows ``path`` itself, and links to files inside a folder.
    """
    return _fingerprint(path, follow_links, False)


def _fingerprint(path: Path, follow: bool, nested: bool) -> str:
    try:
        status = path.stat() if follow else path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    if follow and nested and path.is_symlink() and stat.S_ISDIR(status.st_mode):
        status = path.lstat()  # Could lead back to a folder above it.
    if stat.S_ISLNK(status.st_mode):
        return f"link {_digest(os.fsencode(os.readlink(path)))}"
    if stat.S_ISDIR(status.st_mode):
        entries = sorted(os.listdir(path))
        inner = [
            f"{name!r} {_fingerprint(path / name, follow, True)}" for name in entries
        ]
        return f"folder {_digest(os.fsencode(chr(10).join(inner)))}"
    if not stat.S_ISREG(status.st_mode):
        return f"special {status.st_mode}"
    kind = "program" if status.st_mode & stat.S_IXUSR else "file"
    return f"{kind} {_digest(path.read_bytes())}"


def create_workspace(
    repository: Path,
    run_id: str,
    base: str = "HEAD",
    branch_prefix: str = "maid-run/",
    parent: Path | None = None,
) -> RunWorkspace:
    """Create the branch and worktree of a run from one commit.

    ``parent`` defaults to ``<repository>-maid-runs`` beside the main worktree. A
    relative one is taken from the main worktree. It must be outside every
    worktree of the repository.
    """
    if not _RUN_ID.fullmatch(run_id):
        raise WorkspaceError(f"invalid run ID {run_id!r}")
    branch = f"{branch_prefix}{run_id}"
    main = main_worktree(repository)
    if parent is None:
        parent = main.with_name(f"{main.name}-maid-runs")
    path = (main / parent / run_id).resolve()
    listed = run_git(repository, "worktree", "list", "--porcelain", "-z")
    for entry in listed.split(b"\0"):
        if entry.startswith(b"worktree "):
            existing = Path(*git_paths(entry.removeprefix(b"worktree "))).resolve()
            if path == existing or existing in path.parents:
                raise WorkspaceError(f"{path} is inside the worktree {existing}")
    if path.exists() or path.is_symlink():
        raise WorkspaceError(f"{path} already exists")
    try:
        run_git(repository, "check-ref-format", "--branch", branch)
        commit = _commit(repository, base)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Fails if the branch exists. "--no-track" keeps push settings out.
        run_git(
            repository,
            *("worktree", "add", "--quiet", "--no-track", "-b", branch),
            *("--", str(path), commit),
        )
    except (GitError, OSError) as error:
        raise WorkspaceError(f"cannot create {path}: {error}") from error
    return RunWorkspace(path, branch, commit)


def replace_file(path: Path, content: bytes) -> None:
    """Write a file of the worktree so that it is never there with half of its content.

    A driver that is killed can leave the new text beside it. ``remove_leftovers`` knows
    these files by their name.
    """
    beside = path.with_name(f".{path.name}{_LEFTOVER}")
    beside.unlink(missing_ok=True)  # It could be a link to another file.
    beside.write_bytes(content)
    if path.exists():
        shutil.copymode(path, beside)
    os.replace(beside, path)


def remove_leftovers(workspace: RunWorkspace) -> None:
    """Delete what a killed driver left beside the files that it was replacing."""
    places = [Path(name) for name in uncommitted_paths(workspace.path)]
    left = [i for i in places if i.name.startswith(".") and i.name.endswith(_LEFTOVER)]
    if not left:
        return
    tracked = git_paths(run_git(workspace.path, "ls-files", "-z"))
    for place in left:
        if str(place) not in tracked:
            (workspace.path / place).unlink(missing_ok=True)


def head_commit(workspace: RunWorkspace) -> str:
    """Return the current commit. Raises WorkspaceError off the run's branch."""
    try:
        reference = run_git(workspace.path, "symbolic-ref", "HEAD").decode().strip()
    except GitError as error:
        raise WorkspaceError(f"{workspace.path} is not on a branch") from error
    if reference != f"refs/heads/{workspace.branch}":
        raise WorkspaceError(f"{workspace.path} is on {reference}")
    return _commit(workspace.path, "HEAD")


def commit_paths(
    workspace: RunWorkspace,
    paths: Iterable[str],
    message: str,
    timeout: float = 1800,
    should_stop: Callable[[], bool] | None = None,
) -> str:
    """Commit exactly ``paths``, with their current content, and return the ID.

    ``paths`` are relative to the worktree, as git spells them. A deleted file is
    committed as deleted. Hooks run as usual. If git or a hook refuses, or a hook
    changes the commit or the files, there is no commit and nothing stays staged.
    What a hook wrote to files is kept, and so are the paths in question.
    Any WorkspaceError but CommitRefusedError can leave a commit or staged files.
    After every other Exception, such as ValueError for a wrong time limit, nothing
    is committed or staged.
    """
    wanted = set(paths)
    if not wanted:
        raise WorkspaceError("there is nothing to commit")
    before = head_commit(workspace)
    if _staged(workspace):
        raise WorkspaceError("something is staged already")
    if _merges(workspace):  # Taking a commit back would forget the merge.
        raise WorkspaceError("a merge, cherry-pick or revert is not finished")
    try:
        left = _others(workspace, wanted)
    except OSError as error:  # A hook could change it without being noticed.
        raise CommitRefusedError(str(error)) from error
    proven = True
    try:
        run_git(
            workspace.path,
            *("add", "--all", "--pathspec-from-file=-", "--pathspec-file-nul"),
            stdin=b"".join(os.fsencode(path) + b"\0" for path in wanted),
        )
        if wrong := _staged(workspace) ^ wanted:
            raise WorkspaceError(f"not a changed file: {sorted(wrong)}")
        if nested := _repositories(workspace) & wanted:
            raise WorkspaceError(f"a folder with its own repository: {sorted(nested)}")
        tree = run_git(workspace.path, "write-tree")
        result = run_supervised_command(
            ["git", "commit", "--quiet", "--cleanup=verbatim", "--file=-"],
            cwd=workspace.path,
            environment=git_environment(),
            timeout=timeout,
            stdin=message,
            should_stop=should_stop,
        )
        proven = result.outcome is not CommandOutcome.UNPROVEN
        if result.outcome is not CommandOutcome.COMPLETED or result.exit_code != 0:
            detail = result.error or f"{result.stdout}\n{result.stderr}".strip()
            detail = f"{result.outcome.value}: {detail[-2000:]}"
            if result.outcome is CommandOutcome.TIMED_OUT:
                limit = f"did not end within {timeout:g} seconds"
                said = f"{result.stdout}\n{result.stderr}".strip()[-2000:]
                detail = f"timed_out: git commit, with the hooks of the project, {limit}\n{said}".strip()
            # A hook that was ended can leave files in another state than before.
            if proven and left != (now := _others(workspace, wanted)):
                detail += f"\nfiles were changed meanwhile: {_differing(left, now)}"
            # Git itself ends with other codes, for example without an identity.
            raise CommitRefusedError(detail, by_hook=result.exit_code == 1)
        after = head_commit(workspace)
        parents = run_git(workspace.path, "rev-list", "--parents", "-1", after).split()
        committed = run_git(workspace.path, "rev-parse", f"{after}^{{tree}}")
        if parents[1:] != [before.encode()] or committed != tree:
            raise CommitRefusedError("a hook changed what was committed", True)
        if left != (now := _others(workspace, set())):
            changed = f"a hook changed files: {_differing(left, now)}"
            raise CommitRefusedError(changed, True)
        if more := _staged(workspace):
            raise CommitRefusedError(f"a hook left files staged: {sorted(more)}", True)
    except Exception as error:
        if not proven:  # Git or a hook may still be at work here.
            raise WorkspaceError(f"nothing was undone: {error}") from error
        # Takes back the commit and the staging, and leaves every file as it is.
        # A hook that switched to another branch must not cause a reset of that one.
        try:
            head_commit(workspace)
            run_git(workspace.path, "reset", "--quiet", before)
        except GitError as failed:
            raise WorkspaceError(f"{error}; cannot undo: {failed}") from error
        if isinstance(error, GitError):
            raise WorkspaceError(str(error)) from error
        if isinstance(error, OSError):  # For example a file that cannot be read.
            raise CommitRefusedError(str(error)) from error
        raise
    return after


def _others(workspace: RunWorkspace, wanted: set[str]) -> dict[str, str]:
    files = uncommitted_files(workspace.path)
    return {path: value for path, value in files.items() if path not in wanted}


def _differing(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted({path for path, _ in before.items() ^ after.items()})


def _repositories(workspace: RunWorkspace) -> set[str]:
    """Return the folders that the index holds as a commit of another repository."""
    entries = run_git(workspace.path, "ls-files", "--stage", "-z").split(b"\0")
    links = [entry for entry in entries if entry.startswith(b"160000 ")]
    return {path for entry in links for path in git_paths(entry.partition(b"\t")[2])}


def _staged(workspace: RunWorkspace) -> set[str]:
    output = run_git(
        workspace.path, "diff", "--cached", "--name-only", "--no-renames", "-z"
    )
    return set(git_paths(output))


def _merges(workspace: RunWorkspace) -> bool:
    names = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
    places = (
        run_git(workspace.path, "rev-parse", "--git-path", name) for name in names
    )
    return any(
        (workspace.path / Path(*git_paths(place.removesuffix(b"\n")))).exists()
        for place in places
    )


def _commit(directory: Path, name: str) -> str:
    output = run_git(
        directory, "rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}"
    )
    return output.decode().strip()


def _top(directory: Path) -> Path:
    output = run_git(directory, "rev-parse", "--show-toplevel")
    return Path(*git_paths(output.removesuffix(b"\n")))


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
