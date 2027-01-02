"""Read-only comparison of effective semantic declarations across Git snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath

from .chain import (
    ManifestChain,
    _discover_manifest_files,
    _resolve_artifact_replacements,
)
from .diff_scope import DiffScopeBaseline
from .semantic_contract import semantic_contract_digest
from .verification_requirements import _effective, _production


@dataclass(frozen=True)
class ContractEndpoint:
    owner: str
    file_path: str
    kind: str
    qualified_name: str
    signature: str | None
    digest: str


@dataclass(frozen=True)
class ContractChange:
    kind: str
    before: ContractEndpoint | None
    after: ContractEndpoint | None


@dataclass(frozen=True)
class ContractComparison:
    baseline_commit: str | None
    current_digest: str | None
    changes: tuple[ContractChange, ...]
    widening_reasons: tuple[str, ...]


_MAX_SNAPSHOT_BYTES = 128 * 1024 * 1024

_ERRORS = (
    ValueError,
    OSError,
    RuntimeError,
    subprocess.SubprocessError,
    KeyError,
    TypeError,
    OverflowError,
)


def _digest(data):
    return (
        "v1:"
        + hashlib.sha256(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


def _safe(name):
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or PureWindowsPath(name).drive
        or "\\" in name
        or ".." in path.parts
        or ".git" in path.parts
        or "\0" in name
    ):
        raise ValueError("Unsafe project path")
    return str(path)


def _git(root, *args, data=None):
    # Never consult an ambient repository or a project fsmonitor hook.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-c",
            "core.fsmonitor=false",
            "--literal-pathspecs",
            *args,
        ],
        cwd=root,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=30,
    ).stdout


def _resolve(root, baseline):
    if (
        not baseline
        or baseline.source not in ("since", "base-ref")
        or not baseline.commitish
        or baseline.commitish.startswith("-")
    ):
        raise ValueError("Explicit baseline required")
    if _git(root, "rev-parse", "--show-prefix").strip():
        raise ValueError("Expected repository root")
    commit = (
        _git(
            root,
            "rev-parse",
            "--verify",
            "--end-of-options",
            baseline.commitish + "^{commit}",
        )
        .decode()
        .strip()
    )
    if baseline.source == "base-ref":
        (commit,) = _git(root, "merge-base", "--all", commit, "HEAD").decode().split()
    return commit


def _historical(
    root, commit, select, folder=None, *, file_limit=None, strict_modes=False
):
    """Use immutable blob IDs. No checkout, smudge filters or working-tree imports."""
    tree = _git(
        root,
        "ls-tree",
        "-rtz" if strict_modes else "-rz",
        commit,
        *(() if folder is None else ("--", folder)),
    )
    entries = []
    seen = set()
    for row in tree.split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        name = _safe(raw.decode())
        mode, kind, oid = meta.split()
        if strict_modes:
            if name.encode() != raw or name in seen:
                raise ValueError("Ambiguous tree entry")
            seen.add(name)
            if (mode, kind) == (b"040000", b"tree"):
                continue
        selected = select(name)
        if (strict_modes or selected) and (
            mode not in (b"100644", b"100755") or kind != b"blob"
        ):
            raise ValueError("Unsupported Git entry")
        if not selected:
            continue
        if file_limit is not None and len(entries) >= file_limit:
            raise ValueError("Snapshot file limit")
        entries.append((name, oid))
    if not entries:
        return {}
    request = b"".join(oid + b"\n" for _, oid in entries)
    sizes = _git(
        root, "cat-file", "--batch-check=%(objectsize)", data=request
    ).splitlines()
    if sum(map(int, sizes)) > _MAX_SNAPSHOT_BYTES:
        raise ValueError("Snapshot too large")
    payload = _git(root, "cat-file", "--batch", data=request)
    result = {}
    cursor = 0
    for (name, oid), size in zip(entries, sizes, strict=True):
        end = payload.index(b"\n", cursor)
        if payload[cursor:end] != oid + b" blob " + size:
            raise ValueError("Blob mismatch")
        cursor = end + 1 + int(size)
        result[name] = payload[end + 1 : cursor]
        if payload[cursor : cursor + 1] != b"\n":
            raise ValueError("Truncated snapshot")
        cursor += 1
    return result


def _manifest_blobs(root, folder, commit=None):
    if commit:

        def selected(name):
            parts = Path(name).relative_to(folder).parts
            return name.endswith(
                (".manifest.yaml", ".manifest.yml", ".manifest.json")
            ) and not {"drafts", "v1-archive"}.intersection(parts[:-1])

        return _historical(root, commit, selected, folder)
    directory = root / folder
    if directory.resolve() != directory or not directory.is_dir():
        raise ValueError("Unsafe manifest directory")
    result = {}
    for parent, dirs, _ in os.walk(directory, onerror=_fail_read):
        if any((Path(parent) / d).is_symlink() for d in dirs):
            raise ValueError("Linked manifest directory")
    for path in _discover_manifest_files(directory):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unsafe manifest")
        result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def _fail_read(error):
    raise error


def _identity(root, folder, blobs):
    return _digest(
        [
            str(root),
            folder,
            sorted((k, hashlib.sha256(v).hexdigest()) for k, v in blobs.items()),
        ]
    )


def _materialize(directory, blobs):
    for name, content in blobs.items():
        target = directory / _safe(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(content)


def _active(folder, blobs):
    # Comparison and tracing independently read each snapshot. Reuse parsing
    # only for exactly equal paths and bytes, never Git refs or filesystem stats.
    if sum(map(len, blobs.values())) > _MAX_SNAPSHOT_BYTES:
        return _load_active(folder, blobs)
    return _cached_active(folder, tuple(sorted(blobs.items())))


@lru_cache(maxsize=2)
def _cached_active(folder, entries):
    return _load_active(folder, dict(entries))


def _load_active(folder, blobs):
    # The normal loader resolves supersession relative to each snapshot.
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / folder).mkdir(parents=True)
        _materialize(directory, blobs)
        chain = ManifestChain(directory / folder, directory)
        if (
            chain.load_errors
            or chain.validate_supersession_integrity()
            or _resolve_artifact_replacements(chain.active_manifests())[1]
        ):
            raise ValueError("Incomplete contract inventory")
        manifests = _effective(chain.active_manifests())
        return tuple(
            replace(
                m, source_path=Path(m.source_path).relative_to(directory).as_posix()
            )
            for m in manifests
        )


def _endpoints(manifests):
    rows = {}
    for m in manifests:
        assumptions = {a.id: asdict(a) for a in m.assumptions}
        for f in m.all_file_specs:
            for a in f.artifacts:
                if not _production(f, a) or not (
                    a.contract
                    or a.verification_require
                    or m.verification_require
                    or assumptions
                    or a.assumption_ids
                ):
                    continue
                key = (
                    m.source_path,
                    _safe(f.path),
                    a.kind.value,
                    a.qualified_name,
                    a.signature or "",
                )
                if key in rows:
                    raise ValueError("Ambiguous semantic owner")
                payload = [
                    key,
                    [asdict(arg) for arg in a.args],
                    a.returns,
                    a.is_async,
                    a.type_parameters,
                    sorted(set(a.raises)),
                    sorted(m.verification_require),
                    sorted(a.verification_require),
                    assumptions,
                    sorted(a.assumption_ids),
                    semantic_contract_digest(a) if a.contract else None,
                ]
                rows[key] = ContractEndpoint(*key[:-1], a.signature, _digest(payload))
    return rows


def compare_semantic_contracts(
    project_root: Path, manifest_dir: str, baseline: DiffScopeBaseline | None
) -> ContractComparison:
    """Return sorted changes or an explicit instruction to widen verification."""
    commit = current = None
    changes = []
    reason = "baseline-unavailable"
    try:
        root = project_root.resolve(strict=True)
        folder = _safe(manifest_dir)
        commit = _resolve(root, baseline)
        reason = "incomplete-contract-inventory"
        live = _manifest_blobs(root, folder)
        current = _identity(root, folder, live)
        prior = _manifest_blobs(root, folder, commit)
        old = _endpoints(_active(folder, prior))
        # Equality avoids the second inventory only after validating ownership.
        if prior != live:
            new = _endpoints(_active(folder, live))
            changes.extend(_endpoint_changes(old, new))
        reason = "contract-input-drift"
        if live == _manifest_blobs(root, folder):
            return ContractComparison(commit, current, tuple(changes), ())
    except _ERRORS:
        pass
    return ContractComparison(commit, current, tuple(changes), (reason,))


def _endpoint_changes(old, new):
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        if before != after:
            kind = "added" if not before else "removed" if not after else "modified"
            yield ContractChange(kind, before, after)
