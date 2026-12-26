"""Resolve declarations independently of producer execution and presentation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from ._file_discovery import is_test_file
from .chain import _resolve_artifact_replacements
from .obligation_evidence import expected_obligations, reconcile_obligations
from .result import VerificationResult, SemanticCheck
from .generated_evidence import GeneratedEvidence, run_generated_check
from .semantic_reconciliation import _method_and_domains, validate_semantic_check
from .typescript_contract import (
    prepare_typescript_contract,
    prepare_typescript_transition,
)
from .semantic_backend import resolve_semantic_backend
from .semantic_contract import semantic_contract_digest
from .semantic_execution import run_exhaustive_check, _source_digest
from .transition_contract import PreparedTransition, prepare_transition, _rule_ids
from .transition_execution import run_transition_check
from .semantic_expressions import PreparedSemanticContract, prepare_semantic_contract
from ._test_command_execution import _test_command_environment
from maid_runner.__version__ import __version__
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
            a.contract is not None or a.verification_require
            for f in manifest.all_file_specs
            for a in f.artifacts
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
    artifacts: dict[tuple, set[str]] = defaultdict(set)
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
    unsupported = set()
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
                if kind in art.verification_require or (
                    kind == "property" and art.contract is not None
                ):
                    origins.add(local)
                if origins and (
                    not production
                    or resolve_semantic_backend(spec.path, art, kind) is None
                ):
                    unsupported.add((*identity, rule))
                if kind == "property" and art.contract is not None:
                    origins.add(f"contract:{spec.path}:{art.contract_key()}")

                    for rule_id in _rule_ids(art.contract):
                        extras.append(
                            VerificationObligation(
                                manifest_path=manifest.source_path,
                                scope="artifact",
                                rule="property",
                                file_path=spec.path,
                                artifact_kind=art.kind.value,
                                qualified_name=art.qualified_name,
                                signature=art.signature,
                                property_id=rule_id,
                                requirement=f"{art.qualified_name} ensures {rule_id}",
                                required=True,
                                evidence_kind="property",
                            )
                        )
                elif origins and (not production or kind == "property"):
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
            key = (
                row.file_path,
                row.artifact_kind,
                row.qualified_name,
                row.signature,
                row.rule,
            )
            origins = artifacts[key]
            if origins and row.status != "unsupported":
                row = replace(
                    row, required=True, status="pending", source=None, diagnostic=None
                )
                if key in unsupported:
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
            **(
                {"property_id": r.obligation.property_id}
                if r.obligation.property_id
                else {}
            ),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class _SemanticTarget:
    owner: str
    path: str
    plan: PreparedSemanticContract | PreparedTransition
    obligations: tuple[VerificationObligation, ...]

    def check(self, evidence):
        method, domains = _method_and_domains(self.plan)
        return SemanticCheck(
            self.owner,
            self.plan.artifact.name,
            method,
            domains,
            tuple(o.obligation_id for o in self.obligations),
            evidence,
        )

    def validate(self, check, source_digest):
        validate_semantic_check(
            self.owner, self.path, self.plan, self.obligations, source_digest, check
        )


def _bind_plan(path, art):
    if path.endswith(".ts"):
        if art.contract.state:
            return prepare_typescript_transition(path, art)
        return prepare_typescript_contract(path, art)
    if art.contract.state:
        return prepare_transition(art)
    return prepare_semantic_contract(art)


def _semantic_targets(manifests, requirements):
    """Bind declarations to the exact planned owner and ID, including shared files."""
    index = defaultdict(list)
    for r in requirements:
        row = r.obligation
        if (
            row.property_id
            and row.required
            and not (row.status == "unsupported" and row.source == "plan")
        ):
            index[
                row.manifest_path, row.file_path, row.qualified_name, row.signature
            ].append(row)
    for m in manifests:
        for spec in m.all_file_specs:
            path = Path(spec.path).as_posix()
            for art in spec.artifacts:
                if art.contract is None:
                    continue
                rows = index.get((m.source_path, path, art.name, art.signature))
                if not rows:
                    continue
                yield _SemanticTarget(
                    m.source_path,
                    path,
                    _bind_plan(path, art),
                    tuple(sorted(rows, key=lambda row: row.property_id)),
                )


def _property_status(evidence, prop):
    if evidence.status == "unsupported":
        return "unsupported", "Backend unavailable"
    if evidence.diagnostic == "stale":
        return "inconclusive", "Incomplete or ambiguous evidence"
    if isinstance(evidence, GeneratedEvidence):
        return prop.status, {
            "failed": "Check failed",
            "inconclusive": "Incomplete or ambiguous evidence",
        }.get(prop.status)
    if prop.violations:
        return "failed", "Check failed"
    if not evidence.complete or not evidence.eligible:
        return "inconclusive", "Incomplete or ambiguous evidence"
    return "satisfied", None


def _target_digests(root, paths):
    # Git's content digest intentionally skips ignored files. Explicit inputs
    # are still part of a semantic proof, regardless of ignore configuration.
    digests = {}
    for name in paths:
        path = root / name
        if not path.is_file() or not path.resolve().is_relative_to(root):
            return None
        digests[name] = _source_digest(path.read_bytes())
    return digests


def _observe_semantics(result, targets, root, current, fail_fast, baseline):
    """Evaluate selected contracts only after their ordinary prerequisites."""
    required = {"schema", "behavioral", "implementation", "plan_lock"}
    if (
        not targets
        or not any(s.name == "tests" for s in result.stages)
        or any(
            (not s.success or s.skip_reason is not None)
            and (s.name in required or (fail_fast and not s.success))
            for s in result.stages
        )
    ):
        return result
    checks = []
    observations = {}
    cache = {}
    consistent = True
    for target in targets:
        if not current():
            consistent = False
            break
        try:
            if target.path.endswith(".ts"):
                from .typescript_evidence import (
                    TypeScriptEvidence,
                    run_typescript_check,
                )

                from .typescript_generation import (
                    TypeScriptGeneratedEvidence,
                    run_typescript_generated_check,
                )

                from .typescript_transition_evidence import (
                    TypeScriptTransitionEvidence,
                    run_typescript_transition_check,
                )

                if isinstance(target.plan, PreparedTransition):
                    producer = run_typescript_transition_check
                elif target.plan.artifact.contract.strategy == "generated":
                    producer = run_typescript_generated_check
                else:
                    producer = run_typescript_check
                from .typescript_counterexamples import _observe_target

                with _observe_target(root, target):
                    evidence = producer(root, target.path, target.plan, 30.0, 65536)
                # The runner may reject an oversized input before reading it.
                # Only attribute that non-execution to the already hashed source.
                if (
                    type(evidence)
                    in (
                        TypeScriptEvidence,
                        TypeScriptGeneratedEvidence,
                        TypeScriptTransitionEvidence,
                    )
                    and evidence.status == "unsupported"
                    and evidence.execution_digest is None
                    and evidence.source_digest == "unavailable"
                    and (root / target.path).stat().st_size > 65536
                ):
                    evidence = replace(evidence, source_digest=baseline[target.path])
            else:
                key = (
                    target.path,
                    target.plan.artifact.name,
                    semantic_contract_digest(target.plan.artifact),
                )
                if key not in cache:
                    backend = (
                        run_transition_check
                        if isinstance(target.plan, PreparedTransition)
                        else (
                            run_generated_check
                            if target.plan.artifact.contract.strategy == "generated"
                            else run_exhaustive_check
                        )
                    )
                    cache[key] = backend(root, target.path, target.plan, 30.0, 65536)
                evidence = cache[key]
        except (OSError, ValueError):
            consistent = False
            break
        check = target.check(evidence)
        try:
            target.validate(check, baseline[target.path])
        except ValueError:
            consistent = False
            break
        if (
            isinstance(target.plan, PreparedTransition)
            and not target.path.endswith(".ts")
            and evidence.violating
        ):
            from .counterexamples import _may_disclose

            if not _may_disclose(root, target):
                evidence = replace(
                    evidence,
                    diagnostic="redacted-not-approved",
                    properties=tuple(
                        replace(p, first_failure=None) for p in evidence.properties
                    ),
                )
                check = replace(check, evidence=evidence)
        checks.append(check)
        if fail_fast and evidence.status != "satisfied":
            break
    fresh = consistent and current()
    for target, check in zip(targets, checks):
        if target.path.endswith(".ts") and check.evidence.execution_digest is not None:
            from .typescript_freshness import _execution_matches

            if not _execution_matches(root, target.path, target.plan, check.evidence):
                fresh = False
                break
    for i, check in enumerate(checks):
        evidence = check.evidence
        if not fresh:
            if targets[i].path.endswith(".ts") and isinstance(
                evidence, GeneratedEvidence
            ):
                from .typescript_generation import _empty_ts

                evidence = _empty_ts(
                    targets[i].plan, targets[i].path, evidence.source_digest, "stale"
                )
            elif targets[i].path.endswith(".ts") and isinstance(
                targets[i].plan, PreparedTransition
            ):
                from .typescript_transition_evidence import (
                    _public as publish_transition,
                )
                from .transition_execution import _empty as empty_transition

                target = targets[i]
                evidence = publish_transition(
                    target.plan,
                    empty_transition(
                        target.plan, target.path, evidence.source_digest, "stale"
                    ),
                )
            elif targets[i].path.endswith(".ts"):
                from .typescript_evidence import _public
                from .semantic_execution import _empty

                evidence = _public(
                    targets[i].plan,
                    _empty(
                        targets[i].plan,
                        targets[i].path,
                        evidence.source_digest,
                        "stale",
                    ),
                )
            elif isinstance(evidence, GeneratedEvidence):
                from .generated_evidence import _empty_generated

                evidence = _empty_generated(
                    targets[i].plan, evidence.file_path, evidence.source_digest, "stale"
                )
            else:
                evidence = replace(
                    evidence, status="inconclusive", complete=False, diagnostic="stale"
                )
            checks[i] = replace(check, evidence=evidence)
        for oid, prop in zip(check.obligation_ids, evidence.properties, strict=True):
            observations[oid] = _property_status(evidence, prop)

    def update(r):
        row = r.obligation
        if row.property_id is None or not row.required:
            return r
        if fresh and row.obligation_id not in observations:
            return r
        status, reason = observations.get(
            row.obligation_id, ("inconclusive", "Incomplete or ambiguous evidence")
        )
        return replace(
            r,
            obligation=replace(
                row, status=status, diagnostic=reason, source="property"
            ),
        )

    return replace(
        result,
        requirements=tuple(map(update, result.requirements)),
        semantic_checks=tuple(checks),
    )


def _withhold_typescript_output(result, plans):
    """Protect test streams before verify, summaries and packets diverge."""
    owners = {
        manifest.slug: manifest.validate_commands
        for manifest, rows in plans
        if any(
            row.obligation.property_id and row.obligation.file_path.endswith(".ts")
            for row in rows
        )
    }
    if not owners:
        return result

    from ._pytest_command_normalization import _looks_like_pytest_invocation
    from ._vitest_command_normalization import _normalize_vitest_command

    commands = {command for group in owners.values() for command in group}
    vitest_only = all(_normalize_vitest_command(c) for c in commands)

    def filtered(run):
        # Separate JS commands can import the same export. A different
        # manifest slug alone does not make its diagnostics independent.
        if (
            run.manifest_slug not in owners
            and run.command not in commands
            and _looks_like_pytest_invocation(run.command)
            and (run.manifest_slug != "batch" or vitest_only)
        ):
            return run
        return replace(
            run,
            stdout="",
            stderr="" if run.success else "TypeScript contract test output withheld",
        )

    stages = []
    for stage in result.stages:
        if stage.name == "tests" and stage._tests:
            tests = stage._tests
            stage = replace(
                stage,
                _tests=replace(tests, results=[filtered(r) for r in tests.results]),
            )
        stages.append(stage)
    return replace(result, stages=tuple(stages))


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
            self.semantic_targets = tuple(
                _semantic_targets(
                    (m for m, _ in self.plans.values()),
                    (r for _, rows in self.plans.values() for r in rows),
                )
            )
            self.semantic_inputs = {
                name for t in self.semantic_targets for name in (t.path, t.owner)
            }
            self.before = self._freshness()

    def _freshness(self):
        try:
            inputs = _target_digests(self.root, self.semantic_inputs)
            if inputs is None:
                return None
            tools = {}
            for target in self.semantic_targets:
                if target.path.endswith(".ts"):
                    from .typescript_freshness import _current_inputs

                    tools[target.path, target.owner, target.plan.artifact.name] = (
                        _current_inputs(self.root, target.path, target.plan)
                    )
            return (
                inputs,
                tools,
                _content_digest(self.root),
                __version__,
                _test_command_environment(),
            )
        except (OSError, RuntimeError, ValueError):
            return None

    def finish(self, result: VerificationResult, fail_fast: bool) -> VerificationResult:
        if not self.plans:
            return result

        def fresh():
            return self.before is not None and self.before == self._freshness()

        result = _withhold_typescript_output(result, self.plans.values())
        current = fresh()
        expected = []
        observed: list[VerificationRequirement] = []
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

        projected = replace(
            result,
            expected_requirements=ordered(expected),
            requirements=ordered(observed),
        )

        return _observe_semantics(
            projected,
            self.semantic_targets,
            self.root,
            fresh,
            fail_fast,
            self.before[0] if self.before else {},
        )
