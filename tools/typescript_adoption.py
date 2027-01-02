"""TypeScript workloads for ``tools.measure_semantic_adoption``.

Each workload is compared with the first release that supported it. A separate
untimed calibration records what MAID really sent to its Node worker, and a
plain build of the same project repeats those cases outside MAID.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time
from typing import Any

import yaml

from maid_runner.core.chain import ManifestChain
from tools import semantic_parity, sveltekit_pricing
from tools import measure_semantic_adoption as shared
from tools.measure_semantic_adoption import (
    _Context,
    _Invalid,
    _Suite,
    _Unavailable,
    _Workload,
    _files,
    _identity,
    _require,
    _write,
)

_FIRST = "5ed31b25628d46c7c1a8ee33b5a7d1e9a52b00a3"
_SAMPLED = "2c19ee76064c492fb8c6de999b40fe70683a3953"
_MUTATING = "88e1e58858c73ee2c17e90c027ac317e0c342009"
_GRAPH = "1b9b29d48a71aa51c985786eb706cc95e2f5b5df"
_APPLICATION = "97a4dfe924409b78698f1036226471d7f6b7e99f"
_BASELINES = {
    **dict.fromkeys(("validate", "assess", "handoff", "deep", "maximum"), _FIRST),
    **dict.fromkeys(("generated", "replay"), _SAMPLED),
    **dict.fromkeys(("withdrawal", "transition"), _MUTATING),
    **dict.fromkeys(("graph", "consumers"), _GRAPH),
    "kit": _APPLICATION,
}
_CONTROLS = ("interior", "mixed", "boundary", "freshness")
_SMOKE = ("maximum", "generated", "replay", "withdrawal", "transition")
# These run cases, so their streams are captured and repeated natively.
_CALIBRATED = ("handoff", "deep", *_SMOKE, "interior")
_PACKAGES = shared._ROOT / "node_modules"
_KIT = shared._ROOT / "tests/fixtures/sveltekit-pricing/node_modules"

_MATH = "manifests/math.manifest.yaml"
_BANK = "manifests/bank.manifest.yaml"
_PROVIDER = "manifests/provider.manifest.yaml"
_CONSUMER = "manifests/consumer.manifest.yaml"
_FLAGS = ("--no-changed-scope",)
_APPROVED = ("--require-plan-lock", "--require-red-evidence", "--packet")
_COMMANDS: dict[str, tuple[str, ...]] = {
    "validate": ("validate", "--json"),
    "assess": ("assess", "--since", "HEAD"),
    "handoff": ("verify", "--profile", "handoff", *_FLAGS, "--json"),
    "deep": ("verify", "--profile", "deep", *_FLAGS, "--json"),
    "maximum": ("verify", *_FLAGS, "--json"),
    "generated": ("verify", *_FLAGS, "--json"),
    "replay": ("replay", "<counterexample>", "--json"),
    "withdrawal": ("verify", *_FLAGS, "--json"),
    "transition": ("replay", "<counterexample>", "--json"),
    "graph": ("assess", "--since", "HEAD", "--json"),
    "consumers": (
        *("verify", "--profile", "handoff", "--file-tracking-scope", "task"),
        *("--since", "HEAD", "--json"),
    ),
    "kit": ("verify", "--profile", "handoff", "--since", "HEAD", "--json"),
    "interior": ("verify", *_FLAGS, *_APPROVED, "--json"),
    "mixed": ("assess", "--since", "HEAD", "--json"),
    "boundary": ("verify", "--profile", "handoff", "--since", "HEAD", "--json"),
    "freshness": ("verify", *_FLAGS, "--keep-going", "--json"),
}
_LOCKED = ("handoff", "deep", "replay", "transition", "interior")
_PACKETS = {"replay": "lower-a", "transition": "owner-fixed"}
_NONE = {"worker": 0, "compiler": 0, "graph": 0}
_CHECK = {"worker": 1, "compiler": 2, "graph": 0}
_COMPARED_GRAPH = {"worker": 0, "compiler": 0, "graph": 2}
_LAUNCHES = {
    **dict.fromkeys(("validate", "assess", "kit"), _NONE),
    **dict.fromkeys(("handoff", "deep", *_SMOKE), _CHECK),
    **dict.fromkeys(("graph", "consumers"), _COMPARED_GRAPH),
}

# Extra work since the baselines with a known cause, accepted by the maintainer.
# These are limits, not targets. Anything above them, or any other increase, fails.
_CEILINGS = {
    "assess": {"full_scans": 3, "process_starts": 26},
    "handoff": {"full_scans": 6},
}
_REASONS = {
    "full_scans": "impact tracing binds the fallback owners to one unchanged tree",
    "process_starts": "both sides of the TypeScript sources are read through git",
}

_PASSED = ["schema", "behavioral", "implementation"]
_CONSUMED = [
    *(*_PASSED, "coherence", "file_tracking", "plan_lock"),
    *("worktree_scope", "changed_scope", "tests"),
]
_SIX = [f"manifests/{name}.manifest.yaml" for name in "abcdep"]
_SEVEN = [*_SIX, "manifests/u.manifest.yaml"]
_NARROW = {"owners": _SIX, "full_scope": False, "widened": []}
_INCOMPLETE = ["incomplete-dependency-graph"]
_WIDE = {"owners": _SEVEN, "full_scope": True, "widened": _INCOMPLETE}
_BOTH = {"owners": [_CONSUMER, _PROVIDER], "full_scope": True, "widened": _INCOMPLETE}


def _expected(name, full):
    """Exit status and facts that both runners must report."""
    count = 65536 if full else 1024
    whole = {
        "population": "exhaustive",
        "candidates": count,
        "eligible": count,
        "excluded": 0,
        "checked": count,
    }
    satisfied = {"skipped": 0, "status": "satisfied", "checked": count, "violating": 0}
    return {
        "validate": (0, {"passed": 1, "failed": 0}),
        "assess": (0, {"changed_paths": 0, "profile": "handoff"}),
        "handoff": (
            0,
            {
                "passed": [
                    *(*_PASSED, "coherence", "file_tracking", "plan_lock", "tests")
                ],
                **satisfied,
            },
        ),
        "deep": (
            0,
            {
                "passed": [
                    *(*_PASSED, "artifact_coverage", "knockout", "coherence"),
                    *("file_tracking", "tests"),
                ],
                **satisfied,
            },
        ),
        "maximum": (
            1,
            {
                **whole,
                "status": "failed",
                "violating": 256,
                "rules": {"lower-a": 256, "lower-b": 255, "member": 255},
            },
        ),
        "generated": (
            1,
            {
                "population": "sampled",
                "status": "failed",
                "attempts": 1,
                "rejected": 0,
                "eligible": 1,
                "distinct": 1,
                "failed": ["lower-a", "member"],
            },
        ),
        "replay": (
            0,
            {
                "population": "selected",
                "property_id": "lower-a",
                "inputs": [42, -100],
                "actual": 42,
                "status": "satisfied",
            },
        ),
        "withdrawal": (
            1,
            {
                "population": "exhaustive",
                "status": "failed",
                "candidates": 40,
                "eligible": 12,
                "excluded": 28,
                "checked": 12,
                "violating": 6,
                "rules": {
                    "accepted": 0,
                    "debit": 0,
                    "owner-fixed": 6,
                    "return-shape": 0,
                    "state-shape": 0,
                },
            },
        ),
        "transition": (
            0,
            {
                "population": "selected",
                "property_id": "owner-fixed",
                "initial": [1, 7],
                "arguments": [1],
                "final": [0, 7],
                "result": True,
                "status": "satisfied",
            },
        ),
        "graph": (0, _NARROW),
        "consumers": (0, {**_NARROW, "passed": _CONSUMED}),
        "kit": (0, {**_BOTH, "passed": _CONSUMED}),
        "interior": (
            1,
            {
                "population": "sampled",
                "status": "failed",
                "attempts": 11,
                "rejected": 3,
                "eligible": 8,
                "distinct": 8,
                "failed": ["lower-a", "member"],
            },
        ),
        "mixed": (
            0,
            {
                "owners": [_MATH, "manifests/z.manifest.yaml"],
                "full_scope": True,
                "widened": _INCOMPLETE,
            },
        ),
        "boundary": (1, _BOTH),
        "freshness": (0, {"status": "satisfied", "checked": 1024, "violating": 0}),
    }[name]


# Runs the ordinary command line and records what crosses the worker boundary.
# Every value passes through unchanged, and nothing here is timed.
_CALIBRATE = r"""
from contextlib import contextmanager
from importlib import import_module
import json, sys
out = open(sys.argv.pop(1), "w")
number, phases, packets, totals = 0, [], [], {}
def emit(kind, **data):
    global number
    row = dict(n=number, kind=kind, phase=phases[0] if phases else None, **data)
    totals[kind] = totals.get(kind, 0) + 1
    out.write(json.dumps(row) + "\n")
    out.flush()
    number += 1
def module(name):
    try:
        return import_module("maid_runner.core." + name)
    except ImportError:
        return None  # An older release without this feature.
worker = module("typescript_worker")
launch, read = worker._launch, worker._read_results
def observed_launch(root, command, *args):
    mode = "probes" if str(command[-1]) == "reduce" else "batch"
    emit("launch", mode=mode)
    result = launch(root, command, *args)
    emit("landed", mode=mode)
    return result
def observed_read(path, header, *args):
    # A probe request is consumed by the worker, so use the packet as sent.
    request = path.with_name("request")
    sent = json.loads(request.read_bytes() if request.exists() else packets[-1])
    reply = json.loads(path.read_bytes())
    result = read(path, header, *args)
    emit("exchange", nonces=[sent["nonce"], reply["nonce"]],
         first=sent.get("first", 0), count=header["count"],
         request=sent["rows"], response=reply["rows"])
    return result
worker._launch, worker._read_results = observed_launch, observed_read
if hasattr(worker, "_request"):
    prepare = worker._request
    def observed_request(*args, **options):
        header, packet = prepare(*args, **options)
        packets[:] = [packet]
        return header, packet
    worker._request = observed_request
def label(name, function, phase, session=False):
    place = module(name)
    original = getattr(place, function, None)
    if original is None:
        return
    @contextmanager
    def marked():
        phases.append(phase)
        try:
            yield
        finally:
            phases.pop()
    def call(*args, **options):
        with marked():
            return original(*args, **options)
    @contextmanager
    def held(*args, **options):
        with marked(), original(*args, **options) as value:
            yield value
    setattr(place, function, held if session else call)
label("typescript_evidence", "run_typescript_cases", "exhaustive")
label("typescript_transition_evidence", "_transition_cases", "exhaustive")
label("typescript_transition_evidence", "_observe_selected", "replay")
label("typescript_generation", "run_typescript_cases", "draws")
label("typescript_counterexamples", "run_typescript_cases", "reproduction")
label("typescript_counterexamples", "_transition_cases", "reproduction")
label("typescript_counterexamples", "_probe_session", "reduction", session=True)
label("typescript_replay", "run_typescript_cases", "replay")
sampling = module("typescript_generation")
if sampling:
    draws = sampling._draws
    def observed_draws(*args, **options):
        for rows in draws(*args, **options):
            emit("drawn", rows=rows)
            yield rows
    sampling._draws = observed_draws
from maid_runner.cli.commands._main import main
code = main(sys.argv[1:])
emit("finished", exit=code, totals=dict(totals))
sys.exit(code)
"""
# Repeats captured inputs in plain Node, without any MAID code.
_NATIVE = r"""
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const [module, name, capture, output, layout] = process.argv.slice(2);
const target = (await import(pathToFileURL(module)))[name];
const fields = JSON.parse(layout);
const decode = ([kind, value]) => kind === 'i' ? Number(value) : value;
const encode = v => typeof v === 'boolean' ? ['b', v]
  : Number.isSafeInteger(v) && !Object.is(v, -0) ? ['i', String(v)] : ['invalid'];
function run(wire) {
  const args = wire.map(decode);
  if (!fields.length) return encode(target(...args));
  const record = Object.fromEntries(fields.map((key, i) => [key, args[i]]));
  let value;
  try {
    value = target(record, ...args.slice(fields.length));
  } catch {
    return [fields.map(() => ['invalid']), ['invalid'], 'exception'];
  }
  const plain = Object.keys(record).every(key => fields.includes(key));
  return [fields.map(key => encode(record[key])), encode(value),
    plain ? 'ok' : 'invalid-structure'];
}
const results = [];
for (const line of fs.readFileSync(capture, 'utf8').split('\n')) {
  if (!line) continue;
  const row = JSON.parse(line);
  if (row.kind === 'exchange') results.push(...row.request.map(([, args]) => run(args)));
}
fs.writeFileSync(output, JSON.stringify(results));
"""


def typescript_baselines() -> dict[str, str]:
    """Map each compared workload to the first release that supported it."""
    return dict(_BASELINES)


def _revisions(names):
    chosen = {_BASELINES.get(name) for name in names}
    if "interior" in names:
        chosen.add(_SAMPLED)
    return sorted(chosen - {None})


def _package(folder, name):
    try:
        return json.loads((folder / name / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return None


class _TypeScriptContext(_Context):
    tools: tuple[str, ...] = (*shared._TOOLS, "node", "npx")
    node = True
    # Test runners end their workers with a signal. strace mentions such an end
    # only for signals that it reports. Filtering in the kernel keeps the worker
    # clear of its deadline, because only recorded calls stop it.
    trace_flags = ("--seccomp-bpf", "-e", "signal=all", "-s", "400")

    def __init__(self, scratch, report, repeat, full):
        if not shutil.which("node") or not shutil.which("npx"):
            raise _Unavailable("missing-node")
        if platform.machine() not in ("x86_64", "aarch64"):
            raise _Unavailable("unsupported-host")
        if not all(_package(_PACKAGES, name) for name in ("typescript", "vitest")):
            raise _Unavailable("missing-packages")
        super().__init__(scratch, report, repeat, full)
        _write(
            scratch,
            {"launcher/calibrate.py": _CALIBRATE, "native.mjs": _NATIVE},
        )
        self.runners = scratch / "runners"
        self.snapshots["candidate"] = self.runners / "candidate"
        self.revision: dict[str, str] = {}
        self.stock: dict[Path, tuple[Path, str]] = {}
        # graph and consumers check one project, which is slow to approve.
        self.graphs: dict[str, tuple[Path, Any]] = {}
        report.update(
            ceilings=_CEILINGS,
            baselines={},
            calibrations=[],
            native=[],
            controls=[],
            excluded=[],
        )

    def env(self, runner):
        return {
            **super().env(runner),
            "npm_config_offline": "true",
            "npm_config_update_notifier": "false",
            "NO_COLOR": "1",
        }

    def use(self, revision):
        """Make one exported release the baseline of the next workload."""
        folder = self.runners / revision / "baseline"
        self.snapshots["baseline"] = folder
        self.content["baseline"] = self.content[revision]
        self.revision["baseline"] = revision

    def packages(self, source):
        """Copy an installed tree once without its caches and identify it."""
        if source not in self.stock:
            target = self.scratch / "packages" / str(len(self.stock)) / "node_modules"
            shutil.copytree(
                source,
                target,
                symlinks=True,
                ignore=shutil.ignore_patterns(".vite", ".vite-temp", ".cache"),
            )
            self.stock[source] = target, _identity(_files(target))
        return self.stock[source]

    def launches(self, calls, parents):
        """Sort started programs by purpose, once per process.

        A supervisor repeats the command it supervises in its own arguments, so
        it is recognized first. Test commands own every process below them.
        """
        kinds: dict[str, str] = {}
        tests = set()
        for pid, text in calls:
            if not text.startswith("execve(") or not text.endswith(" = 0"):
                continue
            path, *words = (word for word in _WORD.findall(text))
            name = os.path.basename(path)
            if name.startswith("python"):
                if "-c" in words and words[words.index("-c") + 1].startswith(
                    _SUPERVISOR
                ):
                    kinds[pid] = "supervisor"
            elif name == "npx":
                tests.add(pid)
            elif name == "node" or (words and os.path.basename(words[0]) == "node"):
                kinds[pid] = _purpose(words)

        def tested(pid):
            seen = set()
            while pid and pid not in seen:
                if pid in tests:
                    return True
                seen.add(pid)
                pid = parents.get(pid)
            return False

        counts = dict.fromkeys(
            ("worker", "compiler", "graph", "supervisor", "test", "other"), 0
        )
        for pid, kind in kinds.items():
            counts["test" if kind != "supervisor" and tested(pid) else kind] += 1
        return {"launches": counts}


_WORD = re.compile(r'"((?:[^"\\]|\\.)*)"')


# The start of the packaged supervisor program, as strace prints it.
_SUPERVISOR = r"\nimport ctypes\nimport json\nimport os\nimport signal"


def _purpose(words):
    if "--impact" in words:
        return "graph"
    if any(word.endswith("/ts_semantic_worker.cjs") for word in words):
        return "worker"
    if any(word.endswith("/ts_semantic_compiler.cjs") for word in words):
        return "compiler"
    if any(word.endswith("/bin/tsc") for word in words) and any(
        "/maid-ts-compile-" in word for word in words
    ):
        return "compiler"
    return "other"


def _prepare_runners(ctx, names):
    revisions = _revisions(names)
    folders = {}
    for revision in revisions:
        folders[revision] = ctx.runners / revision / "baseline"
        shared._export_runner(ctx, revision, folders[revision])
    folders["candidate"] = ctx.snapshots["candidate"]
    shared._copy_checkout(folders["candidate"], "maid_runner")
    shared._compiled(folders.values())
    for name, folder in folders.items():
        files = _files(folder, "__pycache__")
        ctx.content[name] = _identity(files)
        entry = (
            shared._candidate(ctx.content[name])
            if name == "candidate"
            else {"revision": name, "content": ctx.content[name]}
        )
        entry["helpers"] = {
            Path(path).name: digest
            for path, digest in files.items()
            if path.endswith(".cjs")
        }
        ctx.report["runners"][name] = entry
    ctx.revision["candidate"] = ctx.report["runners"]["candidate"]["revision"]


# --- input projects --------------------------------------------------------


def _maximum(full):
    """The faulty maximum. Its first support predates disclosed inputs."""
    files = semantic_parity.typescript_parity_project("maximum")
    plan = yaml.safe_load(files[_MATH])
    contract = plan["files"]["create"][0]["artifacts"][0]["contract"]
    contract.pop("counterexample_inputs", None)
    if not full:
        contract["domains"]["a"] = {"min": 40, "max": 43}
    files[_MATH] = yaml.safe_dump(plan, sort_keys=False)
    return files


def _interior():
    files = semantic_parity.typescript_parity_project("generated")
    plan = yaml.safe_load(files[_MATH])
    contract = plan["files"]["create"][0]["artifacts"][0]["contract"]
    contract["domains"] = {"a": {"min": 40, "max": 43}, "b": {"min": -100, "max": -5}}
    contract["requires"] = ["b <= -20"]
    contract["generation"] = {
        "seed": 7,
        "examples": 20,
        "max_attempts": 80,
        "shrink_steps": 25,
    }
    files[_MATH] = yaml.safe_dump(plan, sort_keys=False)
    return files


_IGNORED = "node_modules/\n.maid/\n__pycache__/\n"
_WRONG_PRICE = (
    "export function price(subtotal: number, member: boolean): number { return -1; }\n"
)


def _owner(name):
    return f"manifests/{name}.manifest.yaml"


def _identity_source(name, value="x", imports=""):
    return f"{imports}export function {name}(x: number): number {{ return {value}; }}\n"


def _graph_files():
    """Seven owners. All but u reach p, partly by imports and partly by reads."""
    tools = {"typescript": "5.9.3", "vitest": "4.1.7"}
    lock = json.loads((shared._ROOT / "package-lock.json").read_text())
    lock["name"] = "fixture"
    lock["packages"][""] = {"name": "fixture", "devDependencies": tools}
    files = {
        ".gitignore": _IGNORED,
        "package.json": json.dumps(
            {
                "name": "fixture",
                "private": True,
                "type": "module",
                "devDependencies": tools,
            }
        ),
        "package-lock.json": json.dumps(lock),
        "tsconfig.json": json.dumps(
            {
                "compilerOptions": {
                    "target": "ES2022",
                    "module": "NodeNext",
                    "moduleResolution": "NodeNext",
                    "strict": True,
                    "noEmit": True,
                    "types": [],
                },
                "include": ["**/*.ts"],
            }
        ),
        "src/bridge.ts": "export {p} from './p.js';\n",
    }
    reads = {"p": ["src/bridge.ts"], "b": ["src/p.ts"]}
    for name in "pabcdeu":
        test = f"tests/{name}.test.ts"
        also = name == "e"
        files[f"src/{name}.ts"] = _identity_source(name)
        files[test] = (
            "import { expect, test } from 'vitest';\n"
            f"import {{ {name} }} from '../src/{name}.js';\n"
            + ("import { d } from '../src/d.js';\n" if also else "")
            + f"test('{name}', () => {{ expect({name}(1)).toBe(1); "
            + ("expect(d(1)).toBe(1); " if also else "")
            + "});\n"
        )
        function = {
            "kind": "function",
            "name": name,
            "args": [{"name": "x", "type": "number"}],
            "returns": "number",
        }
        files[_owner(name)] = yaml.safe_dump(
            {
                "schema": "2",
                "type": "feature",
                "goal": f"Check {name}",
                "files": {
                    "create": [{"path": f"src/{name}.ts", "artifacts": [function]}],
                    "read": [test, *reads.get(name, [])],
                },
                "validate": [f"npx vitest run {test}"],
            },
            sort_keys=False,
        )
    return files


_EDGES = {
    "src/a.ts": _identity_source("a", "p(x)", "import {p} from './bridge.js';\n"),
    "src/c.ts": _identity_source(
        "c",
        "b(a(x))",
        "import {a} from './a.js';\nimport {b} from './b.js';\nimport './e.js';\n",
    ),
    "src/d.ts": _identity_source("d", "c(x)", "import {c} from './c.js';\n"),
}


class _Project(_Workload):
    """One approved TypeScript project per runner, with identical inputs."""

    def __init__(self, ctx, name, runners):
        self.ctx, self.name = ctx, name
        self.expected = _expected(name, ctx.full)
        self.ceilings = _CEILINGS.get(name, {})
        self.reasons = _REASONS
        self.decoy = False
        self.templates = {}
        self.args, self.known, self.approval = {}, {}, {}
        self.source = _KIT if name in ("kit", "boundary") else _PACKAGES
        self.packages, self.tools = ctx.packages(self.source)
        for runner in runners:
            self._stage(runner)
        self.project = {
            runner: _identity(_files(folder, ".git", ".maid"))
            for runner, folder in self.templates.items()
        }
        _require(len(set(self.project.values())) == 1, "project-mismatch")
        _require(
            len({json.dumps(a) for a in self.approval.values()}) == 1,
            "approval-mismatch",
        )
        template = next(iter(self.templates.values()))
        chain = ManifestChain(template / "manifests", template)
        self.active = sorted(
            Path(m.source_path).resolve().relative_to(template.resolve()).as_posix()
            for m in chain.active_manifests()
        )

    # --- preparation

    def _install(self):
        shutil.copytree(self.packages, self.ctx.project / "node_modules", symlinks=True)

    def _start(self, files):
        shared._fresh_stage(self.ctx)
        _write(self.ctx.project, files)
        self._install()

    def _approve(self, runner, manifest, path, wrong, *revise):
        """Lock a manifest while a deliberately wrong source fails its tests."""
        ctx = self.ctx
        source = ctx.project / path
        right = source.read_text()
        source.write_text(wrong)
        action = ("revise", "--reason", *revise) if revise else ("lock",)
        _require(
            shared._cli(ctx, runner, "plan", *action, manifest) == 0, "lock-failed"
        )
        source.write_text(right)
        stem = Path(manifest).name.split(".")[0]
        lock = json.loads(
            (ctx.project / f".maid/plan-locks/{stem}.lock.json").read_text()
        )
        _require(lock["red_evidence"]["red"] is True, "lock-not-red")
        pins = self.approval.setdefault(runner, {"red": True, "pins": {}})["pins"]
        pins[stem] = [lock["revision"], sorted(lock["test_hashes"].items())]

    def _commit(self, runner):
        ctx = self.ctx
        env = ctx.env(runner)
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = "benchmark"
            env[f"GIT_{role}_EMAIL"] = "benchmark@localhost"
            env[f"GIT_{role}_DATE"] = "2026-01-01T00:00:00Z"
        for name in _files(ctx.project, "node_modules", ".git"):
            os.utime(ctx.project / name, (1_700_000_000, 1_700_000_000))
        shared._git("add", "-A", cwd=ctx.project, env=env)
        shared._git("commit", "-q", "-m", "fixture", cwd=ctx.project, env=env)

    def _require_behavior(self, manifest):
        path = self.ctx.project / manifest
        plan = yaml.safe_load(path.read_text())
        plan["verification"] = {"require": ["behavioral"]}
        path.write_text(yaml.safe_dump(plan, sort_keys=False))

    def _stage(self, runner):
        ctx, name = self.ctx, self.name
        command, known = _COMMANDS[name], {}
        if name in ("graph", "consumers"):
            key = ctx.revision[runner]
            if key in ctx.graphs:
                self.templates[runner], self.approval[runner] = ctx.graphs[key]
                self.args[runner], self.known[runner] = command, known
                return
            self._graph(runner)
        elif name in ("kit", "boundary"):
            self._kit(runner, "correct" if name == "kit" else "divergent")
        elif name == "mixed":
            self._start(
                {**semantic_parity.mixed_parity_project(), ".gitignore": _IGNORED}
            )
            shared._git("init", "-q", cwd=ctx.project, env=ctx.env(runner))
            self._commit(runner)
            self._require_behavior(_owner("z"))
        else:
            files = self._scenario()
            self._start(files)
            path = "src/bank.ts" if _BANK in files else "src/math.ts"
            if name in _LOCKED:
                manifest = _BANK if _BANK in files else _MATH
                faulty = (ctx.project / path).read_text()
                wrong, count = re.subn(r"return [^;]*;", "return -1;", faulty)
                if _BANK in files:
                    wrong, count = re.subn(r"return true;", "return false;", faulty)
                _require(count == 1, "unexpected-fixture")
                self._approve(runner, manifest, path, wrong)
                if name in _PACKETS:
                    known = self._packet(runner)
                    command = tuple(
                        known["id"] if part == "<counterexample>" else part
                        for part in command
                    )
            if name in ("handoff", "deep", *_PACKETS):
                self._repair(path)
            if name == "freshness":
                # Never false inside the domain, and as long as the fault.
                self._replace(path, "a !== 42", "a !== -1")
            if name == "assess":
                (ctx.project / ".gitignore").write_text(_IGNORED)
                shared._git("init", "-q", cwd=ctx.project, env=ctx.env(runner))
                self._commit(runner)
        template = ctx.scratch / "templates" / f"{name}-{runner}"
        # Keep approved inputs. Drop packages and every cache.
        packet = name in _PACKETS
        shutil.rmtree(ctx.project / "node_modules")
        for path in (ctx.project / ".maid").glob("*"):
            if path.name == "plan-locks" or (
                packet and path.name == "last-failure-packet.json"
            ):
                continue
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        for cache in list(ctx.project.rglob("__pycache__")):
            shutil.rmtree(cache)
        shutil.copytree(ctx.project, template, symlinks=True)
        self.templates[runner] = template
        self.args[runner], self.known[runner] = command, known
        self.approval.setdefault(runner, None)
        if name in ("graph", "consumers"):
            ctx.graphs[ctx.revision[runner]] = template, self.approval[runner]

    def _scenario(self):
        name = self.name
        if name in ("withdrawal", "transition"):
            return semantic_parity.typescript_parity_project("withdrawal")
        if name in ("generated", "replay"):
            return semantic_parity.typescript_parity_project("generated")
        if name == "interior":
            return _interior()
        return _maximum(self.ctx.full and name != "freshness")

    def _replace(self, path, old, new):
        source = self.ctx.project / path
        text = source.read_text()
        _require(text.count(old) == 1, "unexpected-fixture")
        source.write_text(text.replace(old, new))

    def _repair(self, path):
        if path == "src/bank.ts":
            self._replace(path, "  if (amount === 1) account.owner = 0;\n", "")
        else:
            self._replace(path, "a !== 42 ? Math.max(a, b) : 0", "Math.max(a, b)")

    def _packet(self, runner):
        ctx = self.ctx
        code = shared._cli(ctx, runner, "verify", *_FLAGS, *_APPROVED, "--json")
        _require(code == 1, "packet-missing")
        path = ctx.project / ".maid/last-failure-packet.json"
        rule = _PACKETS[self.name]
        chosen = [
            record
            for record in json.loads(path.read_text())["counterexamples"]["records"]
            if record["property_id"] == rule and record["role"] == "original"
        ]
        _require(len(chosen) == 1, "packet-ambiguous")
        witness = chosen[0]["witness"]
        return {
            "id": chosen[0]["counterexample_id"],
            "cases": [
                witness.get("inputs") or witness["initial"] + witness["arguments"]
            ],
        }

    def _graph(self, runner):
        ctx = self.ctx
        self._start(_graph_files())
        shared._git("init", "-q", cwd=ctx.project, env=ctx.env(runner))
        for name in "pabcdeu":
            wrong = _identity_source(name, "x + 1")
            self._approve(runner, _owner(name), f"src/{name}.ts", wrong)
        _write(ctx.project, _EDGES)
        self._commit(runner)
        self._require_behavior(_owner("p"))
        wrong = _identity_source("p", "x + 1")
        self._approve(
            runner, _owner("p"), "src/p.ts", wrong, "Require behavioral evidence"
        )

    def _kit(self, runner, scenario):
        ctx = self.ctx
        self._start(
            {
                **sveltekit_pricing.sveltekit_pricing_project(scenario),
                **sveltekit_pricing.sveltekit_impact_manifests(),
            }
        )
        shared._git("init", "-q", cwd=ctx.project, env=ctx.env(runner))
        helper = "src/lib/server/discount.ts"
        divergent = sveltekit_pricing.sveltekit_pricing_project("divergent")[helper]
        price = "src/lib/pricing.ts"
        self._approve(runner, _CONSUMER, helper, divergent)
        self._approve(runner, _PROVIDER, price, _WRONG_PRICE)
        self._commit(runner)
        self._require_behavior(_PROVIDER)
        self._approve(
            runner, _PROVIDER, price, _WRONG_PRICE, "Require behavioral evidence"
        )

    def recreate(self, runner):
        ctx = self.ctx
        shared._fresh_stage(ctx)
        shutil.copytree(self.templates[runner], ctx.project, symlinks=True)
        self._install()
        if (ctx.project / ".git").is_dir():
            env = ctx.env(runner)
            command = ("update-index", "-q", "--refresh")
            try:
                shared._git(*command, cwd=ctx.project, env=env)
            except _Invalid:
                pass  # Reports the files that the fixture changed on purpose.
        self.original = self._listing()

    # --- outcome

    def verdict(self, runner, text):
        name = self.name
        if name in ("validate", "assess"):
            return shared._verdict(self, runner, text)
        try:
            data = json.loads(text)
            if name in _PACKETS:
                return self._replayed(runner, data)
            if name not in ("handoff", "deep") and data.get("contract_impact"):
                return self._selected(data)
            return _checked(name, data)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return {"status": "unreadable"}

    def _replayed(self, runner, data):
        _require(data["counterexample_id"] == self.known[runner]["id"], "wrong-packet")
        chosen = {"population": "selected", "property_id": data["property_id"]}
        if self.name == "replay":
            (case,) = self.known[runner]["cases"]
            chosen["inputs"] = [_plain(value) for value in case]
            chosen["actual"] = data["actual"]
        else:
            moved = data["transition"]
            chosen.update(
                {k: moved[k] for k in ("initial", "arguments", "final", "result")}
            )
        return {**chosen, "status": data["status"]}

    def _selected(self, data):
        impact = data["contract_impact"]
        verdict = {
            "owners": sorted(impact["owners"]),
            "full_scope": impact["full_scope"],
            "widened": list(impact["widening_reasons"]),
        }
        if "passed_stages" in data:
            verdict["passed"] = data["passed_stages"]
        else:
            verdict["manifests"] = len(self.active)
        return verdict


def _checked(name, data):
    (check,) = data["semantic_checks"]
    evidence = check["evidence"]
    if name in ("handoff", "deep"):
        return {
            "passed": data["passed_stages"],
            "skipped": len(data["skipped_stages"]),
            **{key: evidence[key] for key in ("status", "checked", "violating")},
        }
    rules = hashlib.sha256(json.dumps(check["obligation_ids"]).encode())
    verdict = {
        "population": "sampled" if check["method"] == "generated" else "exhaustive",
        "status": evidence["status"],
        "contract": evidence["contract_digest"],
        "obligations": rules.hexdigest(),
    }
    properties = evidence["properties"]
    if check["method"] == "generated":
        for key in ("attempts", "rejected", "eligible", "distinct"):
            verdict[key] = evidence[key]
        verdict["failed"] = sorted(
            row["property_id"] for row in properties if row["status"] == "failed"
        )
    else:
        for key in ("candidates", "eligible", "excluded", "checked", "violating"):
            verdict[key] = evidence[key]
        verdict["rules"] = {row["property_id"]: row["violations"] for row in properties}
    return verdict


# --- calibration and native comparison -------------------------------------


def _plain(wire):
    kind, value = wire
    if (kind, type(value)) == ("b", bool):
        return value
    if (kind, type(value)) != ("i", str):
        raise ValueError(kind)
    return int(value)


def _sent(value):
    return ["b", value] if type(value) is bool else ["i", str(value)]


class _Target:
    """What the approved project declares, evaluated here without MAID."""

    def __init__(self, workload):
        template = workload.templates["candidate"]
        path = next(iter(workload.active))
        plan = yaml.safe_load((template / path).read_text())
        (spec,) = plan["files"]["create"]
        (artifact,) = spec["artifacts"]
        self.name, self.path = artifact["name"], spec["path"]
        contract = artifact["contract"]
        self.mutating = artifact["name"] == "withdraw"
        domains = contract["domains"]
        if self.mutating:
            fields = contract["state"]["fields"]
            self.fields = [field["name"] for field in fields]
            bounds = [*fields, domains["amount"]]
        else:
            self.fields = []
            bounds = [domains["a"], domains["b"]]
        self.bounds = [(row["min"], row["max"]) for row in bounds]
        self.limited = bool(contract.get("requires"))
        self.rules = {rule["id"] for rule in contract["ensures"]}
        self.rules |= {rule["id"] for rule in contract.get("preserves", ())}
        if self.mutating:
            self.rules |= {"return-shape", "state-shape"}

    def candidates(self):
        return itertools.product(*(range(low, high + 1) for low, high in self.bounds))

    def eligible(self, case):
        if not self.limited:
            return True
        if self.mutating:
            balance, _, amount = case
            return 0 < amount <= balance
        return case[1] <= -20

    def violated(self, case, result):
        """IDs of the rules that one observation breaks."""
        if not self.mutating:
            a, b = case
            value = _plain(result)
            facts = {
                "lower-a": value >= a,
                "lower-b": value >= b,
                "member": value in (a, b),
            }
        else:
            balance, owner, amount = case
            (after, holder), returned, shape = result
            facts = {
                "accepted": returned == ["b", True],
                "debit": after == _sent(balance - amount),
                "owner-fixed": holder == _sent(owner),
                "return-shape": returned[0] == "b",
                "state-shape": shape == "ok" and ["invalid"] not in (after, holder),
            }
        _require(set(facts) == self.rules, "unexpected-fixture")
        return {name for name, holds in facts.items() if not holds}


def _digest(value):
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _complete(condition):
    _require(condition, "incomplete-capture")


_PHASES = ("exhaustive", "draws", "reduction", "reproduction", "replay")


def _exchanges(text, status):
    """Check the record as a whole, then return its batches in order."""
    rows = [json.loads(line) for line in text.splitlines()]
    _complete([row.get("n") for row in rows] == list(range(len(rows))))
    _complete(rows and rows[-1]["kind"] == "finished" and rows[-1]["exit"] == status)
    _complete(rows[-1]["totals"] == Counter(row["kind"] for row in rows[:-1]))
    stream: list[tuple[str, list[Any]]] = []
    drawn, open_launch, answered, awaited = [], None, 0, False
    for row in rows[:-1]:
        kind = row["kind"]
        if kind == "launch":
            _complete(open_launch is None and not awaited)
            open_launch, answered = row["mode"], 0
        elif kind == "landed":
            _complete(open_launch == row["mode"])
            # A batch is read after its process ended, probes while it runs.
            _complete(open_launch == "batch" or answered)
            awaited, open_launch = open_launch == "batch", None
        elif kind == "drawn":
            drawn.append(row["rows"])
        else:
            _complete(kind == "exchange" and row["phase"] in _PHASES)
            if row["phase"] == "reduction":
                _complete(open_launch == "probes" and row["count"] == 1)
                answered += 1
            else:
                _complete(open_launch is None and awaited)
                awaited = False
            first, count = row["first"], row["count"]
            _complete(row["nonces"][0] == row["nonces"][1])
            for side in ("request", "response"):
                numbers = [entry[0] for entry in row[side]]
                _complete(numbers == list(range(first, first + count)))
            cases = [
                ([_plain(value) for value in sent[1]], reply[1])
                for sent, reply in zip(row["request"], row["response"])
            ]
            stream.append((row["phase"], cases))
    _complete(open_launch is None and not awaited)
    return stream, drawn


def _reconcile(workload, runner, text, status, verdict, target, logical):
    """Tie the captured stream to the declared inputs and the public report."""
    exchanged, drawn = _exchanges(text, status)
    phases: dict[str, list[Any]] = {}
    for phase, batch in exchanged:
        phases.setdefault(phase, []).append(batch)
    summary: dict[str, dict[str, int]] = {}
    public: dict[str, Any] = {}
    for phase, batches in phases.items():
        summary[phase] = {
            "batches": len(batches),
            "submitted": sum(map(len, batches)),
        }
        for case, _ in itertools.chain(*batches):
            _complete(
                len(case) == len(target.bounds)
                and all(
                    low <= value <= high
                    for value, (low, high) in zip(case, target.bounds)
                )
            )
    main = "draws" if verdict["population"] == "sampled" else "exhaustive"
    if verdict["population"] == "selected":
        main = "replay"
    _complete(main in phases)
    stream = list(itertools.chain(*phases[main]))
    _complete(stream)
    broken = [target.violated(case, result) for case, result in stream]
    judged = len(stream)
    if main == "exhaustive":
        everything = list(target.candidates())
        eligible = [list(case) for case in everything if target.eligible(case)]
        _complete([case for case, _ in stream] == eligible)
        counts = Counter(itertools.chain(*broken))
        public = {
            "candidates": len(everything),
            "eligible": len(eligible),
            "excluded": len(everything) - len(eligible),
            "checked": judged,
            "violating": sum(map(bool, broken)),
            "rules": {name: counts[name] for name in sorted(target.rules)},
        }
    elif main == "draws":
        kept = [[case for case in group if target.eligible(case)] for group in drawn]
        _complete(
            [[c for c, _ in batch] for batch in phases[main]]
            == list(filter(None, kept))
        )
        judged = next((i + 1 for i, ids in enumerate(broken) if ids), judged)
        order = list(itertools.chain(*drawn))
        places = [i for i, case in enumerate(order) if target.eligible(case)]
        attempts = places[judged - 1] + 1 if broken[judged - 1] else len(order)
        public = {
            "attempts": attempts,
            "rejected": attempts - judged,
            "eligible": judged,
            "distinct": len({tuple(case) for case, _ in stream[:judged]}),
        }
        _require(verdict["failed"] == sorted(broken[judged - 1]), "mismatched-totals")
        summary[main].update(drawn=len(order), filtered=len(order) - len(stream))
    else:
        cases = workload.known[runner]["cases"]
        _complete(
            [case for case, _ in stream] == [[_plain(v) for v in c] for c in cases]
        )
        ((_, result),) = stream
        if target.mutating:
            final, returned, _ = result
            public = {
                "final": [_plain(value) for value in final],
                "result": _plain(returned),
            }
        else:
            public = {"actual": _plain(result)}
    summary[main]["judged"] = judged
    _require(
        all(verdict[key] == value for key, value in public.items()),
        "mismatched-totals",
    )
    if logical or "reduction" in summary:
        # A reduced witness is run twice more before it is published.
        _complete({"reduction", "reproduction"} <= set(summary))
        summary["reduction"]["logical"] = logical
        _require(summary["reduction"]["submitted"] <= logical, "mismatched-totals")
    return summary, public, [row for _, batch in exchanged for row in batch]


def _series(samples):
    values = [round(value, 4) for value in samples]
    return {
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
        "samples": values,
    }


def _native(ctx, workload, runner, target, capture):
    """Build the approved project with its own compiler and run the same cases."""
    folder = ctx.scratch / "plain"
    env = {**ctx.env(runner), "NODE_DISABLE_COMPILE_CACHE": "1"}
    node = str(ctx.scratch / "tools/node")
    builds, runs, answers, module = [], [], [], None

    def step(*command):
        started = time.perf_counter()
        code, _ = shared._contained([node, *map(str, command)], ctx.project, env)
        _require(code == 0, "native-failed")
        return time.perf_counter() - started

    for _ in range(ctx.repeat):
        workload.recreate(runner)
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        (folder / "package.json").write_text('{"type":"module"}')
        shutil.copy2(ctx.scratch / "native.mjs", folder)
        tsc = ctx.project / "node_modules/typescript/bin/tsc"
        built = folder / "built"
        builds.append(step(tsc, "--project", "tsconfig.json", "--outDir", built))
        emitted = built / Path(target.path).with_suffix(".js").name
        _require(emitted.is_file(), "native-failed")
        module = hashlib.sha256(emitted.read_bytes()).hexdigest()
        output = folder / "results.json"
        layout = json.dumps(target.fields)
        runs.append(
            step(folder / "native.mjs", emitted, target.name, capture, output, layout)
        )
        try:
            answers.append(json.loads(output.read_text()))
        except (OSError, ValueError):
            raise _Invalid("native-failed") from None
    return builds, runs, answers, module


def _calibrate(ctx, workload, runner, measured=None):
    """Observe one ordinary run in its own process, then repeat its cases."""
    capture, output = ctx.scratch / "capture", ctx.scratch / "output"
    capture.unlink(missing_ok=True)
    workload.recreate(runner)
    command = [
        *(sys.executable, str(ctx.launcher.with_name("calibrate.py"))),
        *(str(capture), *workload.args[runner]),
    ]
    status, out = shared._contained(command, ctx.project, ctx.env(runner))
    output.write_bytes(out)
    text = out.decode(errors="replace")
    verdict = workload.verdict(runner, text)
    if not shared._check(ctx, workload, runner, status, verdict):
        return
    _require(measured is None or verdict == measured, "unstable-outcome")
    _require(capture.is_file(), "incomplete-capture")
    evidence = {}
    if "semantic_checks" in (data := json.loads(text)):
        evidence = data["semantic_checks"][0]["evidence"]
    target = _Target(workload)
    builds, runs, answers, module = _native(ctx, workload, runner, target, capture)
    if workload.name in ("handoff", "deep"):
        # Their short verdict has no totals to compare the capture with.
        verdict = _checked("maximum", data)
    logical = evidence.get("shrink_attempts", 0)
    try:
        phases, public, observed = _reconcile(
            *(workload, runner, capture.read_text(), status, verdict, target), logical
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        # A record or a value that does not have the expected form.
        raise _Invalid("incomplete-capture") from None
    results = [result for _, result in observed]
    # Replay output does not name the program that it ran.
    emitted = (evidence.get("emit_digest") or "").removeprefix("sha256:") or None
    ctx.report["calibrations"].append(
        {
            "workload": workload.name,
            "runner": runner,
            "command": workload.command(runner),
            "exit": status,
            "phases": phases,
            "public": public,
            "order": _digest([case for case, _ in observed]),
            "observations": _digest(results),
            "module": emitted,
        }
    )
    wrong = max(
        sum(a != b for a, b in itertools.zip_longest(results, answer))
        for answer in answers
    )
    ctx.report["native"].append(
        {
            "workload": workload.name,
            "runner": runner,
            "module": module,
            "compared": len(results),
            "mismatches": wrong,
            "build_seconds": _series(builds),
            "execute_seconds": _series(runs),
        }
    )
    _require(not wrong, "native-mismatch")
    unnamed = workload.name in _PACKETS and emitted is None
    _require(unnamed or emitted == module, "native-mismatch")


def _same_cases(ctx, name):
    """Runners that ran different cases must not be compared."""
    found = [
        (entry["order"], entry["observations"])
        for entry in ctx.report["calibrations"]
        if entry["workload"] == name
    ]
    if len(found) == 2 and found[0] != found[1]:
        ctx.fail(name, "candidate", "mismatched-cases")


# --- measurement -----------------------------------------------------------


def _launched(ctx, workload, row):
    for counts in row["trace"].values():
        launches = counts["launches"]
        expected = _LAUNCHES[workload.name]
        if launches["other"] or any(
            launches[kind] != count for kind, count in expected.items()
        ):
            ctx.fail(workload.name, row["runner"], "unexpected-launches")


def _exclude(ctx, workload):
    """Show how an older release behaves here without comparing it."""
    workload.recreate("baseline")
    status, out = shared._contained(
        [sys.executable, str(ctx.launcher), *workload.args["baseline"]],
        ctx.project,
        ctx.env("baseline"),
    )
    verdict = workload.verdict("baseline", out.decode(errors="replace"))
    if status or any(verdict.get(key) != value for key, value in _WIDE.items()):
        ctx.fail(workload.name, "baseline", "unexpected-outcome")
    ctx.report["excluded"].append(
        {
            "workload": workload.name,
            "runner": "baseline",
            "revision": ctx.revision["baseline"],
            "reason": "baseline-pins-other-machine",
            "exit": status,
            "observed": verdict,
        }
    )


def _compared(ctx, name):
    ctx.use(_BASELINES[name])
    ctx.report["baselines"][name] = _BASELINES[name]
    workload = _Project(ctx, name, shared._RUNNERS)
    runners = shared._RUNNERS
    if name in ("graph", "consumers") and platform.machine() != "x86_64":
        _exclude(ctx, workload)
        runners = ("candidate",)
    rows, repeated = shared._measure(ctx, workload, runners, ctx.repeat)
    for runner, row in rows.items():
        row.update(
            revision=ctx.revision[runner],
            tools=workload.tools,
            approval=workload.approval[runner],
        )
        _launched(ctx, workload, row)
    if name in _CALIBRATED:
        for runner in runners:
            try:
                _calibrate(ctx, workload, runner, rows[runner]["verdict"])
            except _Invalid as stop:
                ctx.fail(name, runner, str(stop))
        _same_cases(ctx, name)
    if runners == shared._RUNNERS:
        shared._compare(ctx, workload, rows, repeated)


def _observed(ctx, workload):
    """One traced run of the candidate in the prepared stage."""
    status, verdict, counts, loaded = shared._traced(ctx, workload, "candidate")
    _require(
        not loaded["elsewhere"] and loaded["content"] == ctx.content["candidate"],
        "wrong-runner",
    )
    _require(not counts["launches"]["other"], "unexpected-launches")
    text = (ctx.scratch / "output").read_text(errors="replace")
    return status, verdict, counts["launches"], json.loads(text)


def _outcomes(data):
    return {
        check["manifest_path"]: {
            key: check["evidence"][key] for key in ("status", "checked", "violating")
        }
        for check in data["semantic_checks"]
    }


def _interior_control(ctx):
    ctx.use(_SAMPLED)
    ctx.report["baselines"]["interior"] = _SAMPLED
    workload = _Project(ctx, "interior", shared._RUNNERS)
    for runner in shared._RUNNERS:
        try:
            _calibrate(ctx, workload, runner)
        except _Invalid as stop:
            ctx.fail("interior", runner, str(stop))
    _same_cases(ctx, "interior")


def _mixed_control(ctx):
    workload = _Project(ctx, "mixed", ("candidate",))
    workload.recreate("candidate")
    status, selection, launches, _ = _observed(ctx, workload)
    shared._check(ctx, workload, "candidate", status, selection)
    _require(launches["graph"] == 0, "unexpected-launches")
    # Stop at no failure, so that the other owner is still judged.
    workload.args["candidate"] = _COMMANDS["freshness"]
    status, _, _, data = _observed(ctx, workload)
    checks = _outcomes(data)
    faulty, sound = checks.get(_MATH), checks.get(_owner("z"))
    _require(
        status == 1
        and len(checks) == 2
        and faulty == {"status": "failed", "checked": 6, "violating": 3}
        and sound == {"status": "satisfied", "checked": 6, "violating": 0},
        "unexpected-outcome",
    )
    return {
        "selection": selection,
        "graph_launches": launches["graph"],
        "checks": checks,
    }


def _boundary_control(ctx):
    workload = _Project(ctx, "boundary", ("candidate",))
    workload.recreate("candidate")
    status, verdict, _, data = _observed(ctx, workload)
    shared._check(ctx, workload, "candidate", status, verdict)
    failed = sorted({finding["name"] for finding in data["findings"]["blocking"]})
    _require("tests" in failed, "unexpected-outcome")
    leaf = sveltekit_pricing.pricing_leaf_project("correct")
    same = all(
        (ctx.project / "src/lib" / name).read_text() == text
        for name, text in leaf.items()
    )
    # The leaf on its own, in the place where the application was.
    shared._fresh_stage(ctx)
    _write(ctx.project, leaf)
    packages, _ = ctx.packages(_PACKAGES)
    shutil.copytree(packages, ctx.project / "node_modules", symlinks=True)
    workload.args["candidate"] = _COMMANDS["maximum"]
    code, _, _, data = _observed(ctx, workload)
    (check,) = _outcomes(data).values()
    _require(
        same
        and code == 0
        and check == {"status": "satisfied", "checked": 302, "violating": 0},
        "unexpected-outcome",
    )
    return {
        "same_source": same,
        "standalone": {"exit": code, **check},
        "consumer": {
            "exit": status,
            "owners": verdict["owners"],
            "full_scope": verdict["full_scope"],
            "failed": failed,
        },
    }


def _freshness_control(ctx):
    workload = _Project(ctx, "freshness", ("candidate",))
    workload.recreate("candidate")
    steps, workers, known = [], [], None
    # Any earlier cache is warm before the first recorded step.
    status, verdict, _, _ = _observed(ctx, workload)
    shared._check(ctx, workload, "candidate", status, verdict)

    def check(change):
        nonlocal known
        status, _, launches, data = _observed(ctx, workload)
        evidence = data["semantic_checks"][0]["evidence"]
        known = known or evidence["execution_digest"]
        same = evidence["execution_digest"] == known
        workers.append(launches["worker"])
        steps.append(
            {
                "change": change,
                "exit": status,
                "status": evidence["status"],
                "execution": "same" if same else "changed",
            }
        )

    check("none")
    for change, name, edit in (
        ("source", "src/math.ts", lambda raw: raw.replace(b"a !== -1", b"a !== 42")),
        ("options", "tsconfig.json", lambda raw: raw.replace(b"ES2022", b"ES2023")),
        (
            "compiler",
            "node_modules/typescript/lib/typescript.js",
            lambda raw: raw + b"// changed\n",
        ),
    ):
        path = ctx.project / name
        before, times = path.read_bytes(), path.stat()
        changed = edit(before)
        _require(changed != before, "unexpected-fixture")
        for step, content in ((change, changed), ("restored", before)):
            path.write_bytes(content)
            os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
            check(step)
    satisfied, failed = (0, "satisfied"), (1, "failed")
    _require(
        [(s["exit"], s["status"], s["execution"]) for s in steps]
        == [
            (*satisfied, "same"),
            (*failed, "changed"),
            (*satisfied, "same"),
            *(((*satisfied, "changed"), (*satisfied, "same")) * 2),
        ]
        and set(workers) == {1},
        "stale-evidence",
    )
    return {"steps": steps, "workers": workers}


_CHECKS = {
    "mixed": _mixed_control,
    "boundary": _boundary_control,
    "freshness": _freshness_control,
}


def _measure(ctx, names):
    if {"kit", "boundary"} & set(names) and not _package(_KIT, "@sveltejs/kit"):
        raise _Unavailable("missing-kit")
    ctx.report["environment"].update(
        node=subprocess.run(
            [shutil.which("node"), "--version"], capture_output=True, text=True
        ).stdout.strip(),
        **{name: _package(_PACKAGES, name) for name in ("typescript", "vitest")},
        kit=_package(_KIT, "@sveltejs/kit"),
    )
    _prepare_runners(ctx, names)
    for name in names:
        print(f"measuring {name}", file=sys.stderr, flush=True)
        try:
            if name in _BASELINES:
                _compared(ctx, name)
            elif name == "interior":
                _interior_control(ctx)
            else:
                ctx.report["controls"].append({"name": name, **_CHECKS[name](ctx)})
        except _Invalid as stop:
            ctx.fail(name, "run", str(stop))


_SUITE = _Suite(
    names=(*_BASELINES, *_CONTROLS),
    small=_SMOKE,
    compared=tuple(_BASELINES),
    context=_TypeScriptContext,
    revisions=_revisions,
    measure=_measure,
)
