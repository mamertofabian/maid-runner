"""Possible dependency links from declared files and Vitest selectors."""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
import re

from ._vitest_command_normalization import _normalize_vitest_command
from .contract_changes import _safe
from .types import Manifest
from .typescript_impact_snapshot import (
    TypeScriptImpactSnapshot,
    _validate_snapshot,
    _vitest_file,
)


def _check(ok):
    if not ok:
        raise ValueError("Unresolved TypeScript ownership")


def _targets(command, tests):
    parsed = _normalize_vitest_command(command)
    _check(parsed is not None)
    prefix, targets, options = parsed
    _check(prefix in (("vitest", "run"), ("npx", "vitest", "run")) and not options)
    for token in targets:
        _check(re.fullmatch(r"[a-zA-Z0-9_.@/+-]+", token))
        path = _safe(token).rstrip("/")
        _check(not (token.endswith("/") and path in tests))
        # Vitest compares filters as case-insensitive substrings of the
        # relative path. Include all matches, including nested duplicates.
        selector = path + ("/" if token.endswith("/") else "")
        matches = {test for test in tests if selector.lower() in test.lower()}
        _check(
            matches
            and any(test == path or test.startswith(path + "/") for test in matches)
        )
        yield from matches


def typescript_impact_owner_edges(
    snapshot: TypeScriptImpactSnapshot, manifests: tuple[Manifest, ...]
) -> tuple[tuple[str, str, str], ...]:
    """Map one effective manifest set to paths on its own inventory only."""
    try:
        _validate_snapshot(snapshot)
        sources = set(snapshot.source_paths)
        files = {name for name, _ in snapshot.files}
        _check(
            type(manifests) is tuple and all(isinstance(m, Manifest) for m in manifests)
        )
        _check(
            all(
                path.endswith(".ts") and not path.endswith((".svelte.ts", ".d.ts"))
                for path in sources
            )
        )
        _check(
            not any(
                PurePosixPath(path).name.startswith(
                    ("vitest.config.", "vite.config.", "vitest.workspace.")
                )
                for path in files
            )
        )
        tests = {p for p in sources if p.endswith((".test.ts", ".spec.ts"))}
        _check(all(p.isascii() for p in tests))
        _check({p for p in files if _vitest_file(p)} == tests)
        directories = defaultdict(set)
        for name in files:
            for parent in PurePosixPath(name).parents:
                directories[str(parent)].add(name)
        owners = set()
        edges = set()
        for manifest in manifests:
            owner = _safe(manifest.source_path)
            _check(
                owner == manifest.source_path
                and owner.endswith(
                    (".manifest.yaml", ".manifest.yml", ".manifest.json")
                )
                and owner not in owners
                and owner not in files
                and owner not in directories
            )
            owners.add(owner)
            for spec in manifest.all_file_specs:
                if spec.status == "absent" or not spec.artifacts:
                    continue
                path = _safe(spec.path)
                _check(spec.status == "present" and path in sources)
                edges.add((path, owner, "owner"))
                edges.add((owner, path, "provides"))
            for name in manifest.files_read:
                path = _safe(name) if name != "." else name
                paths = (path,) if path in files else directories.get(path, set())
                _check(paths)
                for child in paths:
                    _check(child in sources or child.endswith((".json", ".jsonc")))
                    edges.add((child, owner, "read"))
            # Acceptance metadata is a possible dependency only. No
            # command or execution permission is synthesized from an edge.
            acceptance = manifest.acceptance.tests if manifest.acceptance else ()
            for command in (*manifest.validate_commands, *acceptance):
                for test in _targets(command, tests):
                    edges.add((test, owner, "test"))
            _check(len(edges) <= 100000)
        return tuple(sorted(edges))
    except (ValueError, AttributeError, TypeError, IndexError, KeyError, OverflowError):
        raise ValueError("Unresolved TypeScript ownership") from None
