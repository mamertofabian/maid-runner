"""Read-only projection of verification evidence for a selected manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from dataclasses import replace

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
from ._format import _format_obligations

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
    matches = [m for m in active if Path(m.source_path).resolve() == path]
    if len(matches) != 1 or sum(m.slug == matches[0].slug for m in active) != 1:
        raise ValueError("Expected one active manifest")
    selected = replace(matches[0], source_path=path.relative_to(root).as_posix())
    # A repository stage can depend on any active command. Include even
    # excluded commands conservatively so replay needs no Git task query.
    commands = tuple(cmd for m in active for cmd in m.validate_commands)
    return selected, commands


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


def _plan(manifest, options):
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
    tools = {sys.executable}
    for command in commands:
        resolved = _tool_paths(_resolve_command(command))
        if not resolved:
            return None
        tools.update(resolved)
    environment = _test_command_environment()
    return _digest(
        [
            __version__,
            sys.version,
            files,
            manifest.source_path,
            _file_hash(Path(manifest.source_path)),
            environment,
            {p: _file_hash(Path(p)) for p in tools},
        ]
    )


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


def _payload(manifest, options, rows, fingerprint, success=None):
    data = dict(
        version=1,
        manifest=manifest.source_path,
        plan=options,
        records=[_record(row) for row in rows],
        counts={s: sum(r.status == s for r in rows) for s in _STATUSES},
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

        self.manifest, self.commands = _select(args.manifest_dir, args.obligations)
        self.fail_fast = getattr(args, "fail_fast", True)
        self.options = _options(args)
        self.options["worktree_scope"] |= _git_metadata_available(Path.cwd())
        self.coverage = self.knockout = None
        self.expected = _plan(self.manifest, self.options)
        self.before = _fingerprint(self.manifest, self.commands)

    def select(self, paths):
        if paths is not None:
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
        )
        return _format_obligations(payload, json_mode, summary.success)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def _read(path, manifest, commands):
    envelope = json.loads(path.read_text(), object_pairs_hook=_unique)
    if (
        not isinstance(envelope, dict)
        or set(envelope) != {"success", "obligations"}
        or type(envelope["success"]) is not bool
    ):
        raise ValueError("Invalid verify envelope")
    report = envelope["obligations"]
    options = report["plan"]
    planned = _plan(manifest, options)
    fingerprint = _fingerprint(manifest, commands)
    if not fingerprint:
        raise ValueError("Cannot establish freshness")
    rows = []
    for row, saved in zip(planned, report["records"], strict=True):
        status = saved["status"]
        if row.status == "skipped" and status != "skipped":
            raise ValueError("Invalid selection")
        if saved["source"] not in (
            None,
            "plan",
            row.rule,
            "artifact_coverage",
            "tests",
            "knockout",
        ) or saved["diagnostic"] not in (
            None,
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
    # A skipped gate can have success=True on verify and still be unmet
    # for inspection. Bind the producer verdict separately from inspection.
    expected = _payload(manifest, options, rows, fingerprint, envelope["success"])
    if _digest(expected) != _digest(report):
        raise ValueError("Inconsistent or stale report")
    return expected


def cmd_obligations(args: argparse.Namespace) -> int:
    """Inspect one manifest without executing any validation commands."""
    try:
        manifest, commands = _select(args.manifest_dir, args.manifest)
        if args.report is not None:
            if not Path(args.report).is_file():
                return _invalid(args)
            data = _read(Path(args.report), manifest, commands)
        else:
            options = _options(args)
            options["worktree_scope"] = any(
                (p / ".git").exists() for p in (Path.cwd(), *Path.cwd().parents)
            )
            data = _payload(manifest, options, _plan(manifest, options), None)
        ok = all(
            not r["required"] or r["status"] == "satisfied" for r in data["records"]
        )
        print(_format_obligations(data, args.json, ok))
        return 0 if ok else 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, IndexError):
        return _invalid(args)
