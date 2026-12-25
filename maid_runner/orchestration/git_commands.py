"""Run git for an orchestrated run, in exactly the directory that is given."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(Exception):
    """A git command failed. The message holds its own explanation."""


def git_environment() -> dict[str, str]:
    """Return the environment without variables that redirect git.

    Inherited ``GIT_`` variables can point git at another repository or index.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith("GIT_")
    }
    return {**environment, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"}


def run_git(directory: Path, *arguments: str, stdin: bytes = b"") -> bytes:
    """Return the output of a git command. Raises GitError if it fails.

    Also if git left out a folder because it could not be read, which it only warns of.
    Paths in arguments are literal, never patterns. Replacement objects are not used,
    because they can make git show other content than it stores.
    """
    command = ("git", "--literal-pathspecs", "--no-replace-objects", *arguments)
    try:
        done = subprocess.run(
            command,
            cwd=directory,
            env=git_environment(),
            input=stdin,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise GitError(f"cannot run git in {directory}: {error}") from error
    if done.returncode != 0 or b"warning: could not open directory" in done.stderr:
        detail = done.stderr.decode(errors="replace").strip()
        shown = " ".join(arguments)[:200]
        raise GitError(f"git {shown} failed: {detail or done.returncode}")
    return done.stdout


def git_paths(output: bytes) -> tuple[str, ...]:
    """Return the names in ``-z`` output, as Python spells file names."""
    return tuple(os.fsdecode(name) for name in output.split(b"\0") if name)
