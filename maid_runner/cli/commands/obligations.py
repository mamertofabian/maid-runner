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
            if _excluded_content_path(path):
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


def _semantic_version(policies):
    return max(
        (
            6 if a.contract.state else 5 if a.contract.strategy == "generated" else 4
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
        data["version"] = 7
        data["contract_impact"] = asdict(impact)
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

    def select(self, paths):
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


def _read_semantics(report, policies, requirements):
    """Rebuild plan identity and verify evidence without importing project code."""
    from maid_runner.core.verification_requirements import (
        _semantic_targets,
        _property_status,
    )
    from maid_runner.core.semantic_execution import (
        _decode_evidence,
        validate_exhaustive_evidence,
    )

    if not any(r.obligation.property_id for r in requirements):
        return ()
    saved = report["semantic_checks"]
    version = 7 if "contract_impact" in report else _semantic_version(policies)
    if not isinstance(saved, list) or report["version"] != version:
        raise ValueError("Invalid semantic report")
    checks = []
    for target in _semantic_targets(policies, requirements):
        if all(row.status == "pending" for row in target.obligations):
            continue
        if len(checks) >= len(saved):
            raise ValueError("Missing semantic observations")
        item = saved[len(checks)]
        if target.plan.artifact.contract.state:
            from maid_runner.core.transition_execution import (
                _decode,
                validate_transition_evidence,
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
            validate_transition_evidence(target.plan, evidence)
        elif target.plan.artifact.contract.strategy == "generated":
            from maid_runner.core.generated_evidence import (
                _decode_generated,
                validate_generated_evidence,
            )

            evidence = _decode_generated(item["evidence"])
            validate_generated_evidence(target.plan, evidence)
        else:
            evidence = _decode_evidence(item["evidence"])
            validate_exhaustive_evidence(target.plan, evidence)
        source = Path(target.path)
        if (
            evidence.file_path != target.path
            or not source.resolve().is_relative_to(Path.cwd())
            or evidence.source_digest != "sha256:" + _file_hash(source)
        ):
            raise ValueError("Stale semantic source")
        check = target.check(evidence)
        if _digest(_semantic_data(check)) != _digest(item):
            raise ValueError("Invalid semantic identity")
        for row, prop in zip(target.obligations, evidence.properties, strict=True):
            if (row.status, row.diagnostic) != _property_status(evidence, prop):
                raise ValueError("Contradictory semantic result")
        checks.append(check)
    if len(checks) != len(saved):
        raise ValueError("Unexpected semantic evidence")
    return tuple(checks)


def _read_impact(report, manifest, policies, owners, directory):
    """Reconstruct the recorded comparison using a pinned local commit only."""
    from maid_runner.core.change_assessment import _contract_impact
    from maid_runner.core.diff_scope import DiffScopeBaseline
    import re

    if (report["version"] == 7) != ("contract_impact" in report):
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
    impact = _contract_impact(Path.cwd(), directory, baseline)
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
    for row, saved in zip(planned, report["records"], strict=True):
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
        ok = success and all(
            not r["required"] or r["status"] == "satisfied" for r in data["records"]
        )
        print(_format_obligations(data, args.json, ok, requirements))
        return 0 if ok else 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, IndexError):
        return _invalid(args)
