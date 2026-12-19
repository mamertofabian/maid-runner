"""Resolve declarations independently of producer execution and presentation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from ._file_discovery import is_test_file
from .chain import _resolve_artifact_replacements
from .obligation_evidence import expected_obligations, reconcile_obligations
from .result import VerificationResult
from .runtime_evidence import _content_digest
from .types import ArtifactKind, Manifest
from .verification_obligation import VerificationObligation, order_obligations
from .verify_profiles import resolve_verify_profile

_STAGE_KINDS = {
    "structural": ("schema", "implementation"),
    "behavioral": ("behavioral", "tests"),
}
_RULES = {"runtime": "coverage", "knockout": "knockout", "property": "property"}
_PRODUCERS = {"runtime": "artifact_coverage", "knockout": "knockout"}
_CALLABLES = (ArtifactKind.FUNCTION, ArtifactKind.METHOD)


@dataclass(frozen=True)
class VerificationRequirement:
    obligation: VerificationObligation
    origins: tuple[str, ...]


def _explicit_stages(args):
    flags = {
        "artifact_coverage": ("artifact_coverage",),
        "knockout": ("knockout",),
        "plan_lock": ("require_plan_lock", "require_red_evidence"),
    }
    return tuple(
        stage
        for stage, options in flags.items()
        if any(getattr(args, option + "_explicit", False) for option in options)
        or (stage == "artifact_coverage" and getattr(args, "strict_preview", False))
    )


def _has_policy(manifest):
    return bool(
        manifest.verification_require
        or any(
            a.verification_require for f in manifest.all_file_specs for a in f.artifacts
        )
    )


def _filter_files(manifest, keep):
    def filter_specs(specs):
        return tuple(
            replace(
                f,
                path=Path(f.path).as_posix(),
                artifacts=tuple(a for a in f.artifacts if keep(f, a)),
            )
            for f in specs
        )

    return replace(
        manifest,
        files_create=filter_specs(manifest.files_create),
        files_edit=filter_specs(manifest.files_edit),
        files_snapshot=filter_specs(manifest.files_snapshot),
    )


def _effective(active):
    retired, _ = _resolve_artifact_replacements(active)
    return [
        _filter_files(m, lambda f, a: (m.slug, f.path, a.contract_key()) not in retired)
        for m in active
    ]


def _production(spec, art):
    return (
        spec.status == "present"
        and not is_test_file(spec.path)
        and art.kind in _CALLABLES
    )


def _unsupported(row):
    return replace(
        row,
        status="unsupported",
        source="plan",
        diagnostic="No supported evidence producer or eligible target",
    )


def resolve_verification_requirements(
    manifest: Manifest,
    stages: tuple[str, ...],
    profile: str | None,
    explicit_stages: tuple[str, ...],
    in_test_scope: bool,
) -> tuple[VerificationRequirement, ...]:
    """Union profile stages and declaration origins without promoting aggregate evidence."""
    manifest = _filter_files(manifest, lambda f, a: True)
    defaults = resolve_verify_profile(profile).defaults if profile else {}
    owners = defaultdict(set)
    artifacts = defaultdict(set)
    root = f"manifest:{manifest.source_path}"
    for stage in stages:
        if defaults.get({"plan_lock": "require_plan_lock"}.get(stage, stage)):
            owners[stage].add(f"profile:{profile}")
        if stage in explicit_stages:
            owners[stage].add(f"option:{stage}")
        if not owners[stage]:
            owners[stage].add(f"default:{stage}")
    for kind in manifest.verification_require:
        for stage in _STAGE_KINDS.get(kind, ()):
            owners[stage].add(root)
    eligible = 0
    extras = []
    for spec in manifest.all_file_specs:
        for art in spec.artifacts:
            production = _production(spec, art)
            eligible += int(production)
            identity = (spec.path, art.kind.value, art.qualified_name, art.signature)
            local = f"artifact:{spec.path}:{art.contract_key()}"
            for kind in art.verification_require:
                for stage in _STAGE_KINDS.get(kind, ()):
                    owners[stage].add(local)
            for kind, rule in _RULES.items():
                origins = artifacts[(*identity, rule)]
                if production and kind in manifest.verification_require:
                    origins.add(root)
                if kind in art.verification_require:
                    origins.add(local)
                if origins and (not production or kind == "property"):
                    extras.append(
                        _unsupported(
                            VerificationObligation(
                                manifest_path=manifest.source_path,
                                scope="artifact",
                                rule=rule,
                                file_path=spec.path,
                                artifact_kind=art.kind.value,
                                qualified_name=art.qualified_name,
                                signature=art.signature,
                                requirement=kind + " " + art.qualified_name,
                                required=True,
                                evidence_kind=kind,
                            )
                        )
                    )
    if not eligible:
        for kind in manifest.verification_require:
            if kind in _RULES:
                extras.append(
                    _unsupported(
                        VerificationObligation(
                            manifest_path=manifest.source_path,
                            scope="manifest",
                            rule=_RULES[kind],
                            requirement=kind + " target",
                            required=True,
                            evidence_kind=kind,
                        )
                    )
                )
    # Command observations are advisory and have their own inspection path.
    # Plan on a copy so the execution adapter retains the exact original argv.
    production = replace(
        _filter_files(manifest, _production), validate_commands=(), acceptance=None
    )
    planned = expected_obligations(
        production, tuple(owners) or ("schema",), in_test_scope
    )
    rows = []
    for row in (*planned, *extras):
        if row.scope == "stage" and row.rule not in owners:
            continue
        if row.scope == "stage":
            origins = owners[row.rule]
        elif row.scope == "manifest":
            origins = {root}
        else:
            origins = artifacts[
                (
                    row.file_path,
                    row.artifact_kind,
                    row.qualified_name,
                    row.signature,
                    row.rule,
                )
            ]
            if origins and row.status != "unsupported":
                row = replace(
                    row, required=True, status="pending", source=None, diagnostic=None
                )
                if not row.file_path.endswith(".py"):
                    row = _unsupported(row)
        if not in_test_scope:
            row = replace(
                row,
                required=False,
                status="skipped",
                source="plan",
                diagnostic="Outside test selection",
            )
        rows.append(VerificationRequirement(row, tuple(sorted(origins))))
    ordered = order_obligations(tuple(r.obligation for r in rows))
    by_id = {r.obligation.obligation_id: r for r in rows}
    return tuple(by_id[o.obligation_id] for o in ordered)


def _records(rows):
    """Expose only stable policy data, excluding argv and captured output."""
    return [
        dict(
            obligation_id=r.obligation.obligation_id,
            manifest=r.obligation.manifest_path,
            scope=r.obligation.scope,
            rule=r.obligation.rule,
            file_path=r.obligation.file_path,
            qualified_name=r.obligation.qualified_name,
            signature=r.obligation.signature,
            required=r.obligation.required,
            status=r.obligation.status,
            diagnostic=r.obligation.diagnostic,
            origins=list(r.origins),
        )
        for r in rows
    ]


class _RequirementRun:
    """Per-run producer selection and results keyed by owning manifest."""

    def __init__(self, root, manifests, profile, explicit, enabled):
        self.root = root.resolve()
        self.manifests = manifests
        self.profile = profile
        self.explicit = explicit
        self.enabled = enabled
        self.plans = {}
        self.targets = defaultdict(dict)
        self.coverage = {}
        self.knockout = {}
        self.before = None

    def prepare(self, paths):
        wanted = None if paths is None else {Path(p).resolve() for p in paths}
        for m in self.manifests:
            path = Path(m.source_path).resolve()
            selected = wanted is None or path in wanted
            local = replace(m, source_path=path.relative_to(self.root).as_posix())
            rows = resolve_verification_requirements(
                local, self.enabled, self.profile, self.explicit, selected
            )
            self.plans[m.source_path] = (local, rows)
            for kind, stage in _PRODUCERS.items():
                keys = {
                    (
                        r.obligation.file_path,
                        r.obligation.artifact_kind,
                        r.obligation.qualified_name,
                        r.obligation.signature,
                    )
                    for r in rows
                    if r.obligation.evidence_kind == kind
                    and r.obligation.required
                    and r.obligation.status == "pending"
                }
                if keys and stage not in self.enabled:
                    self.targets[stage][m.source_path] = _filter_files(
                        m,
                        lambda f, a: (
                            f.path,
                            a.kind.value,
                            a.qualified_name,
                            a.signature,
                        )
                        in keys,
                    )
        if self.plans:
            self.before = self._freshness()

    def _freshness(self):
        try:
            return _content_digest(self.root)
        except OSError:
            return None

    def finish(self, result: VerificationResult) -> VerificationResult:
        if not self.plans:
            return result
        current = self.before is not None and self.before == self._freshness()
        expected = []
        observed = []
        origins = tuple(
            ()
            for stage in result.stages
            if stage.name == "tests" and stage._tests
            for _ in stage._tests.results
        )
        for path, (manifest, rows) in self.plans.items():
            expected.extend(rows)
            mapped = reconcile_obligations(
                tuple(r.obligation for r in rows),
                manifest,
                result,
                self.coverage.get(path),
                self.knockout.get(path),
                current,
                current,
                origins,
            )
            observed.extend(
                replace(r, obligation=o) for r, o in zip(rows, mapped, strict=True)
            )

        def ordered(items):
            return tuple(sorted(items, key=lambda r: r.obligation.obligation_id))

        return replace(
            result,
            expected_requirements=ordered(expected),
            requirements=ordered(observed),
        )
