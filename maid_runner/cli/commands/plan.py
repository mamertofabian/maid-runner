"""CLI handler for `maid plan` subcommands."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

from maid_runner.cli.commands._format import print_error
from maid_runner.core.manifest import backfill_manifest_header, load_manifest

_VALIDATE_AND_ACCEPTANCE_SOURCE = "validate_and_acceptance"


def cmd_plan(args: argparse.Namespace) -> int:
    """Dispatch `maid plan <subcommand>`."""
    sub = getattr(args, "plan_command", None)
    if sub == "lock":
        return cmd_plan_lock(args)
    if sub == "revise":
        return cmd_plan_revise(args)
    if sub == "status":
        return cmd_plan_status(args)
    if sub == "dependents":
        return cmd_plan_dependents(args)
    print_error(
        f"Unknown plan subcommand: {sub}",
        json_mode=getattr(args, "json", False),
    )
    return 2


def cmd_plan_dependents(args: argparse.Namespace) -> int:
    """Report active plan locks that pin one behavioral test."""
    from maid_runner.core.chain import ManifestChain
    from maid_runner.core.plan_lock import (
        _PlanLockLoadError,
        find_plan_lock_dependents,
    )

    root = Path(getattr(args, "project_root", ".")).resolve()
    manifest_dir = Path(getattr(args, "manifest_dir", "manifests/"))
    if not manifest_dir.is_absolute():
        manifest_dir = root / manifest_dir
    json_mode = bool(getattr(args, "json", False))
    try:
        dependents = find_plan_lock_dependents(
            ManifestChain(manifest_dir, root),
            root,
            args.test_path,
        )
        requested = Path(args.test_path)
        full_test_path = requested if requested.is_absolute() else root / requested
        normalized_test_path = full_test_path.resolve().relative_to(root).as_posix()
    except _PlanLockLoadError as exc:
        print_error(
            f"Active plan lock cannot be loaded: {exc}",
            json_mode=json_mode,
        )
        return 2
    except (OSError, ValueError) as exc:
        print_error(str(exc), json_mode=json_mode)
        return 2

    if json_mode:
        print(
            json.dumps(
                {
                    "test_path": normalized_test_path,
                    "dependents": [
                        {
                            "manifest_slug": dependent.manifest_slug,
                            "manifest_path": dependent.manifest_path,
                            "lock_path": dependent.lock_path,
                            "test_path": dependent.test_path,
                            "test_hash_matches": dependent.test_hash_matches,
                            "recovery_command": dependent.recovery_command,
                        }
                        for dependent in dependents
                    ],
                },
                indent=2,
            )
        )
        return 0

    noun = "lock" if len(dependents) == 1 else "locks"
    print(f"{len(dependents)} active plan {noun} pin '{normalized_test_path}'")
    for dependent in dependents:
        state = "match" if dependent.test_hash_matches else "MISMATCH"
        print(f"  {dependent.manifest_slug}: {state}")
        print(f"    Manifest: {dependent.manifest_path}")
        print(f"    Lock: {dependent.lock_path}")
        print(f"    Recovery: {dependent.recovery_command}")
    return 0


def cmd_plan_lock(args: argparse.Namespace) -> int:
    """Create a plan lock; refuse to overwrite an existing lock."""
    from maid_runner.core.plan_lock import (
        PlanLock,
        capture_legacy_baseline_evidence,
        capture_red_phase_evidence,
        create_plan_lock,
        _PlanLockLoadError,
    )

    ctx = _PlanContext.from_args(args)
    legacy_baseline = bool(getattr(args, "legacy_baseline", False))
    reason = getattr(args, "reason", None)
    command_timeout = getattr(args, "command_timeout", 300)

    if legacy_baseline and getattr(args, "no_run", False):
        print_error(
            "--legacy-baseline cannot be combined with --no-run.",
            json_mode=ctx.json_mode,
        )
        return 2
    if legacy_baseline and (reason is None or not reason.strip()):
        print_error(
            "--legacy-baseline requires a non-empty --reason.",
            json_mode=ctx.json_mode,
        )
        return 2

    if ctx.lock_path.exists():
        try:
            PlanLock.load(ctx.lock_path)
        except _PlanLockLoadError as exc:
            print_error(
                f"Existing plan lock at {ctx.lock_path} is invalid: {exc.detail}. "
                "Refusing to overwrite a broken lock; remove it manually after "
                "investigating.",
                json_mode=ctx.json_mode,
            )
            return 2
        print_error(
            f"Plan lock already exists at {ctx.lock_path}. "
            'Use `maid plan revise <manifest> --reason "<text>"` to re-lock.',
            json_mode=ctx.json_mode,
        )
        return 1

    try:
        provenance = _resolve_agent_provenance_from_args(args)
        _print_provenance_warning(provenance.warning)
        lock = create_plan_lock(
            ctx.manifest_path, ctx.project_root, agent=provenance.provenance
        )
        if lock.test_pin_replacements and (
            legacy_baseline or getattr(args, "no_run", False)
        ):
            raise ValueError("Test pin replacement requires a fresh red run")
        if legacy_baseline:
            lock = replace(
                lock,
                legacy_baseline=capture_legacy_baseline_evidence(
                    ctx.manifest_path,
                    ctx.project_root,
                    reason,
                    command_timeout_seconds=command_timeout,
                ).to_payload(),
            )
        elif not getattr(args, "no_run", False):
            captured = capture_red_phase_evidence(
                ctx.manifest_path,
                ctx.project_root,
                command_timeout_seconds=command_timeout,
            )
            evidence = captured.to_payload()
            if not _red_evidence_payload_is_valid(evidence):
                print_error(
                    "maid plan lock did not capture valid red evidence.\n"
                    + _format_red_evidence_capture_details(evidence),
                    json_mode=ctx.json_mode,
                )
                return 1
            lock = replace(
                lock,
                red_evidence=evidence,
            )
        temporary_lock_path = ctx.lock_path.with_name(
            f".{ctx.lock_path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            lock.save(temporary_lock_path)
            try:
                os.link(temporary_lock_path, ctx.lock_path)
            except FileExistsError as exc:
                raise ValueError(
                    f"Plan lock appeared while evidence was being captured at "
                    f"{ctx.lock_path}; refusing to overwrite it"
                ) from exc
        finally:
            temporary_lock_path.unlink(missing_ok=True)
    except _plan_input_errors() as exc:
        print_error(str(exc), json_mode=ctx.json_mode)
        return 2
    print(
        f"Locked plan '{ctx.slug}' at revision {lock.revision} "
        f"({len(lock.test_hashes)} behavioral test file(s), {ctx.lock_path})"
    )
    _advisory_backfill_manifest_header(ctx.manifest_path)
    return 0


def cmd_plan_revise(args: argparse.Namespace) -> int:
    """Re-lock with current hashes; require a non-empty --reason."""
    from maid_runner.core.plan_lock import (
        PlanLock,
        _pin_red_matches,
        capture_red_phase_evidence,
        revise_plan_lock,
        revision_preserves_red_evidence,
        _verification_contract,
        _trust_contract,
        _semantic_contracts,
        _load_locked_contract,
        _PlanLockLoadError,
    )

    ctx = _PlanContext.from_args(args)
    reason = getattr(args, "reason", None)
    if reason is None or not reason.strip():
        print_error(
            "Plan-lock revision requires a non-empty --reason.",
            json_mode=ctx.json_mode,
        )
        return 2

    preserve_red_evidence = bool(getattr(args, "preserve_red_evidence", False))
    if preserve_red_evidence and getattr(args, "no_run", False):
        print_error(
            "--preserve-red-evidence cannot be combined with --no-run.",
            json_mode=ctx.json_mode,
        )
        return 2
    stash_implementation = bool(getattr(args, "stash_implementation", False))
    allow_sibling_dirty = bool(getattr(args, "allow_sibling_dirty", False))
    if allow_sibling_dirty and not stash_implementation:
        print_error(
            "--allow-sibling-dirty requires --stash-implementation.",
            json_mode=ctx.json_mode,
        )
        return 2
    if stash_implementation and getattr(args, "no_run", False):
        print_error(
            "--stash-implementation cannot be combined with --no-run.",
            json_mode=ctx.json_mode,
        )
        return 2
    if stash_implementation and preserve_red_evidence:
        print_error(
            "--stash-implementation cannot be combined with --preserve-red-evidence.",
            json_mode=ctx.json_mode,
        )
        return 2
    test_only_green = bool(getattr(args, "test_only_green", False))
    if test_only_green and stash_implementation:
        print_error(
            "--test-only-green cannot be combined with --stash-implementation.",
            json_mode=ctx.json_mode,
        )
        return 2
    if test_only_green and preserve_red_evidence:
        print_error(
            "--test-only-green cannot be combined with --preserve-red-evidence.",
            json_mode=ctx.json_mode,
        )
        return 2
    if test_only_green and getattr(args, "no_run", False):
        print_error(
            "--test-only-green cannot be combined with --no-run.",
            json_mode=ctx.json_mode,
        )
        return 2

    if not ctx.lock_path.exists():
        print_error(
            f"No plan lock to revise at {ctx.lock_path}. "
            "Use `maid plan lock <manifest>` first.",
            json_mode=ctx.json_mode,
        )
        return 1

    try:
        existing = PlanLock.load(ctx.lock_path)
    except _PlanLockLoadError as exc:
        print_error(
            f"Plan lock at {ctx.lock_path} is invalid: {exc.detail}",
            json_mode=ctx.json_mode,
        )
        return 2

    preserved_evidence_class = _preservable_evidence_class(
        existing.red_evidence,
        existing.legacy_baseline,
        ctx.lock_path,
        project_root=ctx.project_root,
        behavioral_test_files=existing.test_hashes,
    )
    if preserve_red_evidence and preserved_evidence_class is None:
        print_error(
            "--preserve-red-evidence requires existing valid red or "
            "test-only-green evidence, or a valid legacy baseline in the "
            "existing plan lock.",
            json_mode=ctx.json_mode,
        )
        return 2
    if preserve_red_evidence:
        try:
            locked_contract = _load_locked_contract(ctx.lock_path)
            current = load_manifest(ctx.manifest_path)
            if locked_contract is not None and locked_contract.get(
                "semantic", []
            ) != _semantic_contracts(current):
                print_error(
                    "Changed semantic contracts need fresh red evidence.",
                    json_mode=ctx.json_mode,
                )
                return 2
            if locked_contract is not None and locked_contract.get(
                "trust", []
            ) != _trust_contract(current):
                print_error(
                    "Changed trust assumptions require fresh red evidence.",
                    json_mode=ctx.json_mode,
                )
                return 2
            if locked_contract is not None and locked_contract.get(
                "verification", []
            ) != _verification_contract(current):
                print_error(
                    "Changed verification requirements need fresh red evidence. Use --stash-implementation.",
                    json_mode=ctx.json_mode,
                )
                return 2
            preserved_evidence = (
                existing.legacy_baseline
                if preserved_evidence_class == "legacy-baseline"
                else existing.red_evidence
            )
            preserved_commands_match = _preserved_evidence_commands_match_manifest(
                preserved_evidence,
                ctx.manifest_path,
                locked_contract,
            )
        except _plan_input_errors() as exc:
            print_error(str(exc), json_mode=ctx.json_mode)
            return 2
        if not preserved_commands_match:
            print_error(
                "--preserve-red-evidence cannot be used because validate commands "
                "changed or the existing plan lock is already E707-invalid. Evidence "
                "commands must match both the existing plan lock and current manifest. "
                "Capture fresh evidence with a revision workflow such as `maid plan "
                'revise <manifest> --reason "<text>" --stash-implementation`; the '
                "existing plan lock was left unchanged.",
                json_mode=ctx.json_mode,
            )
            return 2

    provenance = _resolve_agent_provenance_from_args(args)
    _print_provenance_warning(provenance.warning)

    command_timeout = getattr(args, "command_timeout", 300)
    if stash_implementation:
        result = _cmd_plan_revise_with_stashed_implementation(
            ctx=ctx,
            existing=existing,
            reason=reason,
            agent=provenance.provenance,
            allow_sibling_dirty=allow_sibling_dirty,
            command_timeout=command_timeout,
        )
        if result == 0:
            _advisory_backfill_manifest_header(ctx.manifest_path)
        return result
    if test_only_green:
        result = _cmd_plan_revise_test_only_green(
            ctx=ctx,
            existing=existing,
            reason=reason,
            agent=provenance.provenance,
            command_timeout=command_timeout,
        )
        if result == 0:
            _advisory_backfill_manifest_header(ctx.manifest_path)
        return result

    prior_contract = _load_locked_contract(ctx.lock_path)
    auto_preserve = False
    if not preserve_red_evidence and not getattr(args, "no_run", False):
        auto_preserve = revision_preserves_red_evidence(
            existing,
            ctx.manifest_path,
            ctx.project_root,
            prior_contract,
        )

    try:
        revised = revise_plan_lock(
            existing,
            ctx.manifest_path,
            ctx.project_root,
            reason,
            agent=provenance.provenance,
            prior_contract=prior_contract,
            preserve_legacy_baseline=bool(
                preserve_red_evidence or auto_preserve or getattr(args, "no_run", False)
            ),
        )
        if revised.test_pin_replacements:
            if getattr(args, "no_run", False):
                raise ValueError("Test pin replacement requires red evidence")
            if (
                revised.test_pin_replacements != existing.test_pin_replacements
                or revised.test_hashes != existing.test_hashes
            ):
                if preserve_red_evidence:
                    raise ValueError(
                        "Changed test pin replacements require fresh red evidence"
                    )
                auto_preserve = False
        if preserve_red_evidence or auto_preserve:
            revised = replace(revised, red_evidence=existing.red_evidence)
        elif not getattr(args, "no_run", False):
            revised = replace(
                revised,
                red_evidence=capture_red_phase_evidence(
                    ctx.manifest_path,
                    ctx.project_root,
                    command_timeout_seconds=command_timeout,
                ).to_payload(),
                legacy_baseline=None,
            )
        if revised.test_pin_replacements and not _pin_red_matches(
            revised, load_manifest(ctx.manifest_path), ctx.project_root
        ):
            raise ValueError("Test pin replacement requires valid red evidence")
    except _plan_input_errors() as exc:
        print_error(str(exc), json_mode=ctx.json_mode)
        return 2
    revised.save(ctx.lock_path)
    print(
        f"Revised plan lock for '{ctx.slug}' to revision {revised.revision} "
        f"({ctx.lock_path})"
    )
    if preserve_red_evidence or auto_preserve:
        evidence_class = preserved_evidence_class or "red"
        reason_text = (
            " because the revision is contract-preserving"
            if auto_preserve
            else " by explicit request"
        )
        print(f"{evidence_class} evidence preserved{reason_text}.")
    _advisory_backfill_manifest_header(ctx.manifest_path)
    return 0


def _advisory_backfill_manifest_header(manifest_path: Path) -> None:
    try:
        backfill_manifest_header(manifest_path)
    except OSError as exc:
        print(
            f"Advisory: could not backfill manifest header for {manifest_path}: {exc}",
            file=sys.stderr,
        )


def cmd_plan_status(args: argparse.Namespace) -> int:
    """Report lock state, hash matches and mismatches, and red evidence."""
    from maid_runner.core.plan_lock import (
        PlanLock,
        _PlanLockLoadError,
        _current_test_hash_or_none,
        _pin_chain,
        _resolve_test_pins,
        manifest_hash_matches,
        test_hash_matches,
    )

    ctx = _PlanContext.from_args(args)

    if not ctx.lock_path.exists():
        if ctx.json_mode:
            payload = {
                "manifest_path": str(ctx.manifest_path),
                "lock_path": str(ctx.lock_path),
                "locked": False,
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"Plan '{ctx.slug}' is not locked (no lock at {ctx.lock_path}).")
        return 0

    try:
        lock = PlanLock.load(ctx.lock_path)
    except _PlanLockLoadError as exc:
        print_error(
            f"Plan lock at {ctx.lock_path} is invalid: {exc.detail}",
            json_mode=ctx.json_mode,
        )
        return 2

    manifest_error: str | None = None
    try:
        manifest_match = manifest_hash_matches(lock.manifest_hash, ctx.manifest_path)
    except _manifest_status_errors() as exc:
        from yaml import YAMLError

        manifest_match = False
        manifest_error = (
            f"YAML parse error: {exc}" if isinstance(exc, YAMLError) else str(exc)
        )
    resolved = _resolve_test_pins(
        _pin_chain(ctx.manifest_path, ctx.project_root), ctx.project_root
    )
    replacement_error = resolved.invalid.get(ctx.slug)
    test_files: dict[str, dict] = {}
    for rel, locked_hash in lock.test_hashes.items():
        full = ctx.project_root / rel
        current_hash = _current_test_hash_or_none(full, lock_hash=locked_hash)
        test_files[rel] = {
            "locked_hash": locked_hash,
            "current_hash": current_hash,
            "match": test_hash_matches(locked_hash, full),
        }
        successor = resolved.successors.get((ctx.slug, rel))
        if successor:
            test_files[rel]["replaced_by"] = successor
    has_mismatch = (
        not manifest_match
        or replacement_error is not None
        or any(
            not entry["match"] and "replaced_by" not in entry
            for entry in test_files.values()
        )
    )

    if ctx.json_mode:
        payload = {
            "manifest_path": lock.manifest_path,
            "lock_path": str(ctx.lock_path),
            "locked": True,
            "revision": lock.revision,
            "created_at": lock.created_at,
            "manifest_match": manifest_match,
            **(
                {"manifest_error": manifest_error} if manifest_error is not None else {}
            ),
            **({"replacement_error": replacement_error} if replacement_error else {}),
            "test_files": test_files,
            "red_evidence": lock.red_evidence,
            "legacy_baseline": lock.legacy_baseline,
            "agent": _agent_to_payload(lock.agent),
            "revisions": [
                {
                    "revised_at": r.revised_at,
                    "reason": r.reason,
                    "agent": _agent_to_payload(r.agent),
                    "contract_delta": _contract_delta_to_payload(r.contract_delta),
                }
                for r in lock.revisions
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        state = "TAMPERED" if has_mismatch else "OK"
        print(f"Plan '{ctx.slug}' locked at revision {lock.revision}: {state}")
        print(f"  Manifest: {'match' if manifest_match else 'MISMATCH'}")
        if manifest_error is not None:
            print(f"  Manifest error: {manifest_error}")
        if replacement_error:
            print(f"  {replacement_error}")
        for rel, entry in test_files.items():
            if "replaced_by" in entry:
                print(f"  {rel}: replaced by {entry['replaced_by']}")
            else:
                print(f"  {rel}: {'match' if entry['match'] else 'MISMATCH'}")
        print(f"  Red evidence: {'recorded' if lock.red_evidence else 'none'}")
        print(f"  Legacy baseline: {'recorded' if lock.legacy_baseline else 'none'}")
        if lock.agent is not None:
            print(f"  Agent: {_format_agent(lock.agent)}")
        for r in lock.revisions:
            print(f"  Revision at {r.revised_at}: {r.reason}")
            if r.agent is not None:
                print(f"    Revision agent: {_format_agent(r.agent)}")
            if r.contract_delta is not None:
                print(f"    {_format_contract_delta_summary(r.contract_delta)}")

    return 1 if has_mismatch else 0


def _plan_input_errors() -> tuple[type[Exception], ...]:
    """Expected failures when reading a manifest and hashing its test files."""
    from maid_runner.core.manifest import ManifestLoadError, ManifestSchemaError

    return (ManifestLoadError, ManifestSchemaError, OSError, ValueError)


def _manifest_status_errors() -> tuple[type[Exception], ...]:
    """Failures that make only the current manifest hash unreadable."""
    from yaml import YAMLError

    return (YAMLError, OSError, ValueError)


def _red_evidence_payload_is_valid(
    evidence: dict | None,
    project_root: Path | None = None,
    behavioral_test_files: Collection[str] = (),
) -> bool:
    """Return whether an existing lock payload is valid red evidence."""
    from maid_runner.core.plan_lock import _red_evidence_is_valid

    return isinstance(evidence, dict) and _red_evidence_is_valid(
        evidence, project_root, behavioral_test_files
    )


def _stash_restoration_evidence_payload(
    stashed_evidence: dict,
    restored_evidence: dict,
    *,
    project_root: Path,
    behavioral_test_files: Collection[str],
) -> dict | None:
    """Build auditable recovery evidence when restoration resolves invalid runs."""
    from maid_runner.core.plan_lock import (
        _red_evidence_is_valid,
        _stash_restoration_behavioral_red_commands,
    )

    payload = {
        **stashed_evidence,
        "red": True,
        "mode": "stash_restoration",
        "restored_captured_at": restored_evidence.get("captured_at"),
        "restored_commands": restored_evidence.get("commands"),
    }
    payload["behavioral_red_commands"] = _stash_restoration_behavioral_red_commands(
        payload, project_root, behavioral_test_files
    )
    return (
        payload
        if _red_evidence_is_valid(payload, project_root, behavioral_test_files)
        else None
    )


def _has_mixed_red_and_invalid_commands(evidence: dict) -> bool:
    """Return whether hidden-state evidence qualifies for restoration recapture."""
    commands = evidence.get("commands")
    if not isinstance(commands, list):
        return False
    classifications = {
        command.get("classification")
        for command in commands
        if isinstance(command, dict)
    }
    return "red" in classifications and "invalid" in classifications


def _preserved_evidence_commands_match_manifest(
    evidence: dict | None,
    manifest_path: Path,
    locked_contract: dict | None,
) -> bool:
    """Bind preserved commands to both the locked and current contracts."""
    if not isinstance(evidence, dict):
        return False
    commands = evidence.get("commands")
    if not isinstance(commands, list):
        return False
    if not all(
        isinstance(command, dict) and isinstance(command.get("command"), str)
        for command in commands
    ):
        return False
    if not isinstance(locked_contract, dict):
        return False
    locked_validate = locked_contract.get("validate_commands")
    if not isinstance(locked_validate, list) or not all(
        isinstance(command, str) for command in locked_validate
    ):
        return False
    evidence_commands = [command["command"] for command in commands]
    manifest = load_manifest(manifest_path)
    manifest_validate = [shlex.join(command) for command in manifest.validate_commands]
    locked_acceptance: list[str] = []
    manifest_acceptance: list[str] = []
    command_source = evidence.get("command_source")
    if command_source == _VALIDATE_AND_ACCEPTANCE_SOURCE:
        raw_locked_acceptance = locked_contract.get("acceptance_commands")
        if not isinstance(raw_locked_acceptance, list) or not all(
            isinstance(command, str) for command in raw_locked_acceptance
        ):
            return False
        locked_acceptance = raw_locked_acceptance
        if manifest.acceptance is None:
            return False
        manifest_acceptance = [
            shlex.join(command) for command in manifest.acceptance.tests
        ]
    elif command_source is not None:
        return False
    validate_count = len(locked_validate)
    evidence_validate = evidence_commands[:validate_count]
    evidence_acceptance = evidence_commands[validate_count:]
    return (
        len(evidence_commands) == len(locked_validate) + len(locked_acceptance)
        and Counter(evidence_validate) == Counter(locked_validate)
        and Counter(locked_validate) == Counter(manifest_validate)
        and Counter(evidence_acceptance) == Counter(locked_acceptance)
        and Counter(locked_acceptance) == Counter(manifest_acceptance)
    )


def _format_red_evidence_capture_details(evidence: dict) -> str:
    """Summarize captured command evidence for a refusal message."""
    commands = evidence.get("commands")
    if not isinstance(commands, list) or not commands:
        return "Captured command details: none recorded."

    lines = ["Captured command details:"]
    for command in commands:
        if not isinstance(command, dict):
            continue
        command_text = command.get("command")
        exit_code = command.get("exit_code")
        classification = command.get("classification")
        lines.append(
            f"- {command_text}: exit {exit_code}, classification {classification}"
        )
        output_tail = command.get("output_tail")
        if isinstance(output_tail, str) and output_tail.strip():
            lines.append(output_tail.rstrip())
    if len(lines) == 1:
        return "Captured command details: none recorded."
    return "\n".join(lines)


def _test_only_green_payload_is_valid(evidence: object) -> bool:
    if not isinstance(evidence, dict):
        return False
    if evidence.get("red") is not False or evidence.get("mode") != "test_only_green":
        return False
    commands = evidence.get("commands")
    return (
        bool(commands)
        and isinstance(commands, list)
        and all(
            isinstance(command, dict)
            and isinstance(command.get("command"), str)
            and bool(command.get("command"))
            and command.get("classification") == "not_red"
            and type(command.get("exit_code")) is int
            and command.get("exit_code") == 0
            and isinstance(command.get("output_tail"), str)
            for command in commands
        )
    )


def _preservable_evidence_class(
    evidence: object,
    legacy_baseline: object = None,
    lock_path: Path | None = None,
    *,
    project_root: Path | None = None,
    behavioral_test_files: Collection[str] = (),
) -> str | None:
    if evidence is not None and legacy_baseline is not None:
        return None
    if _red_evidence_payload_is_valid(
        evidence if isinstance(evidence, dict) else None,
        project_root,
        behavioral_test_files,
    ):
        return "red"
    if _test_only_green_payload_is_valid(evidence):
        return "test-only-green"
    if lock_path is not None:
        from maid_runner.core.plan_lock import _legacy_baseline_is_valid

        if _legacy_baseline_is_valid(legacy_baseline, lock_path):
            return "legacy-baseline"
    return None


def _resolve_agent_provenance_from_args(args: argparse.Namespace):
    from maid_runner.core.agent_provenance import resolve_agent_provenance

    env = {
        key: os.environ[key]
        for key in (
            "MAID_AGENT_MODEL",
            "MAID_AGENT_REASONING_EFFORT",
            "MAID_AGENT_PROVIDER",
            "MAID_AGENT_CLIENT",
            "MAID_AGENT_SKILLS",
            "MAID_AGENT_INSTRUCTIONS_FINGERPRINT",
        )
        if key in os.environ
    }
    return resolve_agent_provenance(
        {
            "model": getattr(args, "agent_model", None),
            "reasoning_effort": getattr(args, "agent_reasoning_effort", None),
            "provider": getattr(args, "agent_provider", None),
            "client": getattr(args, "agent_client", None),
            "skills": getattr(args, "agent_skill", None),
            "instructions_fingerprint": getattr(
                args, "agent_instructions_fingerprint", None
            ),
        },
        env,
    )


def _print_provenance_warning(warning: str | None) -> None:
    if warning is not None:
        print(warning, file=sys.stderr)


def _agent_to_payload(agent) -> dict | None:
    if agent is None:
        return None
    payload = {"model": agent.model}
    if agent.reasoning_effort is not None:
        payload["reasoning_effort"] = agent.reasoning_effort
    if agent.provider is not None:
        payload["provider"] = agent.provider
    if agent.client is not None:
        payload["client"] = agent.client
    if agent.skills:
        payload["skills"] = list(agent.skills)
    if agent.instructions_fingerprint is not None:
        payload["instructions_fingerprint"] = agent.instructions_fingerprint
    if agent.source is not None:
        payload["source"] = agent.source
    return payload


def _contract_delta_to_payload(delta) -> dict | None:
    if delta is None:
        return None
    return {
        "artifacts_added": list(delta.artifacts_added),
        "artifacts_removed": list(delta.artifacts_removed),
        "files_added": list(delta.files_added),
        "files_removed": list(delta.files_removed),
        "validate_commands_added": list(delta.validate_commands_added),
        "validate_commands_removed": list(delta.validate_commands_removed),
    }


def _format_contract_delta_summary(delta) -> str:
    parts = []
    parts.extend(_delta_count_parts("+", len(delta.artifacts_added), "artifact"))
    parts.extend(_delta_count_parts("-", len(delta.artifacts_removed), "artifact"))
    parts.extend(_delta_count_parts("+", len(delta.files_added), "file"))
    parts.extend(_delta_count_parts("-", len(delta.files_removed), "file"))
    parts.extend(
        _delta_count_parts("+", len(delta.validate_commands_added), "validate command")
    )
    parts.extend(
        _delta_count_parts(
            "-", len(delta.validate_commands_removed), "validate command"
        )
    )
    if not parts:
        return "Delta: no contract changes"
    return "Delta: " + ", ".join(parts)


def _delta_count_parts(sign: str, count: int, singular: str) -> list[str]:
    if count == 0:
        return []
    noun = singular if count == 1 else f"{singular}s"
    return [f"{sign}{count} {noun}"]


def _format_agent(agent) -> str:
    details = []
    if agent.reasoning_effort:
        details.append(f"reasoning_effort={agent.reasoning_effort}")
    if agent.provider:
        details.append(f"provider={agent.provider}")
    if agent.client:
        details.append(f"client={agent.client}")
    if agent.skills:
        details.append(f"skills={','.join(agent.skills)}")
    if agent.instructions_fingerprint:
        details.append(f"instructions={agent.instructions_fingerprint}")
    if agent.source:
        details.append(f"source={agent.source}")
    suffix = f" ({'; '.join(details)})" if details else ""
    return f"{agent.model}{suffix}"


def _cmd_plan_revise_test_only_green(
    *,
    ctx,
    existing,
    reason: str,
    agent,
    command_timeout: int,
) -> int:
    """Revise with honest green evidence for test-only writable contracts."""
    from maid_runner.core._file_discovery import is_test_file
    from maid_runner.core.manifest import load_manifest
    from maid_runner.core.plan_lock import (
        capture_red_phase_evidence,
        revise_plan_lock,
        _load_locked_contract,
    )

    try:
        manifest = load_manifest(ctx.manifest_path)
        non_test_writable = sorted(
            normalized_path
            for path in manifest.all_writable_paths
            for normalized_path in [path.replace("\\", "/")]
            if not is_test_file(normalized_path)
        )
        if non_test_writable:
            print_error(
                "--test-only-green requires every writable path to be a test file. "
                "Use --stash-implementation or --preserve-red-evidence for contracts "
                "with implementation files. Non-test writable path(s): "
                + ", ".join(non_test_writable),
                json_mode=ctx.json_mode,
            )
            return 2

        revised = revise_plan_lock(
            existing,
            ctx.manifest_path,
            ctx.project_root,
            reason,
            agent=agent,
            prior_contract=_load_locked_contract(ctx.lock_path),
            preserve_legacy_baseline=False,
        )
        captured = capture_red_phase_evidence(
            ctx.manifest_path, ctx.project_root, command_timeout_seconds=command_timeout
        )
        failing = [
            command
            for command in captured.commands
            if command.classification != "not_red"
        ]
        if failing:
            tails = "\n".join(
                f"{command.command}: exit {command.exit_code}\n{command.output_tail}"
                for command in failing
            )
            print_error(
                "--test-only-green requires all validate commands to pass.\n" + tails,
                json_mode=ctx.json_mode,
            )
            return 1

        if revised.test_pin_replacements:
            raise ValueError("Test pin replacement requires red evidence")
        evidence = captured.to_payload()
        evidence["red"] = False
        evidence["mode"] = "test_only_green"
        revised = replace(revised, red_evidence=evidence)
        revised.save(ctx.lock_path)
        print(
            f"Revised plan lock for '{ctx.slug}' to revision {revised.revision} "
            f"({ctx.lock_path})"
        )
        print("Recorded test-only-green evidence for a test-only contract.")
        return 0
    except _plan_input_errors() as exc:
        print_error(str(exc), json_mode=ctx.json_mode)
        return 2


def _cmd_plan_revise_with_stashed_implementation(
    *,
    ctx: "_PlanContext",
    existing,
    reason: str,
    agent,
    allow_sibling_dirty: bool,
    command_timeout: int,
) -> int:
    """Revise a lock after temporarily stashing declared implementation files."""
    from maid_runner.core.manifest import load_manifest
    from maid_runner.core.plan_lock import (
        capture_red_phase_evidence,
        revise_plan_lock,
        _behavioral_test_paths,
        _load_locked_contract,
    )

    try:
        manifest = load_manifest(ctx.manifest_path)
        manifest_rel = _project_relative(ctx.manifest_path, ctx.project_root)
        lock_rel = _project_relative(ctx.lock_path, ctx.project_root)
        declared_tests = _behavioral_test_paths_for_revise(manifest)
        selected_tests = set(_behavioral_test_paths(manifest, ctx.project_root))
        writable_paths = {
            path.replace("\\", "/") for path in manifest.all_writable_paths
        }
        # A read listing does not make a selected test an implementation target.
        # Writable mixed source modules still go through the pin integrity check.
        behavioral_test_paths = declared_tests | (
            {Path(path).as_posix() for path in selected_tests} - writable_paths
        )
        contracted_writable_paths = {
            normalized_path
            for path in (
                [fs.path for fs in manifest.files_create]
                + [fs.path for fs in manifest.files_edit]
                + [ds.path for ds in manifest.files_delete]
                + [fs.path for fs in manifest.files_snapshot]
            )
            for normalized_path in [path.replace("\\", "/")]
            if normalized_path not in behavioral_test_paths
        }
        read_stash_paths = (
            {
                normalized_path
                for path in manifest.files_read
                for normalized_path in [path.replace("\\", "/")]
                if normalized_path not in behavioral_test_paths
            }
            if contracted_writable_paths
            else set()
        )
        if any(
            spec.path.replace("\\", "/") not in behavioral_test_paths
            for spec in manifest.files_scope
        ):
            # Planning inventory can accompany scope-only implementation, but
            # ordinary read-only source context must remain ineligible.
            read_stash_paths.update(
                normalized_path
                for path in manifest.files_read
                for normalized_path in [path.replace("\\", "/")]
                if len(normalized_path.split("/")) == 3
                and normalized_path.startswith("manifests/drafts/")
                and normalized_path.endswith(".epic.yaml")
                and normalized_path not in behavioral_test_paths
            )
        read_stash_paths.discard(manifest_rel)
        read_stash_paths.discard(lock_rel)
        if not any(
            path.replace("\\", "/") not in behavioral_test_paths
            for path in manifest.all_writable_paths | read_stash_paths
        ):
            print_error(
                "--stash-implementation requires at least one declared non-test "
                "implementation file. For test-only contracts, use --test-only-green.",
                json_mode=ctx.json_mode,
            )
            return 2
        dirty_entries = _git_dirty_entries(ctx.project_root)
        sibling_read_context = (
            _current_sibling_read_context(
                ctx.project_root,
                ctx.manifest_path,
                manifest,
                dirty_entries,
                read_stash_paths,
            )
            if contracted_writable_paths
            else {}
        )
        read_stash_paths.difference_update(sibling_read_context)
        target_paths = tuple(
            sorted(
                normalized_path
                for path in manifest.all_writable_paths | read_stash_paths
                for normalized_path in [path.replace("\\", "/")]
                if normalized_path not in behavioral_test_paths
            )
        )
        if not target_paths:
            print_error(
                "--stash-implementation requires at least one declared non-test "
                "implementation file. For test-only contracts, use --test-only-green.",
                json_mode=ctx.json_mode,
            )
            return 2

        allowed_dirty_paths = set(target_paths)
        allowed_dirty_paths.update(sibling_read_context)
        allowed_dirty_paths.add(manifest_rel)
        allowed_dirty_paths.add(lock_rel)
        allowed_dirty_paths.update(behavioral_test_paths)
        allowed_dirty_paths.update(
            _same_task_lifecycle_dirty_paths(
                ctx.project_root, ctx.manifest_path, dirty_entries
            )
        )
        declared_surface_paths = writable_paths | {
            path.replace("\\", "/") for path in manifest.files_read
        }
        declared_surface_paths.add(manifest_rel)
        declared_surface_paths.add(lock_rel)
        declared_surface_paths.update(behavioral_test_paths)
        own_surface_conflicts = sorted(
            entry.path
            for entry in dirty_entries
            if entry.path not in allowed_dirty_paths
            and entry.path in declared_surface_paths
        )
        sibling_dirty_paths = sorted(
            {
                entry.path
                for entry in dirty_entries
                if (
                    entry.path not in allowed_dirty_paths
                    and entry.path not in declared_surface_paths
                )
                or entry.path in sibling_read_context
            }
        )
        refused_dirty_paths = own_surface_conflicts + (
            sibling_dirty_paths if not allow_sibling_dirty else []
        )
        if refused_dirty_paths:
            declaration_guidance = (
                "Declare narrow wiring files under files.read to include "
                "them in the targeted stash"
                if contracted_writable_paths
                else "Scope-only contracts keep ordinary files.read context "
                "read-only. Declare authorized implementation wiring under "
                "files.scope to include it in the targeted stash"
            )
            own_surface_detail = (
                " --allow-sibling-dirty applies only outside the manifest's own "
                "declared surface."
                if own_surface_conflicts
                else ""
            )
            print_error(
                "--stash-implementation refuses unrelated dirty path(s): "
                + ", ".join(sorted(refused_dirty_paths))
                + ". "
                + declaration_guidance
                + ", or use --allow-sibling-dirty to "
                "tolerate and audit sibling-manifest work." + own_surface_detail,
                json_mode=ctx.json_mode,
            )
            return 2

        _check_stash_directories(ctx.project_root, target_paths, dirty_entries)
        dirty_target_entries = [
            entry for entry in dirty_entries if entry.path in set(target_paths)
        ]
        if not dirty_target_entries:
            print_error(
                "--stash-implementation found no dirty declared implementation "
                "paths to stash.",
                json_mode=ctx.json_mode,
            )
            return 2
        staged_targets = [
            entry.path
            for entry in dirty_target_entries
            if entry.index_status not in (" ", "?")
        ]
        intent_to_add_targets = [
            entry.path
            for entry in dirty_target_entries
            if entry.index_status == " " and entry.worktree_status == "A"
        ]
        if intent_to_add_targets:
            reset_command = shlex.join(
                ["git", "reset", "--", *sorted(intent_to_add_targets)]
            )
            print_error(
                "--stash-implementation refuses intent-to-add implementation "
                "path(s): "
                + ", ".join(sorted(intent_to_add_targets))
                + f". Return them to plain untracked state with `{reset_command}` "
                "and retry.",
                json_mode=ctx.json_mode,
            )
            return 2
        if staged_targets:
            restore_command = shlex.join(
                ["git", "restore", "--staged", *sorted(staged_targets)]
            )
            print_error(
                "--stash-implementation refuses staged implementation path(s): "
                + ", ".join(sorted(staged_targets))
                + f". Unstage them with `{restore_command}` and retry.",
                json_mode=ctx.json_mode,
            )
            return 2

        dirty_target_paths = tuple(entry.path for entry in dirty_target_entries)
        stash_options = _stash_path_options(ctx.project_root, dirty_target_entries)
        before_stash_hashes = {
            entry.commit_hash for entry in _git_stash_entries(ctx.project_root)
        }
        original_target_modes = _stash_target_modes(ctx.project_root, target_paths)
        contract_hashes = _contract_hashes_for_stash_revise(
            ctx.project_root, ctx.manifest_path, declared_tests | selected_tests
        )
        create_paths = {spec.path.replace("\\", "/") for spec in manifest.files_create}
        untracked_creates = sorted(
            entry.path
            for entry in dirty_target_entries
            if entry.index_status == "?" and entry.path in create_paths
        )
        if untracked_creates:
            print(
                "Stash capture will temporarily remove untracked files.create "
                "paths: " + ", ".join(untracked_creates) + ". The plan lock has "
                "no source copy of a lock-time stub. If collection requires that "
                "stub, use plain plan revise on a known baseline where the revised "
                "tests collect and fail on the missing behavior.",
                file=sys.stderr,
            )
        stash_message = f"maid plan revise --stash-implementation {uuid.uuid4().hex}"
        _git(
            ctx.project_root,
            "stash",
            "push",
            *stash_options,
            "--message",
            stash_message,
            "--",
            *dirty_target_paths,
        )
        created_stash = _created_stash_entry(
            ctx.project_root, stash_message, before_stash_hashes
        )
        if created_stash is None:
            print_error(
                "--stash-implementation could not create a targeted stash.",
                json_mode=ctx.json_mode,
            )
            return 2

        stash_hash = created_stash.commit_hash
        restored = False
        implementation_applied = False
        try:
            revised = revise_plan_lock(
                existing,
                ctx.manifest_path,
                ctx.project_root,
                reason,
                agent=agent,
                prior_contract=_load_locked_contract(ctx.lock_path),
                preserve_legacy_baseline=False,
            )
            original_pins = {path: contract_hashes[path] for path in selected_tests}
            if original_pins != revised.test_hashes:
                changed_pins = original_pins.items() ^ revised.test_hashes.items()
                print_error(
                    "Stashing changes the behavioral test baseline for "
                    + ", ".join(sorted({path for path, _ in changed_pins}))
                    + ". Use plain plan revise on a known baseline where the revised "
                    "tests collect and fail on the missing behavior.",
                    json_mode=ctx.json_mode,
                )
                return 2
            evidence = capture_red_phase_evidence(
                ctx.manifest_path,
                ctx.project_root,
                command_timeout_seconds=command_timeout,
            ).to_payload()
            _ensure_sibling_read_context_unchanged(
                ctx.project_root, sibling_read_context
            )
            if (
                _contract_hashes_for_stash_revise(
                    ctx.project_root,
                    ctx.manifest_path,
                    declared_tests
                    | set(_behavioral_test_paths(manifest, ctx.project_root)),
                )
                != contract_hashes
            ):
                print_error(
                    "--stash-implementation refuses to save because validation "
                    "changed the manifest or behavioral tests.",
                    json_mode=ctx.json_mode,
                )
                return 2
            restored_evidence = None
            if not _red_evidence_payload_is_valid(
                evidence
            ) and _has_mixed_red_and_invalid_commands(evidence):
                _apply_stash_entry(
                    ctx.project_root,
                    stash_hash,
                    target_paths,
                    original_target_modes,
                )
                implementation_applied = True
                restored_target_fingerprints = {
                    path: _stash_target_fingerprint(ctx.project_root / path)
                    for path in target_paths
                }
                restored_evidence = capture_red_phase_evidence(
                    ctx.manifest_path,
                    ctx.project_root,
                    command_timeout_seconds=command_timeout,
                ).to_payload()
                _ensure_sibling_read_context_unchanged(
                    ctx.project_root, sibling_read_context
                )
                if (
                    _contract_hashes_for_stash_revise(
                        ctx.project_root,
                        ctx.manifest_path,
                        declared_tests
                        | set(_behavioral_test_paths(manifest, ctx.project_root)),
                    )
                    != contract_hashes
                ):
                    print_error(
                        "--stash-implementation refuses to save because restoration "
                        "validation changed the manifest or behavioral tests.",
                        json_mode=ctx.json_mode,
                    )
                    return 2
                if any(
                    _stash_target_fingerprint(ctx.project_root / path) != fingerprint
                    for path, fingerprint in restored_target_fingerprints.items()
                ):
                    print_error(
                        "--stash-implementation refuses to save because restoration "
                        "validation changed a declared implementation path.",
                        json_mode=ctx.json_mode,
                    )
                    return 2
                recovery_evidence = _stash_restoration_evidence_payload(
                    evidence,
                    restored_evidence,
                    project_root=ctx.project_root,
                    behavioral_test_files=revised.test_hashes,
                )
                _drop_stash_entry(ctx.project_root, stash_hash)
                restored = True
                implementation_applied = False
                if recovery_evidence is not None:
                    evidence = recovery_evidence
            if not _red_evidence_payload_is_valid(
                evidence, ctx.project_root, revised.test_hashes
            ):
                details = _format_red_evidence_capture_details(evidence)
                if restored_evidence is not None:
                    details += (
                        "\nRestoration "
                        + _format_red_evidence_capture_details(
                            restored_evidence
                        ).lower()
                    )
                if _includes_dependency_lockfile(dirty_target_paths):
                    print_error(
                        "--stash-implementation did not capture valid red evidence "
                        "while dependency lockfiles were targeted. Materialized "
                        "dependency state (node_modules, .venv, "
                        "or vendor) is not stashed with dependency lockfiles. "
                        "Restore the prior dependency state only when compatible "
                        "with the behavioral tests. If upgraded dependencies are "
                        "required to collect tests, retain that prerequisite "
                        "environment. Save the current implementation before any "
                        "restore. In a controlled checkout, restore only task "
                        "implementation source to its real pre-implementation "
                        "baseline and use plain plan revise after genuine red; "
                        "then restore the saved implementation and validate green. "
                        "A legacy baseline is a separate workflow for an eligible "
                        "tracked baseline and must pass its eligibility checks; "
                        "it is not a generic collection-error bypass.\n" + details,
                        json_mode=ctx.json_mode,
                    )
                else:
                    print_error(
                        "--stash-implementation did not capture valid red evidence.\n"
                        + details,
                        json_mode=ctx.json_mode,
                    )
                return 1
            if allow_sibling_dirty:
                evidence["sibling_dirty_paths"] = list(sibling_dirty_paths)
            if not restored:
                _restore_stash_entry(
                    ctx.project_root,
                    stash_hash,
                    target_paths,
                    original_target_modes,
                )
                restored = True
            _ensure_sibling_read_context_unchanged(
                ctx.project_root, sibling_read_context
            )
            revised = replace(revised, red_evidence=evidence)
            revised.save(ctx.lock_path)
            print(
                f"Revised plan lock for '{ctx.slug}' to revision {revised.revision} "
                f"({ctx.lock_path})"
            )
            if allow_sibling_dirty:
                print(
                    "Tolerated sibling dirty paths: "
                    + (
                        ", ".join(sibling_dirty_paths)
                        if sibling_dirty_paths
                        else "none"
                    )
                )
            return 0
        finally:
            if not restored:
                if implementation_applied:
                    _recover_applied_stash_entry(
                        ctx.project_root,
                        stash_hash,
                        target_paths,
                        original_target_modes,
                    )
                else:
                    _restore_stash_entry(
                        ctx.project_root,
                        stash_hash,
                        target_paths,
                        original_target_modes,
                    )
    except _plan_input_errors() as exc:
        print_error(str(exc), json_mode=ctx.json_mode)
        return 2
    except _GitCommandError as exc:
        print_error(str(exc), json_mode=ctx.json_mode)
        return 2


class _GitCommandError(Exception):
    """Expected git command failure for stash-backed plan revise."""


_DEPENDENCY_LOCKFILE_BASENAMES = {
    "package.json",
    "package-lock.json",
    "bun.lock",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "Cargo.lock",
    "go.sum",
}


def _includes_dependency_lockfile(paths: tuple[str, ...]) -> bool:
    return any(Path(path).name in _DEPENDENCY_LOCKFILE_BASENAMES for path in paths)


class _DirtyEntry:
    """One parsed porcelain status entry."""

    def __init__(self, index_status: str, worktree_status: str, path: str) -> None:
        self.index_status = index_status
        self.worktree_status = worktree_status
        self.path = path


class _StashEntry:
    """One parsed stash list entry."""

    def __init__(self, commit_hash: str, ref: str, subject: str) -> None:
        self.commit_hash = commit_hash
        self.ref = ref
        self.subject = subject


def _git(project_root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "--literal-pathspecs", *args],
            cwd=project_root,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise _GitCommandError(
            "--stash-implementation requires available Git metadata."
        ) from exc
    if result.returncode != 0:
        detail = os.fsdecode(result.stderr or result.stdout).strip()
        raise _GitCommandError(
            "--stash-implementation git command failed"
            + (f": {detail}" if detail else ".")
        )
    return os.fsdecode(result.stdout)


def _check_stash_directories(
    root: Path, target_paths: tuple[str, ...], dirty_entries: tuple[_DirtyEntry, ...]
) -> None:
    """Git may omit ignored children of a tracked link replaced by a directory."""
    affected = set(target_paths)
    for path in target_paths:
        affected.update(parent.as_posix() for parent in Path(path).parents)
    for entry in dirty_entries:
        if entry.path not in affected:
            continue
        target = root / entry.path
        if not target.is_symlink() and target.is_dir():
            raise _GitCommandError(
                f"--stash-implementation cannot safely stash directory {entry.path}. "
                "Keep the directory transition intact and capture red evidence "
                "in a separate worktree."
            )


def _stash_path_options(root: Path, entries: list[_DirtyEntry]) -> tuple[str, ...]:
    """Choose a stash mode for exact file paths before Git can change the index."""
    tracked = [entry.path for entry in entries if entry.index_status != "?"]
    if len(tracked) == len(entries):
        return ()
    if tracked and _git(
        root,
        "ls-files",
        "--cached",
        "--ignored",
        "--exclude-standard",
        "-z",
        "--",
        *tracked,
    ):
        # With -u Git can create the stash and stage its contents before
        # refusing a tracked path under an ignored directory. -a handles that
        # path. The caller supplies only literal, individually selected files.
        return ("--all",)
    return ("--include-untracked",)


def _git_dirty_entries(project_root: Path) -> tuple[_DirtyEntry, ...]:
    _git(project_root, "rev-parse", "--is-inside-work-tree")
    output = _git(
        project_root,
        "status",
        "--porcelain=v1",
        "-z",
        # Preserve both paths of a staged rename as separate index changes.
        "--no-renames",
        "--untracked-files=all",
    )
    entries: list[_DirtyEntry] = []
    for item in output.split("\0"):
        if len(item) < 4:
            continue
        index_status = item[0]
        worktree_status = item[1]
        # Porcelain already uses Git path separators. A backslash in this
        # NUL-delimited output can be part of a real filename on POSIX.
        path = item[3:]
        entries.append(_DirtyEntry(index_status, worktree_status, path))
    return tuple(entries)


def _git_stash_list(project_root: Path) -> tuple[str, ...]:
    output = _git(project_root, "stash", "list")
    return tuple(line for line in output.splitlines() if line.strip())


def _git_stash_entries(project_root: Path) -> tuple[_StashEntry, ...]:
    output = _git(project_root, "stash", "list", "--format=%H%x09%gd%x09%gs")
    entries: list[_StashEntry] = []
    for line in output.splitlines():
        parts = line.split("\t", maxsplit=2)
        if len(parts) == 3:
            entries.append(_StashEntry(parts[0], parts[1], parts[2]))
    return tuple(entries)


def _created_stash_entry(
    project_root: Path, message: str, before_hashes: set[str]
) -> _StashEntry | None:
    matches = [
        entry
        for entry in _git_stash_entries(project_root)
        if message in entry.subject and entry.commit_hash not in before_hashes
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def _stash_ref_for_hash(project_root: Path, commit_hash: str) -> str | None:
    for entry in _git_stash_entries(project_root):
        if entry.commit_hash == commit_hash:
            return entry.ref
    return None


def _restore_stash_entry(
    project_root: Path,
    stash_hash: str,
    target_paths: tuple[str, ...],
    target_modes: dict[str, int],
) -> None:
    _apply_stash_entry(project_root, stash_hash, target_paths, target_modes)
    _drop_stash_entry(project_root, stash_hash)


def _apply_stash_entry(
    project_root: Path,
    stash_hash: str,
    target_paths: tuple[str, ...],
    target_modes: dict[str, int],
) -> None:
    """Apply a targeted stash while retaining it for possible recovery."""
    dirty_target_paths = sorted(
        entry.path
        for entry in _git_dirty_entries(project_root)
        if entry.path in set(target_paths)
    )
    if dirty_target_paths:
        raise _GitCommandError(
            "--stash-implementation cannot restore because validation dirtied "
            "target path(s): " + ", ".join(dirty_target_paths)
        )
    _git(project_root, "stash", "apply", "--quiet", stash_hash)
    _restore_stash_target_modes(project_root, target_modes)


def _drop_stash_entry(project_root: Path, stash_hash: str) -> None:
    """Drop the exact MAID-created stash after its state is safely restored."""
    stash_ref = _stash_ref_for_hash(project_root, stash_hash)
    if stash_ref is None:
        raise _GitCommandError(
            "--stash-implementation restored changes but could not find the "
            "created stash entry to drop."
        )
    _git(project_root, "stash", "drop", "--quiet", stash_ref)


def _recover_applied_stash_entry(
    project_root: Path,
    stash_hash: str,
    target_paths: tuple[str, ...],
    target_modes: dict[str, int],
) -> None:
    """Reconstruct pre-validation target state from a retained applied stash."""
    tracked_output = _git(project_root, "ls-files", "-z", "--", *target_paths)
    tracked_paths = {path for path in tracked_output.split("\0") if path}
    untracked_paths = sorted(set(target_paths) - tracked_paths)
    if tracked_paths:
        _git(
            project_root,
            "restore",
            "--source=HEAD",
            "--worktree",
            "--",
            *sorted(tracked_paths),
        )
    if untracked_paths:
        _git(project_root, "clean", "-f", "-d", "--", *untracked_paths)
    _git(project_root, "stash", "apply", "--quiet", stash_hash)
    _restore_stash_target_modes(project_root, target_modes)
    _drop_stash_entry(project_root, stash_hash)


def _stash_target_modes(
    project_root: Path, target_paths: tuple[str, ...]
) -> dict[str, int]:
    """Capture full regular-file modes that Git stash does not preserve."""
    modes: dict[str, int] = {}
    for path in target_paths:
        target = project_root / path
        try:
            metadata = target.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(metadata.st_mode):
            modes[path] = stat.S_IMODE(metadata.st_mode)
    return modes


def _restore_stash_target_modes(
    project_root: Path, target_modes: dict[str, int]
) -> None:
    """Restore full pre-stash regular-file permissions after applying a stash."""
    for path, mode in target_modes.items():
        target = project_root / path
        if target.is_file() and not target.is_symlink():
            target.chmod(mode)


def _stash_target_fingerprint(path: Path) -> tuple[object, ...]:
    """Fingerprint target existence, file kind, mode, and logical content."""
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return ("missing",)
    file_kind = stat.S_IFMT(metadata.st_mode)
    mode = stat.S_IMODE(metadata.st_mode)
    if stat.S_ISLNK(metadata.st_mode):
        return (file_kind, mode, os.readlink(path))
    if stat.S_ISREG(metadata.st_mode):
        return (file_kind, mode, hashlib.sha256(path.read_bytes()).hexdigest())
    return (file_kind, mode)


def _project_relative(path: Path, project_root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(project_root).resolve()).as_posix()
    except ValueError:
        return str(path).replace("\\", "/")


def _behavioral_test_paths_for_revise(manifest) -> set[str]:
    from maid_runner.core.manifest import _is_test_file
    from maid_runner.core.types import ArtifactKind

    candidates = {
        path.replace("\\", "/")
        for path in set(manifest.files_read) | manifest.all_writable_paths
    }
    paths = {path for path in candidates if _is_test_file(path)}
    paths.update(
        normalized_path
        for fs in manifest.all_file_specs
        for normalized_path in [fs.path.replace("\\", "/")]
        if any(artifact.kind == ArtifactKind.TEST_FUNCTION for artifact in fs.artifacts)
    )
    return paths


def _current_sibling_read_context(
    project_root: Path,
    manifest_path: Path,
    manifest,
    dirty_entries: tuple[_DirtyEntry, ...],
    read_stash_paths: set[str],
) -> dict[str, tuple[object, ...]]:
    """Retain only explicitly pending, verified sibling implementation inputs."""
    from maid_runner.core.chain import ManifestChain, _discover_manifest_files
    from maid_runner.core.plan_lock import (
        PlanLock,
        _PlanLockLoadError,
        _behavioral_test_paths,
        _load_locked_contract,
        default_plan_lock_path,
        manifest_hash_matches,
        test_hash_matches,
    )

    dirty_paths = {entry.path for entry in dirty_entries}
    writable_paths = {path.replace("\\", "/") for path in manifest.all_writable_paths}
    dirty_read_paths = read_stash_paths & dirty_paths
    dirty_read_paths.update(
        path
        for path in read_stash_paths
        if (project_root / path).is_dir()
        and any(dirty.startswith(path.rstrip("/") + "/") for dirty in dirty_paths)
    )
    candidates = dirty_read_paths - writable_paths
    if not candidates:
        return {}
    from maid_runner.core.config import load_config

    configured_dir = Path(load_config(project_root).manifest_dir)
    manifest_dir = (
        configured_dir
        if configured_dir.is_absolute()
        else project_root / configured_dir
    )
    if not manifest_path.resolve().is_relative_to(manifest_dir.resolve()):
        manifest_dir = manifest_path.parent
    chain = ManifestChain(manifest_dir, project_root)
    manifest_entries = _discover_manifest_files(manifest_dir)
    current_manifest = _project_relative(manifest_path, project_root)
    claims = {path: [] for path in candidates}
    for owner in chain.active_manifests():
        owner_manifest = _project_relative(Path(owner.source_path), project_root)
        if owner_manifest == current_manifest:
            continue
        # Snapshot inventory and read context are not current task ownership.
        owned_paths = {
            spec.path.replace("\\", "/")
            for spec in (
                *owner.files_create,
                *owner.files_edit,
                *owner.files_scope,
                *owner.files_delete,
            )
        }
        owned_candidates = candidates & owned_paths
        if not owned_candidates:
            continue
        owner_lock = default_plan_lock_path(project_root, owner.slug)
        lock_relative = _project_relative(owner_lock, project_root)
        lexical_entries = [
            entry
            for entry in manifest_entries
            if entry.resolve() == Path(owner.source_path)
        ]
        lexical_dirty = any(
            entry.absolute().relative_to(project_root.absolute()).as_posix()
            in dirty_paths
            for entry in lexical_entries
            if entry.absolute().is_relative_to(project_root.absolute())
        )
        if (
            owner_manifest not in dirty_paths
            and lock_relative not in dirty_paths
            and not lexical_dirty
        ):
            continue
        for entry in lexical_entries:
            _require_regular_sibling_context(entry, project_root)
        for path in owned_candidates:
            claims[path].append((owner, owner_manifest, owner_lock, lock_relative))

    context: dict[str, tuple[object, ...]] = {}
    for path, owners in sorted(claims.items()):
        if not owners:
            continue  # Preserve historical and unowned legacy wiring behavior.
        guidance = (
            f"--stash-implementation cannot establish current sibling ownership "
            f"for {path}. Reconcile or re-lock the sibling contract, or declare "
            "active implementation wiring under files.scope."
        )
        if len(owners) != 1:
            raise ValueError(guidance + " Competing current ownership claims.")
        owner, owner_manifest, owner_lock, lock_relative = owners[0]
        try:
            _require_regular_sibling_context(Path(owner.source_path), project_root)
            for input_path in (path, owner_manifest, lock_relative):
                _require_regular_sibling_context(
                    project_root / input_path, project_root
                )
                context.setdefault(
                    input_path, _stash_target_fingerprint(project_root / input_path)
                )
            lock = PlanLock.load(owner_lock)
            test_paths = set(_behavioral_test_paths(owner, project_root))
            for test_path in sorted(test_paths):
                _require_regular_sibling_context(project_root / test_path, project_root)
                context.setdefault(
                    test_path, _stash_target_fingerprint(project_root / test_path)
                )
            evidence_class = _preservable_evidence_class(
                lock.red_evidence,
                lock.legacy_baseline,
                owner_lock,
                project_root=project_root,
                behavioral_test_files=lock.test_hashes,
            )
            evidence = (
                lock.legacy_baseline
                if evidence_class == "legacy-baseline"
                else lock.red_evidence
            )
            valid = (
                lock.manifest_path == owner_manifest
                and manifest_hash_matches(lock.manifest_hash, Path(owner.source_path))
                and bool(test_paths)
                and set(lock.test_hashes) == test_paths
                and all(
                    test_hash_matches(lock.test_hashes[test], project_root / test)
                    for test in test_paths
                )
                and evidence_class in {"red", "legacy-baseline"}
                and _preserved_evidence_commands_match_manifest(
                    evidence, Path(owner.source_path), _load_locked_contract(owner_lock)
                )
            )
        except (OSError, ValueError, _PlanLockLoadError) as exc:
            raise ValueError(guidance + f" {exc}") from exc
        if not valid:
            raise ValueError(guidance)
    _ensure_sibling_read_context_unchanged(project_root, context)
    return context


def _require_regular_sibling_context(path: Path, project_root: Path) -> None:
    # Retained inputs are consumed by commands outside our stash. Reject links
    # rather than claiming that fingerprinting their link text pins backing data.
    current = path.absolute()
    root = project_root.absolute()
    while current != root and current != current.parent:
        if current.is_symlink():
            raise ValueError(
                "--stash-implementation cannot retain symlink-backed sibling "
                f"context: {path}. Use regular files and re-lock the sibling contract."
            )
        current = current.parent
    if not path.is_file():
        raise ValueError(
            "--stash-implementation requires an existing regular file for "
            f"retained sibling context: {path}. Reconcile the sibling contract."
        )


def _ensure_sibling_read_context_unchanged(
    project_root: Path, context: dict[str, tuple[object, ...]]
) -> None:
    changed = []
    for path, fingerprint in context.items():
        try:
            _require_regular_sibling_context(project_root / path, project_root)
            unchanged = _stash_target_fingerprint(project_root / path) == fingerprint
        except ValueError:
            unchanged = False
        if not unchanged:
            changed.append(path)
    if changed:
        raise _GitCommandError(
            "--stash-implementation refuses to save because retained read-only "
            "sibling context changed: "
            + ", ".join(sorted(changed))
            + ". Concurrent context changes were not overwritten."
        )


def _same_task_lifecycle_dirty_paths(
    project_root: Path, manifest_path: Path, dirty_entries: tuple[_DirtyEntry, ...]
) -> set[str]:
    manifest_rel = _project_relative(manifest_path, project_root)
    paths: set[str] = set()
    for entry in dirty_entries:
        if _is_matching_active_manifest_marker(project_root, manifest_rel, entry):
            paths.add(entry.path)
        if _is_matching_promoted_draft_deletion(project_root, manifest_rel, entry):
            paths.add(entry.path)
    return paths


def _is_matching_active_manifest_marker(
    project_root: Path, manifest_rel: str, entry: _DirtyEntry
) -> bool:
    if entry.path != ".maid/active-manifest":
        return False
    if entry.index_status not in (" ", "?"):
        return False
    marker_path = project_root / entry.path
    if not marker_path.is_file():
        return False
    try:
        first_line = marker_path.read_text().splitlines()[0].strip()
    except (IndexError, OSError, UnicodeDecodeError):
        return False
    return first_line == manifest_rel


def _is_matching_promoted_draft_deletion(
    project_root: Path, manifest_rel: str, entry: _DirtyEntry
) -> bool:
    manifest_parts = Path(manifest_rel).parts
    if len(manifest_parts) != 2 or manifest_parts[0] != "manifests":
        return False
    expected_draft = f"manifests/drafts/{manifest_parts[1]}"
    if entry.path != expected_draft:
        return False
    if entry.index_status != " " or entry.worktree_status != "D":
        return False
    return (project_root / manifest_rel).is_file() and not (
        project_root / entry.path
    ).exists()


def _contract_hashes_for_stash_revise(
    project_root: Path, manifest_path: Path, behavioral_test_paths: set[str]
) -> dict[str, str | None]:
    from maid_runner.core.plan_lock import compute_behavioral_test_hash

    paths = {_project_relative(manifest_path, project_root)}
    paths.update(behavioral_test_paths)
    hashes: dict[str, str | None] = {}
    for rel_path in sorted(paths):
        full_path = project_root / rel_path
        hashes[rel_path] = (
            compute_behavioral_test_hash(full_path) if full_path.exists() else None
        )
    return hashes


class _PlanContext:
    """Resolved paths shared by all plan subcommands."""

    def __init__(self, manifest_path: Path, project_root: Path, json_mode: bool):
        from maid_runner.core.manifest import slug_from_path
        from maid_runner.core.plan_lock import default_plan_lock_path

        self.manifest_path = manifest_path
        self.project_root = project_root
        self.json_mode = json_mode
        self.slug = slug_from_path(manifest_path)
        self.lock_path = default_plan_lock_path(project_root, self.slug)

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "_PlanContext":
        return cls(
            manifest_path=Path(args.manifest_path),
            project_root=Path(getattr(args, "project_root", ".")),
            json_mode=bool(getattr(args, "json", False)),
        )
