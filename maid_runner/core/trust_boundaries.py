"""Project author declarations without changing evidence or gate state."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath

from .obligation_evidence import expected_obligations
from .types import Assumption, Manifest
from .verification_obligation import VerificationObligation
from .verification_requirements import _effective, _has_policy


@dataclass(frozen=True)
class TrustBoundary:
    manifest_path: str
    assumption: Assumption
    manifest_wide: bool
    in_test_scope: bool
    artifact_keys: tuple[tuple[str, str], ...]
    obligation_ids: tuple[str, ...]


def _safe_path(path: str) -> bool:
    posix = PurePosixPath(path)
    return bool(
        posix.parts
        and path.strip()
        and not posix.is_absolute()
        and not PureWindowsPath(path).drive
        and ".." not in posix.parts
        and "\\" not in path
        and "\0" not in path
    )


def _projection_manifest(manifest):
    """Deduplicate reporting identities only. Preserve raw declarations and execution."""
    seen = set()

    def specs(files):
        for spec in files:
            if spec.is_absent or not _safe_path(spec.path):
                continue
            path = PurePosixPath(spec.path).as_posix()
            artifacts = []
            for art in spec.artifacts:
                key = (path, art.kind, art.qualified_name, art.signature)
                if (
                    key in seen
                    or not art.qualified_name.strip()
                    or (art.signature is not None and not art.signature.strip())
                ):
                    continue
                seen.add(key)
                artifacts.append(art)
            yield replace(spec, path=path, artifacts=tuple(artifacts))

    def commands(stream):
        # Some older declarations have empty argument vectors. They have no
        # inspection identity. Never pass this filtered copy to a test runner.
        return tuple(dict.fromkeys(argv for argv in stream if argv and argv[0].strip()))

    acceptance = manifest.acceptance
    if acceptance:
        acceptance = replace(acceptance, tests=commands(acceptance.tests))
    return replace(
        manifest,
        files_create=tuple(specs(manifest.files_create)),
        files_edit=tuple(specs(manifest.files_edit)),
        files_snapshot=tuple(specs(manifest.files_snapshot)),
        validate_commands=commands(manifest.validate_commands),
        acceptance=acceptance,
    )


def project_trust_boundaries(
    manifest: Manifest,
    effective_keys: tuple[tuple[str, str], ...],
    obligations: tuple[VerificationObligation, ...],
    in_test_scope: bool,
) -> tuple[TrustBoundary, ...]:
    """Join by full declaration identity. Replacement never creates wider scope."""
    active = {
        (PurePosixPath(path).as_posix(), key)
        for path, key in effective_keys
        if _safe_path(path)
    }
    by_target = defaultdict(set)
    for row in obligations:
        if row.manifest_path != manifest.source_path:
            raise ValueError("Obligation belongs to another manifest")
        if row.scope == "artifact":
            key = (row.file_path, row.artifact_kind, row.qualified_name, row.signature)
            by_target[key].add(row.obligation_id)

    referenced = set()
    targets = defaultdict(set)
    links = defaultdict(set)
    for spec in manifest.all_file_specs:
        path = PurePosixPath(spec.path).as_posix()
        for art in spec.artifacts:
            referenced.update(art.assumption_ids)
            key = (path, art.contract_key())
            if key not in active:
                continue
            matches = by_target.get(
                (path, art.kind.value, art.qualified_name, art.signature), ()
            )
            for ref in art.assumption_ids:
                targets[ref].add(key)
                links[ref].update(matches)

    result = []
    for item in sorted(manifest.assumptions, key=lambda a: a.id):
        wide = item.id not in referenced
        if not wide and not targets[item.id]:
            continue
        ids = {row.obligation_id for row in obligations} if wide else links[item.id]
        result.append(
            TrustBoundary(
                manifest.source_path,
                item,
                wide,
                in_test_scope,
                tuple(sorted(targets[item.id])),
                tuple(sorted(ids)),
            )
        )
    return tuple(result)


def _owners(active, root):
    if not any(m.assumptions for m in active):
        return {}
    owners = {}
    use_effective = any(_has_policy(m) for m in active)
    for raw, effective in zip(active, _effective(active), strict=True):
        if not raw.assumptions:
            continue
        source = Path(raw.source_path)
        if not source.is_relative_to(root.resolve()):
            continue
        path = source.relative_to(root.resolve()).as_posix()
        owners[path] = (
            replace(raw, source_path=path),
            replace(effective, source_path=path),
            use_effective,
        )
    return owners


def _project_owners(owners, selected, stages, requirements):
    results = []
    by_owner = defaultdict(list)
    for req in requirements:
        by_owner[req.obligation.manifest_path].append(req.obligation)
    for path, (raw, effective, use_effective) in sorted(owners.items()):
        effective = _projection_manifest(effective)
        keys = tuple(
            (spec.path, a.contract_key())
            for spec in effective.all_file_specs
            if not spec.is_absent
            for a in spec.artifacts
        )
        included = path in selected
        # A legal filesystem name need not be a legal obligation identity.
        # Keep declarations visible without fabricating links for that owner.
        rows = (
            expected_obligations(
                effective if use_effective else _projection_manifest(raw),
                stages,
                included,
            )
            if _safe_path(path)
            else ()
        )
        unique = {row.obligation_id: row for row in (*rows, *by_owner[path])}
        results.extend(
            project_trust_boundaries(raw, keys, tuple(unique.values()), included)
        )
    return tuple(results)


def _trust_report(boundaries):
    counts = dict(mocked=0, external=0, unverified=0)
    declarations = []
    for boundary in boundaries:
        item = boundary.assumption
        if boundary.in_test_scope:
            counts[item.evidence] += 1
        declarations.append(
            dict(
                manifest_path=boundary.manifest_path,
                id=item.id,
                dependency=item.dependency,
                guarantee=item.guarantee,
                evidence=item.evidence,
                manifest_wide=boundary.manifest_wide,
                in_test_scope=boundary.in_test_scope,
                artifact_keys=boundary.artifact_keys,
                obligation_ids=boundary.obligation_ids,
            )
        )
    return dict(counts=counts, declarations=declarations)
