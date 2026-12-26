"""Files of a child that its changed contract does not cover any more.

Sessions wrote them while an earlier approval allowed it. The driver puts them back,
because no step after the change may touch them.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping
from pathlib import Path

from maid_runner.orchestration.child_contract import (
    ChildContract,
    earlier_children,
    load_child,
)
from maid_runner.orchestration.git_commands import run_git
from maid_runner.orchestration.run_model import BlockReason
from maid_runner.orchestration.run_session import RunBlockedError, RunContext
from maid_runner.orchestration.run_store import RunOwner
from maid_runner.orchestration.session_changes import WriteStep, allowed_changes
from maid_runner.orchestration.workspace import (
    replace_file,
)
from maid_runner.orchestration.workspace import uncommitted_files


def dropped_files(
    context: RunContext, slug: str, changed: ChildContract | None = None
) -> dict[str, str]:
    """Return the changed files that only an earlier approval allowed, with their text.

    The text of a deleted file is empty. Files that no approval allowed are not among
    them, because somebody else changed those. ``changed`` is the child with a contract
    that waits for approval, and then this counts instead of the approved one.
    """
    top = context.workspace.path
    allowed = _writable(changed or load_child(context, slug))
    earlier: set[str] = set()
    for child in earlier_children(context, slug):
        earlier |= _writable(child)
    found = sorted((earlier - allowed) & uncommitted_files(top).keys())
    require_regular(top, found)
    return {
        path: (
            (top / path).read_bytes().decode(errors="surrogateescape")
            if (top / path).exists()
            else ""
        )
        for path in found
    }


def put_back(context: RunContext, slug: str, paths: Iterable[str]) -> None:
    """Make files as they are in the last commit, or delete them if it has none.

    Also what somebody staged, or git would still call them changed.
    """
    top, paths = context.workspace.path, list(paths)
    known = load_child(context, slug).comparison.base_paths
    require_regular(top, paths)
    for path in paths:
        if path in known:
            words = ("restore", "--source=HEAD", "--staged", "--worktree", "--")
            run_git(top, *words, path)
        else:
            # In this order, or a kill in between would leave it staged but not found.
            words = ("rm", "--cached", "--quiet", "--ignore-unmatch", "--")
            run_git(top, *words, path)
            (top / path).unlink(missing_ok=True)


def keep_dropped(owner: RunOwner, slug: str, dropped: Mapping[str, str]) -> str:
    """Write the whole text of dropped files to a new folder of the run, and name it."""
    folder = owner.new_folder(f"put_back/{slug}-{secrets.token_hex(4)}")
    for path, text in dropped.items():
        place = folder / path
        place.parent.mkdir(parents=True, exist_ok=True)
        replace_file(place, text.encode(errors="surrogateescape"))
    return str(folder)


def describe_dropped(
    dropped: Mapping[str, str], shown: int = 4000, kept: str = ""
) -> str:
    """Return what the writers of a child are told about files that were put back.

    Of a longer text they get the beginning. ``kept`` is the folder that has all of it.
    """
    if not dropped:
        return ""
    lines = [
        "The manifest does not cover these files any more, so they are as in the last "
        "commit again. This is what was in them:"
    ]
    if kept:
        lines.insert(1, f"The complete files are in {kept}")
    for path, text in dropped.items():
        # Bytes that are no text cannot be part of a prompt.
        text = text.encode(errors="surrogateescape").decode(errors="replace")
        text = text.replace("\0", "\N{REPLACEMENT CHARACTER}")
        lines.append(f"--- {path}")
        lines.append(text[:shown].rstrip("\n") if text else "(it was empty or deleted)")
        if len(text) > shown:
            lines.append(f"(and {len(text) - shown} more characters)")
    return "\n".join(lines)


def require_regular(top: Path, paths: Iterable[str]) -> None:
    """Raise RunBlockedError if a link or a folder is in the way of one of the files.

    Reading or writing there could reach a file outside of the worktree.
    """
    for path in sorted(paths):
        place = top / path
        folders = [top / name for name in Path(path).parents][:-1]
        links = any(item.is_symlink() for item in (place, *folders))
        if links or place.is_dir() or any(item.is_file() for item in folders):
            problem = f"{path} cannot be written: a link, or a file and a folder in "
            problem += "each other's place, is in the way. Remove it"
            raise RunBlockedError(BlockReason.RECOVERY_AMBIGUOUS, problem)


def _writable(child: ChildContract) -> set[str]:
    code = allowed_changes(
        WriteStep.IMPLEMENTATION, child.comparison.promoted_path, child.contract
    )
    return {*child.test_files, *code.paths}
