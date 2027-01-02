"""Immutable source and resolution inputs, independent of semantic endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata

from .contract_changes import (
    _digest,
    _ERRORS,
    _fail_read,
    _git,
    _historical,
    _MAX_SNAPSHOT_BYTES,
    _safe,
)
from .runtime_evidence import _excluded_content_path

_LIMIT = 10000
_SOURCE = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".svelte")


@dataclass(frozen=True)
class TypeScriptImpactSnapshot:
    commit: str | None
    files: tuple[tuple[str, bytes], ...] = field(repr=False)
    source_paths: tuple[str, ...] = field(repr=False)
    digest: str | None
    widening_reasons: tuple[str, ...]


def _excluded(path):
    return (
        _excluded_content_path(path)
        or path.as_posix()
        in {
            ".maid/active-manifest",
            ".maid/outcomes.json",
            ".maid/outcomes-digest.json",
            ".maid/outcomes-enrichment-prompt.json",
            ".maid/run-review-request.json",
            ".maid/run-review.json",
            ".maid/serve.sock",
            ".maid/serve.pid",
            ".maid/last-failure-packet.json",
            ".maid/legacy-grandfathered.lock",
        }
        or (path.parts[:2] == (".maid", "run-reviews") and path.suffix == ".json")
        or (
            path.parts[:2] == (".maid", "plan-locks")
            and path.name.endswith(".lock.json")
        )
    )


def _vitest_file(name):
    return bool(re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", name))


def _check_discovery(path):
    # These MAID exclusions are still visible to TypeScript's default glob.
    if "node_modules" in path.parts or ".git" in path.parts:
        return
    if _excluded_content_path(path) and _vitest_file(path.name):
        raise ValueError("Excluded test input")
    if {"venv", "__pycache__"}.intersection(path.parts):
        raise ValueError("Untracked compiler discovery boundary")


def _selected(name):
    path = Path(name)
    _check_discovery(path)
    if _excluded(path) or name.endswith(
        (
            ".manifest.yaml",
            ".manifest.yml",
            ".manifest.json",
            ".epic.yaml",
            ".md",
            ".rst",
        )
    ):
        return False
    # Keep unfamiliar inputs visible to the resolver. Silence is not proof
    # that a project has no additional sources or loader configuration.
    return True


def _check_names(entries):
    files = {name for name, _ in entries}
    spellings = {}
    total = 0
    for name, raw in entries:
        if (
            not name.isprintable()
            or _safe(name) != name
            or not _selected(name)
            or type(raw) is not bytes
        ):
            raise ValueError("Invalid snapshot entry")
        total += len(raw)
        if total > _MAX_SNAPSHOT_BYTES:
            raise ValueError("Snapshot size limit")
        for path in (Path(name), *Path(name).parents):
            part = path.as_posix()
            if part != name and part in files:
                raise ValueError("Conflicting path kinds")
            canonical = unicodedata.normalize("NFC", part).casefold()
            if spellings.setdefault(canonical, part) != part:
                raise ValueError("Ambiguous snapshot spelling")


def _worktree(root):
    # Even a deinitialized gitlink has a relationship to another tree.
    # Only consult the index for those boundaries, never for file content.
    git = root / ".git"
    if git.exists() or git.is_symlink():
        if git.is_symlink():
            raise ValueError("Linked repository")
        for entry in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
            if entry.startswith(b"160000 "):
                raise ValueError("Unsupported submodule")
    result = {}
    remaining = _MAX_SNAPSHOT_BYTES
    hidden = 0
    for parent, dirs, names in os.walk(root, onerror=_fail_read):
        here = Path(parent)
        for name in dirs + names:
            path = here / name
            rel = path.relative_to(root)
            if name == ".git" and here != root:
                raise ValueError("Nested checkout")
            _check_discovery(rel)
            if _excluded_content_path(rel):
                # Only these two directories are excluded by Vitest itself.
                # Inspect names (never contents) under other hidden roots.
                if name in (".git", "node_modules"):
                    if name in dirs:
                        dirs.remove(name)
                else:
                    hidden += 1
                    if hidden > _LIMIT or path.is_symlink():
                        raise ValueError("Uncertain test discovery")
                continue
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                if name not in dirs:
                    raise ValueError("Unstable directory")
                continue
            if rel.as_posix() == ".maid/serve.sock" and stat.S_ISSOCK(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unsupported input")
            key = rel.as_posix()
            if not _selected(key):
                continue
            if len(result) >= _LIMIT or info.st_size > remaining:
                raise ValueError("Source limit")
            with path.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise ValueError("Replaced input")
                content = stream.read(info.st_size + 1)
            if len(content) != info.st_size or path.resolve() != path:
                raise ValueError("Input drift")
            result[key] = content
            remaining -= len(content)
    return result


def _snapshot(root, commit, files):
    return _bound_snapshot(_digest(["ts-root-v1", str(root)]), commit, files)


def _bound_snapshot(identity, commit, files):
    if len(files) > _LIMIT:
        raise ValueError("Invalid inventory")
    _check_names(files)
    if tuple(sorted(dict(files).items())) != files:
        raise ValueError("Noncanonical inventory")
    sources = tuple(k for k, _ in files if k.lower().endswith(_SOURCE))
    digest = _digest(
        [
            "ts-snapshot-v1",
            identity,
            commit,
            [(name, hashlib.sha256(raw).hexdigest()) for name, raw in files],
        ]
    )
    return TypeScriptImpactSnapshot(commit, files, sources, identity + "." + digest, ())


def _validate_snapshot(snapshot):
    """Check internal consistency without reading a potentially different tree."""
    if type(snapshot) is not TypeScriptImpactSnapshot or not isinstance(
        snapshot.digest, str
    ):
        raise ValueError("Incomplete inventory")
    identity = snapshot.digest.partition(".")[0]
    if (
        not re.fullmatch("v1:[a-f0-9]{64}", identity)
        or (
            snapshot.commit is not None
            and not re.fullmatch("[a-f0-9]{40}(?:[a-f0-9]{24})?", snapshot.commit)
        )
        or _bound_snapshot(identity, snapshot.commit, snapshot.files) != snapshot
    ):
        raise ValueError("Mismatched inventory")


def read_typescript_impact_snapshot(
    project_root: Path, commit: str | None
) -> TypeScriptImpactSnapshot:
    """Collect one pinned tree or independently checked live bytes, never both."""
    try:
        root = project_root.resolve(strict=True)
        if not root.is_dir() or root != project_root.absolute():
            raise ValueError("Invalid project root")
        if commit is not None:
            if (
                not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit)
                or _git(root, "rev-parse", "--show-prefix").strip()
                or _git(root, "rev-parse", "--verify", commit + "^{commit}")
                .decode()
                .strip()
                != commit
            ):
                raise ValueError("Expected pinned project commit")
            blobs = _historical(
                root, commit, _selected, file_limit=_LIMIT, strict_modes=True
            )
        else:
            blobs = _worktree(root)
            if blobs != _worktree(root):
                raise ValueError("Unstable inventory")
        return _snapshot(root, commit, tuple(sorted(blobs.items())))
    except _ERRORS:
        return TypeScriptImpactSnapshot(
            (
                commit
                if isinstance(commit, str)
                and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit)
                else None
            ),
            (),
            (),
            None,
            ("incomplete-typescript-inventory",),
        )
