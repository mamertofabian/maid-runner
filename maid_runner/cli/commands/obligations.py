"""Read-only projection of verification evidence for a selected manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from dataclasses import asdict, replace

from maid_runner.__version__ import __version__
from maid_runner.core.chain import ManifestChain
from maid_runner.core.obligation_evidence import (
    expected_obligations,
    reconcile_obligations,
)
from maid_runner.core.runtime_evidence import _excluded_content_path
from maid_runner.core.test_runner import _resolve_command, _is_uv_project
from maid_runner.core._test_command_execution import _test_command_environment
from maid_runner.core._test_command_batching import (
    _batch_group_key,
    _normalize_batchable_test_command,
)
from maid_runner.core.verify_summary import build_verify_summary
from maid_runner.core.trust_boundaries import _projection_manifest
from maid_runner.core.trust_boundaries import _owners, _project_owners, _trust_report
from maid_runner.core.verification_requirements import (
    _effective,
    _explicit_stages,
    _has_policy,
    _records,
    resolve_verification_requirements,
)
from maid_runner.core.verification_obligation import order_obligations
from ._format import _format_obligations, _semantic_data

_STATUSES = ("pending", "satisfied", "failed", "skipped", "unsupported", "inconclusive")
_OPTIONAL = (
    "artifact_coverage",
    "knockout",
    "plan_lock",
    "worktree_scope",
    "changed_scope",
    "delivery_attestation",
)


def _invalid(args):
    message = "Invalid obligation selection or report. Check the manifest, options and report freshness."
    print(json.dumps({"error": message}) if args.json else message)
    return 2


def _select(directory, target):
    root = Path.cwd()
    folder = Path(directory).resolve(strict=True)
    folder.relative_to(root)
    path = Path(target).resolve(strict=True)
    path.relative_to(folder)
    active = ManifestChain(folder, root).active_manifests()
    owners = _owners(active, root)
    active = _effective(active) if any(_has_policy(m) for m in active) else active
    matches = [m for m in active if Path(m.source_path).resolve() == path]
    if len(matches) != 1 or sum(m.slug == matches[0].slug for m in active) != 1:
        raise ValueError("Expected one active manifest")
    selected = replace(matches[0], source_path=path.relative_to(root).as_posix())
    # A repository stage can depend on any active command. Include even
    # excluded commands conservatively so replay needs no Git task query.
    commands = tuple(cmd for m in active for cmd in m.validate_commands)
    policies = tuple(
        replace(m, source_path=Path(m.source_path).relative_to(root).as_posix())
        for m in active
        if _has_policy(m)
    )
    return selected, commands, policies, owners


def _options(args):
    return dict(
        artifact_coverage=bool(
            getattr(args, "artifact_coverage", False)
            or getattr(args, "strict_preview", False)
        ),
        knockout=bool(getattr(args, "knockout", False)),
        plan_lock=bool(
            getattr(args, "require_plan_lock", False)
            or getattr(args, "require_red_evidence", False)
        ),
        worktree_scope=bool(getattr(args, "worktree_scope", False)),
        changed_scope=getattr(args, "changed_scope", True),
        delivery_attestation=bool(
            getattr(args, "attestation", None) is not None
            or getattr(args, "delivered", None) is not None
        ),
        in_test_scope=True,
    )


def _stage_names(options):
    if set(options) != set(_OPTIONAL) | {"in_test_scope"} or any(
        type(v) is not bool for v in options.values()
    ):
        raise ValueError("Invalid selection")
    stages = ["schema", "behavioral", "implementation"]
    stages.extend(k for k in _OPTIONAL[:2] if options[k])
    stages.extend(("coherence", "file_tracking"))
    stages.extend(k for k in _OPTIONAL[2:5] if options[k])
    stages.append("tests")
    if options["delivery_attestation"]:
        stages.append("delivery_attestation")
    return tuple(stages)


def _plan(manifest, options):
    stages = _stage_names(options)
    # Repeated identical commands have a single inspection identity. Keep all
    # executions for reconciliation so repeated observations stay inconclusive.
    if manifest.assumptions:
        manifest = _projection_manifest(manifest)
    elif _has_policy(manifest):
        acceptance = manifest.acceptance
        if acceptance:
            acceptance = replace(
                acceptance, tests=tuple(dict.fromkeys(acceptance.tests))
            )
        manifest = replace(
            manifest,
            validate_commands=tuple(dict.fromkeys(manifest.validate_commands)),
            acceptance=acceptance,
        )
    return expected_obligations(manifest, tuple(stages), options["in_test_scope"])


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _file_hash(path):
    if not path.is_file():
        raise FileNotFoundError("Missing file")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tool_paths(command: tuple[str, ...]) -> tuple[str, ...]:
    """Resolve plain commands and simple uv run wrappers without spawning them."""
    executable = shutil.which(command[0])
    if not executable:
        return ()
    if Path(executable).name not in ("uv", "uv.exe"):
        return (executable,)
    if len(command) < 3 or command[1] != "run":
        return ()
    args = iter(command[2:])
    for name in args:
        if name == "--group":
            if not next(args, None):
                return ()
            continue
        if name.startswith("-"):
            return ()
        # uv prepends the project environment to the inherited search path.
        env = Path(os.environ.get("UV_PROJECT_ENVIRONMENT", ".venv"))
        directory = env / ("Scripts" if os.name == "nt" else "bin")
        search = os.pathsep.join((str(directory), os.environ.get("PATH", "")))
        wrapped = shutil.which(name, path=search)
        if not wrapped:
            return ()
        return executable, wrapped
    return ()


def _fingerprint(manifest, commands):
    """A failed read prevents reuse but must never block live verification."""
    try:
        return _fingerprint_inputs(manifest, commands)
    except (OSError, ValueError):
        return None


def _fingerprint_inputs(manifest, commands):
    from maid_runner.core.contract_impact import _local_serve_socket

    # Use a conservative superset of the Git-selected files. Even git ls-files
    # can execute a project's fsmonitor hook, so inspection walks files directly.
    root = Path.cwd()
    files = {}

    def fail(error):
        raise error

    for base, dirs, names in os.walk(root, onerror=fail):
        folder = Path(base).relative_to(root)
        dirs[:] = [d for d in dirs if not _excluded_content_path(folder / d)]
        if any((folder / d).is_symlink() for d in dirs):
            return None
        for name in names:
            path = folder / name
            if _excluded_content_path(path) or _local_serve_socket(path, path):
                continue
            if path.is_symlink() or not path.is_file():
                return None
            files[path.as_posix()] = _file_hash(path)
    tools = set()
    for command in commands:
        resolved = _tool_paths(_resolve_command(command))
        if not resolved:
            return None
        tools.update(resolved)
    environment = {
        name: value
        for name, value in _test_command_environment().items()
        if name not in _SHELL_BOOKKEEPING_VARIABLES
    }
    # Canonical interpreter identity: python and python3 symlinks to one binary
    # match, while a venv and its base Python differ through the prefix.
    interpreter = os.path.realpath(sys.executable)
    return _digest(
        [
            __version__,
            sys.version,
            files,
            manifest.source_path,
            _file_hash(Path(manifest.source_path)),
            environment,
            {p: _file_hash(Path(p)) for p in tools},
            [interpreter, _file_hash(Path(interpreter)), os.path.realpath(sys.prefix)],
        ]
    )


# Shell state that changes between equivalent invocations (pipelines, launchers).
# Test commands still receive these; only report freshness ignores them.
_SHELL_BOOKKEEPING_VARIABLES = frozenset({"SHLVL", "_", "OLDPWD"})


def _record(row):
    return {
        key: getattr(row, key)
        for key in (
            "obligation_id",
            "scope",
            "rule",
            "file_path",
            "qualified_name",
            "signature",
            "requirement",
            "required",
            "evidence_kind",
            "status",
            "source",
            "diagnostic",
        )
    }


_TS_VERSIONS = (8, 9, 10, 11)
_GRAPH_LIMIT = 16 * 1024 * 1024
_SCOPE_FLAGS = ("test_scope", "file_tracking_scope", "plan_lock_scope")


def _scope_record(scopes, active, ordinary, impact):
    """Keep pre-impact scheduling distinct from dependency reachability."""
    from .verify import _should_scope_tests_to_task

    if set(scopes) != set(_SCOPE_FLAGS) or any(
        value not in ("repository", "task") for value in scopes.values()
    ):
        raise ValueError("Invalid graph scope")
    task = _should_scope_tests_to_task(**scopes)
    widened = task and ordinary is None
    initial = set(active if ordinary is None else ordinary)
    return dict(
        scopes=scopes,
        mode="task" if task else "repository",
        widened=widened,
        ordinary=sorted(initial),
        selected=sorted(initial.union(impact.owners)),
    )


def _bounded_graph(graph):
    if len(json.dumps(graph, separators=(",", ":"))) > _GRAPH_LIMIT:
        raise ValueError("Oversized TypeScript impact evidence")
    return graph


def _semantic_version(policies):
    return max(
        (
            (
                (
                    10
                    if a.contract.state
                    else 9 if a.contract.strategy == "generated" else 8
                )
                if f.path.endswith(".ts")
                else (
                    6
                    if a.contract.state
                    else 5 if a.contract.strategy == "generated" else 4
                )
            )
            for m in policies
            for f in m.all_file_specs
            for a in f.artifacts
            if a.contract
        ),
        default=4,
    )


def _context(args, policies):
    if not policies:
        return None
    return dict(
        profile=getattr(args, "profile", None),
        explicit=list(_explicit_stages(args)),
        selected=[m.source_path for m in policies],
    )


def _validate_ts_policy(policies, context, options):
    """Only accept selections and option origins the v8 producer can emit."""
    from maid_runner.core.verify_profiles import resolve_verify_profile

    profile = context["profile"]
    explicit = context["explicit"]
    selected = context["selected"]
    paths = [m.source_path for m in policies]
    if selected != [p for p in paths if p in selected]:
        raise ValueError("Noncanonical selection")
    if profile is not None and type(profile) is not str:
        raise ValueError("Invalid profile")
    defaults = resolve_verify_profile(profile).defaults if profile is not None else {}
    flags = {
        "artifact_coverage": "artifact_coverage",
        "knockout": "knockout",
        "plan_lock": "require_plan_lock",
    }
    if explicit != [k for k in flags if k in explicit and options[k]]:
        raise ValueError("Invalid explicit stage")
    for key, flag in flags.items():
        if options[key] != bool(key in explicit or defaults.get(flag)):
            raise ValueError("Contradictory stage selection")


def _validate_ts_label(row, status, source, diagnostic):
    """Reject impossible source and status combinations independently of the hash."""
    if row.source == "plan":
        if (row.status, row.source, row.diagnostic) != (status, source, diagnostic):
            raise ValueError("Contradictory planned status")
        return
    # Only the changed-scope producer emits a real stage skip. Planned
    # exclusions above are independent of the run's execution stages.
    if status == "skipped" and (row.scope != "stage" or row.rule != "changed_scope"):
        raise ValueError("Unexpected producer skip")
    if (
        source == "verification"
        and status == "inconclusive"
        and diagnostic == "Missing or inconsistent evidence"
    ):
        return
    expected = {
        "satisfied": None,
        "failed": "Check failed",
        "inconclusive": "Incomplete or ambiguous evidence",
        "unsupported": "Backend unavailable",
        "skipped": "Stage skipped",
        "pending": None,
    }
    producer = (
        "tests"
        if row.scope == "command"
        else "artifact_coverage" if row.rule == "coverage" else row.rule
    )
    if status == "pending":
        producer = None
    if status not in expected or source != producer or diagnostic != expected[status]:
        raise ValueError("Contradictory evidence labels")
    if (row.scope == "stage" and status in ("unsupported", "inconclusive")) or (
        row.scope == "command" and status == "unsupported"
    ):
        raise ValueError("Invalid stage status")


def _validate_ts_progress(stages, options, hidden, requirements, checks):
    """Require one execution mode to explain the visible run from start to finish."""
    stopped = False
    may_have_stopped = False
    continued_after_failure = False
    failed = False
    # Manifest-scoped requirements run at the same point as explicit
    # producers. Their observations establish progress, not a stage verdict.
    enabled = dict(options, **dict.fromkeys(hidden, True))
    for name in _stage_names(enabled):
        # Delivery runs separately, even when verification stopped early.
        if name == "delivery_attestation":
            continue
        if name not in stages and name not in hidden:
            may_have_stopped = True
            continue
        status = stages.get(name, hidden.get(name))
        if status == "pending":
            if continued_after_failure or not may_have_stopped:
                raise ValueError("Missing scheduled stage")
            stopped = True
            continue
        if stopped:
            raise ValueError("Stage ran after a pending prerequisite")
        continued_after_failure |= failed
        failed |= status == "failed"
        may_have_stopped = status == "failed" or name in hidden

    prerequisites = {"schema", "behavioral", "implementation", "plan_lock"}
    eligible = stages.get("tests") in ("satisfied", "failed") and all(
        stages[k] == "satisfied" for k in prerequisites.intersection(stages)
    )
    if not eligible:
        if checks:
            raise ValueError("Missing semantic prerequisites")
        return

    # A run can leave required properties pending only if fail-fast is still
    # possible and the last executed stage or check caused it to stop.
    if not any(
        r.obligation.property_id
        and r.obligation.required
        and r.obligation.status == "pending"
        for r in requirements
    ):
        return
    if not checks:
        if stages["tests"] != "failed" or continued_after_failure:
            raise ValueError("Missing semantic run")
    elif (
        failed
        or checks[-1].evidence.status == "satisfied"
        or any(check.evidence.status != "satisfied" for check in checks[:-1])
    ):
        raise ValueError("Inconsistent early stop")


def _validate_ts_stage_results(rows, requirements, success, report, options, checks):
    """Command attribution can be ambiguous, but cannot contradict its stage."""
    stages = {}
    inventory = (*rows, *(r.obligation for r in requirements))
    for row in inventory:
        if row.scope != "stage" or row.source == "plan":
            continue
        if stages.setdefault(row.rule, row.status) != row.status:
            raise ValueError("Conflicting run stage results")
    if options["delivery_attestation"] and stages.get("delivery_attestation") not in (
        "satisfied",
        "failed",
    ):
        raise ValueError("Missing delivery verdict")
    if success and any(row.source == "verification" for row in inventory):
        raise ValueError("Unresolved verification observation")
    if success and any(
        status not in ("satisfied", "skipped") for status in stages.values()
    ):
        raise ValueError("Contradictory stage verdict")
    # A fail-fast run executes a prefix. A task exclusion can hide a
    # stage, and a scoped producer can run without a run-wide stage row.
    producers = {"coverage": "artifact_coverage", "knockout": "knockout"}
    hidden = {}
    for row in inventory:
        if row.scope != "artifact" or row.rule not in producers or row.source == "plan":
            continue
        # Neither Python producer can observe a TypeScript callable. An
        # advisory observation is subject to the same limit as a required one.
        if row.file_path.endswith(".ts") and row.status in ("satisfied", "failed"):
            raise ValueError("Unsupported TypeScript producer result")
        producer = producers[row.rule]
        if producer not in stages:
            if row.required:
                progress = "pending" if row.status == "pending" else "observed"
                if hidden.setdefault(producer, progress) != progress:
                    raise ValueError("Conflicting scoped producer progress")
        elif (stages[producer] == "pending") != (row.status == "pending"):
            raise ValueError("Artifact observation contradicts producer stage")

    _validate_ts_progress(stages, options, hidden, requirements, checks)
    tests = stages.get("tests")
    # Impact and implicitly enabled producers may fail outside the displayed
    # stage inventory. Infer a verdict only for a fully observable run.
    complete_view = not hidden and set(stages) == set(_stage_names(options))
    gates_passed = complete_view and all(
        status in ("satisfied", "skipped") for status in stages.values()
    )
    if (
        not success
        and gates_passed
        and "contract_impact" not in report
        and all(
            (not r.obligation.required or r.obligation.status == "satisfied")
            and r.obligation.source != "verification"
            for r in requirements
        )
    ):
        raise ValueError("No failed verification stage or requirement")
    allowed = {
        "satisfied": {"satisfied", "inconclusive"},
        "failed": {"satisfied", "inconclusive", "failed", "pending"},
        "pending": {"pending"},
    }
    for row in rows:
        if (
            row.scope == "command"
            and row.source != "plan"
            and row.status not in allowed.get(tests, set())
        ):
            raise ValueError("Contradictory test command")


def _policy_plan(policies, context, options):
    if not policies:
        if context is not None:
            raise ValueError("Unexpected policy")
        return ()
    if not isinstance(context, dict) or set(context) != {
        "profile",
        "explicit",
        "selected",
    }:
        raise ValueError("Invalid policy")
    selected = context["selected"]
    if (
        not isinstance(selected, list)
        or sorted(set(selected)) != sorted(selected)
        or not set(selected) <= {m.source_path for m in policies}
    ):
        raise ValueError("Invalid selection")
    explicit = context["explicit"]
    if not isinstance(explicit, list) or not set(explicit) <= set(_OPTIONAL):
        raise ValueError("Invalid stage origins")
    if _semantic_version(policies) in _TS_VERSIONS:
        _validate_ts_policy(policies, context, options)
    stages = (
        "schema",
        "behavioral",
        "implementation",
        "tests",
        *(
            key
            for key in ("artifact_coverage", "knockout", "plan_lock")
            if options[key]
        ),
    )
    rows = [
        r
        for m in policies
        for r in resolve_verification_requirements(
            m, stages, context["profile"], tuple(explicit), m.source_path in selected
        )
    ]
    return tuple(sorted(rows, key=lambda r: r.obligation.obligation_id))


def _merge_rows(manifest, rows, requirements):
    merged = {row.obligation_id: row for row in rows}
    for req in requirements:
        row = req.obligation
        if row.manifest_path == manifest.source_path:
            merged[row.obligation_id] = row
    return order_obligations(tuple(merged.values()))


def _payload(
    manifest,
    options,
    rows,
    fingerprint,
    success=None,
    context=None,
    requirements=(),
    trust=None,
    checks=(),
    semantic_version=4,
    impact=None,
    graph=None,
):
    rows = _merge_rows(manifest, rows, requirements)
    data = dict(
        version=1,
        manifest=manifest.source_path,
        plan=options,
        records=[_record(row) for row in rows],
        counts={s: sum(r.status == s for r in rows) for s in _STATUSES},
    )
    if context is not None:
        data.update(version=2, policy=context)
        origins = {r.obligation.obligation_id: list(r.origins) for r in requirements}
        for item in data["records"]:
            item["origins"] = origins.get(item["obligation_id"], [])
        if fingerprint:
            fingerprint = _digest([fingerprint, _records(requirements)])
    if trust is not None:
        data.update(version=3, trust_boundaries=trust)
    if any(r.obligation.property_id for r in requirements):
        data.update(
            version=semantic_version,
            context_digest=fingerprint,
            semantic_checks=[_semantic_data(c) for c in checks],
        )
        for item, row in zip(data["records"], rows, strict=True):
            if row.property_id:
                item["property_id"] = row.property_id
    if impact and (impact.owners or impact.full_scope):
        data["version"] = max(7, data["version"])
        data["contract_impact"] = asdict(impact)
        if graph and not impact.full_scope:
            # Behavioral requirements can have an impact without any
            # semantic observations. Bind normalized scopes independently.
            if fingerprint:
                fingerprint = _digest([fingerprint, graph["scopes"]])
            data.update(
                version=11,
                typescript_impact=_bounded_graph(graph),
                context_digest=fingerprint,
            )
    data["provenance"] = _digest([fingerprint, success, data]) if fingerprint else None
    return data


def _batch_members(commands, executed):
    # Match only compatible normalized targets. A batch can establish an
    # attempt, never an individual pass or failure.
    options = dict(resolve_command=_resolve_command, is_uv_project=_is_uv_project)
    key = _batch_group_key(executed, **options)
    batch = _normalize_batchable_test_command(executed)
    if key is None or batch is None:
        return ()
    targets = set(batch[1])
    members = []
    for cmd in commands:
        candidate = _normalize_batchable_test_command(cmd)
        if (
            candidate
            and _batch_group_key(cmd, **options) == key
            and targets.issuperset(candidate[1])
        ):
            members.append(cmd)
    return tuple(members)


def _origins(manifest, result):
    commands = manifest.validate_commands
    for stage in result.stages:
        if stage.name != "tests" or stage._tests is None:
            continue
        # Undo only exact scheduler-attested rewrites. User-supplied -n
        # flags are part of command identity and must never be stripped.
        scheduled = {
            (
                *notice.command_group,
                "-n",
                str(notice.workers),
                "--dist",
                "loadscope",
            ): notice.command_group
            for notice in stage._tests.scheduling_notices
            if notice.mode == "workers"
        }
        for run in stage._tests.results:
            original = scheduled.get(run.command, run.command)
            if run.manifest_slug == "batch" and run.stream.value == "implementation":
                yield _batch_members(commands, original)
            elif (
                run.manifest_slug != manifest.slug
                or run.stream.value != "implementation"
            ):
                yield ()
            else:
                yield tuple(
                    c
                    for c in commands
                    if original in (c, _resolve_command(c))
                    or run.command in (c, _resolve_command(c))
                )


class _Capture:
    """Run-local evidence retained before aggregate reports lose ownership."""

    def __init__(self, args):
        from .verify import _git_metadata_available

        self.manifest, self.commands, policies, owners = _select(
            args.manifest_dir, args.obligations
        )
        self.trust_selection = set(owners) if owners else None
        self.semantic_version = _semantic_version(policies)
        self.context = _context(args, policies)
        self.fail_fast = getattr(args, "fail_fast", True)
        self.options = _options(args)
        self.options["worktree_scope"] |= _git_metadata_available(Path.cwd())
        self.coverage = self.knockout = None
        self.expected = _plan(self.manifest, self.options)
        self.before = _fingerprint(self.manifest, self.commands)
        self.graph = {}
        self.directory = args.manifest_dir

    def resolve_graph(self, root, snapshot):
        from maid_runner.core.typescript_impact_resolution import (
            resolve_typescript_impact_imports,
        )

        result = resolve_typescript_impact_imports(root, snapshot)
        if not result.widening_reasons:
            self.graph["baseline" if snapshot.commit else "current"] = dict(
                snapshot_digest=result.snapshot_digest,
                resolver_digest=result.resolver_digest,
                edges=result.edges,
            )
        return result

    def record_scope(self, root, paths, impact, *flags):
        from .verify import _project_relative_path
        from maid_runner.core.chain import get_cached_manifest_chain

        active = get_cached_manifest_chain(
            Path(self.directory).resolve(), root
        ).active_manifests()
        names = [_project_relative_path(m.source_path, root) for m in active]
        ordinary = (
            None if paths is None else [_project_relative_path(p, root) for p in paths]
        )
        self.graph.update(
            _scope_record(
                dict(zip(_SCOPE_FLAGS, flags, strict=True)), names, ordinary, impact
            )
        )

    def select(self, paths):
        if paths is not None and "selected" in self.graph:
            actual = sorted(
                {Path(p).resolve().relative_to(Path.cwd()).as_posix() for p in paths}
            )
            if actual != self.graph["selected"]:
                raise ValueError("Inconsistent live graph selection")
        if paths is not None:
            selected = {Path(p).resolve() for p in paths}
            if self.trust_selection is not None:
                self.trust_selection = {
                    name
                    for name in self.trust_selection
                    if Path(name).resolve() in selected
                }
            if self.context:
                self.context["selected"] = [
                    name
                    for name in self.context["selected"]
                    if Path(name).resolve() in selected
                ]
            self.options["in_test_scope"] = Path(
                self.manifest.source_path
            ).resolve() in {Path(p).resolve() for p in paths}
            self.expected = _plan(self.manifest, self.options)

    def selected(self, reports):
        return reports.get(str(Path(self.manifest.source_path).resolve()))

    def render(self, result, json_mode):
        current = self.before is not None and self.before == _fingerprint(
            self.manifest, self.commands
        )
        rows = reconcile_obligations(
            self.expected,
            self.manifest,
            result,
            self.coverage,
            self.knockout,
            current,
            current,
            tuple(_origins(self.manifest, result)),
            tests_completed=not self.fail_fast
            and any(
                stage.name == "tests"
                and stage._tests is not None
                and stage._tests.results
                for stage in result.stages
            ),
        )
        summary = replace(build_verify_summary(result), obligations=rows)
        payload = _payload(
            self.manifest,
            self.options,
            summary.obligations,
            self.before if current else None,
            summary.success,
            self.context,
            result.requirements,
            _trust_data(summary.trust_boundaries, self.trust_selection),
            summary.semantic_checks,
            self.semantic_version,
            summary.contract_impact,
            self.graph,
        )
        return _format_obligations(
            payload, json_mode, summary.success, result.requirements
        )


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def _trust_data(boundaries, selected):
    if selected is None:
        return None
    return dict(_trust_report(boundaries), selected=sorted(selected))


def _local_trust(owners, selected, options, requirements):
    return (
        _trust_data(
            _project_owners(owners, selected, _stage_names(options), requirements),
            selected,
        )
        if owners
        else None
    )


def _decode_typescript(raw, method):
    from maid_runner.core.typescript_evidence import TypeScriptEvidence
    from maid_runner.core.semantic_execution import PropertyEvidence

    if (
        not isinstance(raw, dict)
        or type(raw.get("input_digests")) is not list
        or type(raw.get("properties")) is not list
    ):
        raise ValueError("Invalid TypeScript evidence")
    data = dict(raw)
    data["input_digests"] = tuple(tuple(pair) for pair in raw["input_digests"])
    if method == "transition":
        from maid_runner.core.typescript_transition_evidence import (
            TypeScriptTransitionEvidence,
        )
        from maid_runner.core.transition_execution import TransitionProperty

        rows = []
        for prop in raw["properties"]:
            if (
                not isinstance(prop, dict)
                or type(prop.get("affected_fields")) is not list
            ):
                raise ValueError("Invalid transition properties")
            rows.append(
                TransitionProperty(
                    **dict(prop, affected_fields=tuple(prop["affected_fields"]))
                )
            )
        data["properties"] = tuple(rows)
        return TypeScriptTransitionEvidence(**data)
    if method == "generated":
        from maid_runner.core.typescript_generation import TypeScriptGeneratedEvidence
        from maid_runner.core.generated_evidence import GeneratedProperty
        from maid_runner.core.types import GenerationPolicy

        data["properties"] = tuple(GeneratedProperty(**p) for p in raw["properties"])
        data["policy"] = GenerationPolicy(**raw["policy"])
        return TypeScriptGeneratedEvidence(**data)
    data["properties"] = tuple(PropertyEvidence(**p) for p in raw["properties"])
    return TypeScriptEvidence(**data)


def _read_semantics(report, policies, requirements):
    """Rebuild plan identity and verify evidence without importing project code."""
    from maid_runner.core.verification_requirements import (
        _semantic_targets,
        _property_status,
    )
    from maid_runner.core.semantic_execution import (
        _decode_evidence,
    )

    if not any(r.obligation.property_id for r in requirements):
        return ()
    saved = report["semantic_checks"]
    version = max(7 if "contract_impact" in report else 0, _semantic_version(policies))
    if "typescript_impact" in report:
        version = 11
    if not isinstance(saved, list) or report["version"] != version:
        raise ValueError("Invalid semantic report")
    checks = []
    pending = False
    for target in _semantic_targets(policies, requirements):
        if all(row.status == "pending" for row in target.obligations):
            pending = True
            continue
        if version in _TS_VERSIONS and pending:
            raise ValueError("Semantic observations must follow target order")
        if len(checks) >= len(saved):
            raise ValueError("Missing semantic observations")
        item = saved[len(checks)]
        if target.path.endswith(".ts"):
            evidence = _decode_typescript(
                item["evidence"],
                (
                    "transition"
                    if target.plan.artifact.contract.state
                    else target.plan.artifact.contract.strategy
                ),
            )
        elif target.plan.artifact.contract.state:
            from maid_runner.core.transition_execution import (
                _decode,
            )
            from maid_runner.core.counterexamples import _may_disclose

            if not isinstance(item["evidence"], dict):
                raise ValueError("Invalid transition evidence")
            raw = dict(item["evidence"])
            if not isinstance(raw["properties"], list) or not all(
                isinstance(row, dict) for row in raw["properties"]
            ):
                raise ValueError("Invalid transition properties")
            if raw.pop("backend_version") != "transition-v1":
                raise ValueError("Unsupported transition evidence")
            raw["properties"] = [
                {k: v for k, v in row.items() if k != "deltas"}
                for row in raw["properties"]
            ]
            evidence = _decode(raw)
            if evidence.violating and not _may_disclose(Path.cwd(), target):
                raise ValueError("Transition evidence not approved")

        elif target.plan.artifact.contract.strategy == "generated":
            from maid_runner.core.generated_evidence import (
                _decode_generated,
            )

            evidence = _decode_generated(item["evidence"])

        else:
            evidence = _decode_evidence(item["evidence"])

        source = Path(target.path)
        if not source.resolve().is_relative_to(Path.cwd()):
            raise ValueError("Stale semantic source")
        check = target.check(evidence)
        target.validate(check, "sha256:" + _file_hash(source))
        if target.path.endswith(".ts") and evidence.execution_digest is not None:
            from maid_runner.core.typescript_freshness import _execution_matches

            if not _execution_matches(Path.cwd(), target.path, target.plan, evidence):
                raise ValueError("Stale TypeScript evidence")
        if _digest(_semantic_data(check)) != _digest(item):
            raise ValueError("Invalid semantic identity")
        for row, prop in zip(target.obligations, evidence.properties, strict=True):
            if (row.status, row.diagnostic) != _property_status(evidence, prop):
                raise ValueError("Contradictory semantic result")
        checks.append(check)
    if len(checks) != len(saved):
        raise ValueError("Unexpected semantic evidence")
    return tuple(checks)


def _saved_resolution(graph, snapshot):
    """Decode only project-relative edges. The shared traversal rechecks
    membership, canonical order, snapshot identity, tools and resolver digest.
    No saved edges are ever passed into live verification.
    """
    from maid_runner.core.typescript_impact_resolution import (
        TypeScriptImpactResolution,
        _checked_edges,
    )

    if not graph:
        raise ValueError("Passive graph unavailable")
    side = graph["baseline" if snapshot.commit else "current"]
    if not isinstance(side, dict) or set(side) != {
        "snapshot_digest",
        "resolver_digest",
        "edges",
    }:
        raise ValueError("Invalid TypeScript graph side")
    raw = side["edges"]
    if (
        not isinstance(raw, list)
        or len(raw) > 100000
        or any(not isinstance(edge, list) or len(edge) != 2 for edge in raw)
    ):
        raise ValueError("Invalid TypeScript graph edges")
    edges = tuple(tuple(edge) for edge in raw)
    _checked_edges(snapshot, edges)
    return TypeScriptImpactResolution(
        side["snapshot_digest"], side["resolver_digest"], edges, ()
    )


def _check_graph_scope(graph, impact, directory, manifest, report, policies, owners):
    from maid_runner.core.worktree import (
        _passive_discovery,
        changed_files_since,
        ChangedScopeBaseline,
    )
    from .verify import _project_relative_path

    root = Path.cwd()
    if impact.full_scope or not impact.owners or not impact.comparison.baseline_commit:
        raise ValueError("Unverified TypeScript graph")
    active = ManifestChain(Path(directory).resolve(), root).active_manifests()
    names = {_project_relative_path(m.source_path, root) for m in active}
    scopes = graph["scopes"]
    if not isinstance(scopes, dict):
        raise ValueError("Invalid graph scopes")
    ordinary = None
    if "task" in scopes.values():
        # A failed reconstruction cannot justify a narrower selection.
        with _passive_discovery(root):
            changed = changed_files_since(
                root, ChangedScopeBaseline("since", impact.comparison.baseline_commit)
            )
        ordinary = names.intersection(changed)
    expected = _scope_record(scopes, names, ordinary, impact)
    expected.update(baseline=graph["baseline"], current=graph["current"])
    if _digest(expected) != _digest(graph):
        raise ValueError("Stale TypeScript scheduling")
    selected = set(expected["selected"])
    if not selected <= names or report["plan"]["in_test_scope"] is not (
        manifest.source_path in selected
    ):
        raise ValueError("Inconsistent verification scope")
    if policies:
        _validate_ts_policy(policies, report["policy"], report["plan"])
        if report["policy"]["selected"] != [
            m.source_path for m in policies if m.source_path in selected
        ]:
            raise ValueError("Inconsistent graph policies")
    if owners and report["trust_boundaries"]["selected"] != sorted(
        selected.intersection(owners)
    ):
        raise ValueError("Inconsistent graph trust selection")


def _read_impact(report, manifest, policies, owners, directory):
    """Reconstruct the recorded comparison using a pinned local commit only."""
    from maid_runner.core.change_assessment import _contract_impact
    from maid_runner.core.diff_scope import DiffScopeBaseline
    import re

    graph = report.get("typescript_impact")
    if report["version"] == 11:
        if not isinstance(graph, dict) or "contract_impact" not in report:
            raise ValueError("Missing TypeScript graph")
        _bounded_graph(graph)
    elif "typescript_impact" in report:
        raise ValueError("Unexpected TypeScript graph")
    if report["version"] not in _TS_VERSIONS and (report["version"] == 7) != (
        "contract_impact" in report
    ):
        raise ValueError("Missing or unexpected impact record")
    if "contract_impact" not in report:
        return None
    saved = report["contract_impact"]
    commit = saved["comparison"]["baseline_commit"]
    if commit is not None and not re.fullmatch(
        r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit
    ):
        raise ValueError("Invalid contract baseline")
    baseline = DiffScopeBaseline("since", commit) if commit else None
    decoded = set()

    def resolve_saved(root, snapshot):
        resolution = _saved_resolution(graph, snapshot)
        decoded.add(snapshot.commit)
        return resolution

    impact = _contract_impact(Path.cwd(), directory, baseline, resolve=resolve_saved)
    if graph is not None:
        if not commit or decoded != {commit, None}:
            raise ValueError("Missing reconstruction of TypeScript graph")
        _check_graph_scope(graph, impact, directory, manifest, report, policies, owners)
    affected = set(impact.owners)
    if _digest(asdict(impact)) != _digest(saved):
        raise ValueError("Stale contract impact")
    if manifest.source_path in affected and not report["plan"]["in_test_scope"]:
        raise ValueError("Missing dependent")
    if policies and not affected.intersection(m.source_path for m in policies).issubset(
        report["policy"]["selected"]
    ):
        raise ValueError("Incomplete dependent policies")
    if owners and not affected.intersection(owners).issubset(
        report["trust_boundaries"]["selected"]
    ):
        raise ValueError("Incomplete dependent trust links")
    return impact


def _read(path, manifest, commands, policies, owners, directory):
    envelope = json.loads(path.read_text(), object_pairs_hook=_unique)
    if (
        not isinstance(envelope, dict)
        or set(envelope)
        not in ({"success", "obligations"}, {"success", "obligations", "requirements"})
        or type(envelope["success"]) is not bool
    ):
        raise ValueError("Invalid verify envelope")
    report = envelope["obligations"]
    for entries in (report["records"], envelope.get("requirements", [])):
        if not isinstance(entries, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("status"), str)
            or (
                item.get("diagnostic") is not None
                and not isinstance(item["diagnostic"], str)
            )
            for item in entries
        ):
            raise ValueError("Invalid evidence records")
    options = report["plan"]
    planned = _plan(manifest, options)
    context = report.get("policy")
    expected_policy = _policy_plan(policies, context, options)
    typescript = report["version"] == 11 or _semantic_version(policies) in _TS_VERSIONS
    if (
        typescript
        and any(m.source_path == manifest.source_path for m in policies)
        and ((manifest.source_path in context["selected"]) != options["in_test_scope"])
    ):
        raise ValueError("Contradictory owner selection")
    if bool(expected_policy) != ("requirements" in envelope):
        raise ValueError("Invalid requirements envelope")
    requirements = []
    for req, saved in zip(
        expected_policy, envelope.get("requirements", ()), strict=True
    ):
        row = req.obligation
        if row.status in ("unsupported", "skipped") and saved["status"] != row.status:
            raise ValueError("Inconsistent policy state")
        source = row.source
        if saved["status"] != "pending" and not source:
            source = "artifact_coverage" if row.rule == "coverage" else row.rule
        if saved["diagnostic"] == "Missing or inconsistent evidence":
            source = "verification"
        if typescript:
            _validate_ts_label(row, saved["status"], source, saved["diagnostic"])
        requirements.append(
            replace(
                req,
                obligation=replace(
                    row,
                    status=saved["status"],
                    source=source,
                    diagnostic=saved["diagnostic"],
                ),
            )
        )
    if requirements and _digest(_records(requirements)) != _digest(
        envelope["requirements"]
    ):
        raise ValueError("Invalid policy records")
    if envelope["success"] and any(
        r.obligation.required and r.obligation.status != "satisfied"
        for r in requirements
    ):
        raise ValueError("Contradictory verdict")
    planned = _merge_rows(manifest, planned, requirements)
    trust = None
    if owners:
        recorded = report.get("trust_boundaries")
        if not isinstance(recorded, dict):
            raise ValueError("Missing trust projection")
        selected = recorded["selected"]
        if not isinstance(selected, list) or not set(selected) <= set(owners):
            raise ValueError("Invalid trust selection")
        if (
            manifest.source_path in owners
            and (manifest.source_path in selected) != options["in_test_scope"]
        ):
            raise ValueError("Inconsistent trust selection")
        if context and any(
            (m.source_path in selected) != (m.source_path in context["selected"])
            for m in policies
            if m.source_path in owners
        ):
            raise ValueError("Inconsistent policy selection")
        trust = _local_trust(owners, selected, options, requirements)
    fingerprint = _fingerprint(manifest, commands)
    if not fingerprint:
        raise ValueError("Cannot establish freshness")
    rows = []
    required_rows = {r.obligation.obligation_id: r.obligation for r in requirements}
    for row, saved in zip(planned, report["records"], strict=True):
        if typescript:
            _validate_ts_label(
                row, saved["status"], saved["source"], saved["diagnostic"]
            )
            policy_row = required_rows.get(row.obligation_id)
            if saved["source"] == "verification" and policy_row is None:
                raise ValueError("Unexpected reconciliation diagnostic")
            if policy_row is not None and (
                policy_row.status,
                policy_row.source,
                policy_row.diagnostic,
            ) != (saved["status"], saved["source"], saved["diagnostic"]):
                raise ValueError("Inconsistent requirement observation")
        status = saved["status"]
        if row.status in ("skipped", "unsupported") and status != row.status:
            raise ValueError("Invalid selection")
        if saved["source"] not in (
            None,
            "plan",
            "verification",
            row.rule,
            "artifact_coverage",
            "tests",
            "knockout",
        ) or saved["diagnostic"] not in (
            None,
            "No supported evidence producer or eligible target",
            "Missing or inconsistent evidence",
            "Outside test selection",
            "Stage disabled",
            "Stage skipped",
            "Check failed",
            "Backend unavailable",
            "Incomplete or ambiguous evidence",
        ):
            raise ValueError("Invalid evidence label")
        rows.append(
            replace(
                row,
                status=status,
                source=saved["source"],
                diagnostic=saved["diagnostic"],
            )
        )
    impact = _read_impact(report, manifest, policies, owners, directory)
    checks = _read_semantics(report, policies, requirements)
    if typescript:
        _validate_ts_stage_results(
            rows, requirements, envelope["success"], report, options, checks
        )
    # A skipped gate can have success=True on verify and still be unmet
    # for inspection. Bind the producer verdict separately from inspection.
    expected = _payload(
        manifest,
        options,
        rows,
        fingerprint,
        envelope["success"],
        context,
        requirements,
        trust,
        checks,
        _semantic_version(policies),
        impact,
        report.get("typescript_impact"),
    )
    if _digest(expected) != _digest(report):
        raise ValueError("Inconsistent or stale report")
    return expected, requirements, envelope["success"]


def cmd_obligations(args: argparse.Namespace) -> int:
    """Inspect one manifest without executing any validation commands."""
    try:
        manifest, commands, policies, owners = _select(args.manifest_dir, args.manifest)
        if args.report is not None:
            if not Path(args.report).is_file():
                return _invalid(args)
            data, requirements, success = _read(
                Path(args.report),
                manifest,
                commands,
                policies,
                owners,
                args.manifest_dir,
            )
        else:
            options = _options(args)
            options["worktree_scope"] = any(
                (p / ".git").exists() for p in (Path.cwd(), *Path.cwd().parents)
            )
            context = _context(args, policies)
            requirements = _policy_plan(policies, context, options)
            data = _payload(
                manifest,
                options,
                _plan(manifest, options),
                None,
                semantic_version=_semantic_version(policies),
                context=context,
                requirements=requirements,
                trust=_local_trust(owners, set(owners), options, requirements),
            )
            success = True
        if args.report is not None and data["version"] in _TS_VERSIONS:
            data["inspection"] = "historical-unverified"
        ok = success and all(
            not r["required"] or r["status"] == "satisfied" for r in data["records"]
        )
        print(_format_obligations(data, args.json, ok, requirements))
        return 0 if ok else 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        IndexError,
        AttributeError,
    ):
        return _invalid(args)
