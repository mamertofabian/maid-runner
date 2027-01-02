"""Transition obligations in real single-owner and mixed MAID projects."""

from copy import deepcopy
import os
import sys
import shutil
import hashlib
from dataclasses import replace
import json
import subprocess
import pytest
import yaml
from maid_runner.core.manifest import load_manifest
from maid_runner.core.verification_requirements import resolve_verification_requirements
from tests.cli.test_enforce_typescript_verification import (
    LIVE,
    MODULES,
    _cli,
    _digest,
    _update_report,
    VERIFY,
)
from tests.core.test_declare_typescript_transitions import (
    _data,
    _artifact,
    TS,
    M,
    TEST,
    RULES,
)
from tests.core.test_resolve_typescript_transition_programs import (
    _source,
    _project,
    DEBIT,
    GOOD,
    BAD,
)
from tools.semantic_parity import python_parity_project

pytestmark = LIVE
VIEW = ["--summary", "--obligations", M, "--json"]
LOCK = ".maid/plan-locks/bank.lock.json"
STRICT = ["--require-plan-lock", "--require-red-evidence"]


def _setup(root, body=BAD, approve=False, lock=True, data=None):
    data = data or _data()
    if approve:
        _artifact(data)["contract"]["counterexample_inputs"] = True
    _project(root, data=data)
    (root / "node_modules/vitest").symlink_to(
        MODULES / "vitest", target_is_directory=True
    )
    (root / "node_modules/.bin").mkdir()
    (root / "node_modules/.bin/vitest").symlink_to(MODULES / ".bin/vitest")
    (root / TEST).parent.mkdir()
    (root / TEST).write_text(
        """import {test,expect} from 'vitest';
import {withdraw} from '../src/bank';
test("ordinary withdrawal",()=>{expect(withdraw({balance:3,owner:7},2)).toBe(true);});
"""
    )
    if lock:
        (root / TS).write_text(_source("return false;"))
        _cli(root, ["plan", "lock", M], 0)
        assert json.loads((root / LOCK).read_text())["red_evidence"]["red"]
    (root / TS).write_text(_source(body))
    return root.parent / (root.name + ".packet.json")


def _verify(root, code=1, extra=()):
    return _cli(root, VERIFY + list(extra) + ["--json"], code)


def _rules(report):
    return {
        r["property_id"]: r["status"]
        for r in report["requirements"]
        if r.get("property_id") and r["manifest"] == M
    }


def _save(root, data):
    p = root.parent / (root.name + ".report.json")
    p.write_text(json.dumps(data))
    return ["obligations", M, "--report", str(p), "--json"]


def _python(root):
    for name, text in python_parity_project("withdrawal").items():
        p = root / name
        p.parent.mkdir(exist_ok=True)
        p.write_text(text)


def _peer(root):
    other = yaml.safe_load((root / M).read_text())
    _artifact(other)["contract"]["domains"]["amount"]["min"] = 2
    _artifact(other)["contract"]["counterexample_inputs"] = False
    other["files"]["edit"] = other["files"].pop("create")
    (root / "manifests/peer.manifest.yaml").write_text(yaml.safe_dump(other))


def test_locked_withdrawal_checks_five_properties_and_twelve_cases(tmp_path):
    _setup(tmp_path, GOOD)
    report = _verify(tmp_path, 0, STRICT)
    assert _rules(report) == dict.fromkeys(RULES, "satisfied")
    (check,) = report["semantic_checks"]
    e = check["evidence"]
    assert check["method"] == "transition" and len(set(check["obligation_ids"])) == 5
    assert (e["checked"], e["passed"], e["excluded"]) == (12, 12, 28)
    assert e["backend_version"] == "typescript-transition-v1"


def test_wrong_debit_owner_and_return_have_separate_verdicts(tmp_path):
    _setup(tmp_path, lock=False)
    for body, keys in [
        (BAD, {"owner-fixed"}),
        ("account.balance = account.balance + amount; return true;", {"debit"}),
        (DEBIT + "return amount !== 1;", {"accepted"}),
        ("account.owner = 9; return true;", {"owner-fixed", "debit"}),
    ]:
        (tmp_path / TS).write_text(_source(body))
        report = _verify(tmp_path)
        assert next(s for s in report["stages"] if s["name"] == "tests")["success"]
        assert _rules(report) == {
            k: "failed" if k in keys else "satisfied" for k in RULES
        }


def test_partial_shape_failure_keeps_valid_siblings(tmp_path):
    d = _data()
    c = _artifact(d)["contract"]
    c["state"]["fields"].append(dict(name="flag", type="boolean"))
    c["preserves"].append(dict(id="flag-fixed", path="account.flag"))
    _setup(tmp_path, lock=False, data=d)
    (tmp_path / TS).write_text(
        _source(
            DEBIT + "Reflect.deleteProperty(account,'balance');return true;",
            fields="balance:number;owner:number;flag:boolean",
        )
    )
    report = _verify(tmp_path)
    assert _rules(report) == {
        k: "failed" if k in ("debit", "state-shape") else "satisfied"
        for k in RULES | {"flag-fixed"}
    }
    assert report["semantic_checks"][0]["evidence"]["checked"] == 24


def test_shared_owners_and_selection_do_not_exchange_evidence(tmp_path):
    _setup(tmp_path, approve=True)
    _peer(tmp_path)
    both = _verify(tmp_path, 1, ["--keep-going"])
    assert {
        (c["manifest_path"], c["evidence"]["violating"])
        for c in both["semantic_checks"]
    } == {(M, 6), ("manifests/peer.manifest.yaml", 0)}
    assert (
        len({r["obligation_id"] for r in both["requirements"] if r.get("property_id")})
        == 10
    )
    assert _rules(both)["owner-fixed"] == "failed"
    assert {
        r["property_id"]: r["status"]
        for r in both["requirements"]
        if r.get("property_id") and r["manifest"] == "manifests/peer.manifest.yaml"
    } == dict.fromkeys(RULES, "satisfied")
    fast = _verify(tmp_path)
    assert len(fast["semantic_checks"]) == 1
    assert any(
        r["status"] == "pending" for r in fast["requirements"] if r.get("property_id")
    )
    (tmp_path / "manifests/peer.manifest.yaml").unlink()
    newer = yaml.safe_load((tmp_path / M).read_text())
    newer["supersedes"] = ["bank"]
    (tmp_path / "manifests/replacement.manifest.yaml").write_text(yaml.safe_dump(newer))
    assert [c["manifest_path"] for c in _verify(tmp_path)["semantic_checks"]] == [
        "manifests/replacement.manifest.yaml"
    ]


def test_unsupported_pending_skipped_and_stale_never_pass(tmp_path):
    _setup(tmp_path, lock=False)
    m = replace(load_manifest(tmp_path / M), source_path=M)
    for selected, status in ((True, "pending"), (False, "skipped")):
        planned = [
            r.obligation
            for r in resolve_verification_requirements(
                m, ("tests",), None, (), selected
            )
            if r.obligation.property_id
        ]
        assert len(planned) == 5 and all(
            r.status == status and r.required == selected for r in planned
        )
    assert not _verify(tmp_path, 1, STRICT).get("semantic_checks")
    (tmp_path / TS).write_text(_source("const alias=account;return true;"))
    assert set(_rules(_verify(tmp_path)).values()) == {"unsupported"}
    (tmp_path / TS).write_text(_source() + "\n//" + "x" * 65536)
    assert set(_rules(_verify(tmp_path)).values()) == {"unsupported"}
    d = _data()
    _artifact(d)["contract"]["requires"] = ["False"]
    (tmp_path / M).write_text(yaml.safe_dump(d))
    (tmp_path / TS).write_text(_source())
    assert set(_rules(_verify(tmp_path)).values()) == {"inconclusive"}
    d = _data()
    d["verification"] = {"require": ["runtime"]}
    (tmp_path / M).write_text(yaml.safe_dump(d))
    assert any(
        r["status"] == "unsupported" and r["required"]
        for r in _verify(tmp_path, 1, ["--keep-going"])["requirements"]
    )
    (tmp_path / M).write_text(yaml.safe_dump(_data()))
    _python(tmp_path)
    py = tmp_path / "calc.py"
    py.write_text(
        py.read_text().replace(
            "    return True",
            "    if amount == 1:\n        with open('tsconfig.json','a') as f: f.write(' ')\n    return True",
        )
    )
    report = _verify(tmp_path, 1, ["--keep-going"])
    assert set(_rules(report).values()) == {"inconclusive"}
    assert (
        next(c for c in report["semantic_checks"] if c["manifest_path"] == M)[
            "evidence"
        ]["diagnostic"]
        == "stale"
    )


def test_v10_mixed_reports_round_trip_without_execution(tmp_path):
    _setup(tmp_path, lock=False)
    _python(tmp_path)
    saved = _cli(tmp_path, VERIFY + ["--keep-going"] + VIEW, 1)
    view = saved["obligations"]
    assert view["version"] == 10 and {
        c["evidence"]["backend_version"] for c in view["semantic_checks"]
    } == {"transition-v1", "typescript-transition-v1"}
    args = _save(tmp_path, saved)
    with pytest.MonkeyPatch.context() as mp:
        launch = subprocess.Popen

        def guard(cmd, *a, **kw):
            assert not any(
                str(x).endswith(("node", "tsc", "ts_semantic_worker.cjs")) for x in cmd
            )
            return launch(cmd, *a, **kw)

        mp.setattr(subprocess, "Popen", guard)
        assert (
            _cli(tmp_path, args, 1)["obligations"]["inspection"]
            == "historical-unverified"
        )

    for action in ("swap", "duplicate", "drop", "ids"):
        other = deepcopy(saved)
        data = other["obligations"]
        checks = data["semantic_checks"]
        if action == "drop":
            checks.pop()
        elif action == "duplicate":
            checks.append(deepcopy(checks[0]))
        else:
            key = "obligation_ids" if action == "ids" else "evidence"
            checks[0][key], checks[1][key] = checks[1][key], checks[0][key]
        data.pop("provenance")
        data["provenance"] = _digest([data["context_digest"], other["success"], data])
        assert "error" in _cli(tmp_path, _save(tmp_path, other), 2)


def test_tampering_and_execution_input_drift_block_inspection(tmp_path):
    _setup(tmp_path, lock=False)
    report = _cli(tmp_path, VERIFY + VIEW, 1)
    assert report["obligations"]["version"] == 10
    for key, value in (
        ("backend_version", "transition-v1"),
        ("checked", 11),
        ("properties", []),
        ("runtime_version", "v22.0.0"),
        ("execution_digest", "sha256:" + "0" * 64),
    ):
        other = deepcopy(report)
        view = other["obligations"]
        view["semantic_checks"][0]["evidence"][key] = value
        view.pop("provenance")
        view["provenance"] = _digest([view["context_digest"], other["success"], view])
        assert "error" in _cli(tmp_path, _save(tmp_path, other), 2)
    args = _save(tmp_path, report)
    for path in (
        "tsconfig.json",
        "node_modules/typescript/lib/lib.es5.d.ts",
        "src/bank.js",
    ):
        file = tmp_path / path
        old = file.read_bytes() if file.exists() else None
        file.write_bytes((old or b"") + b" ")
        assert "error" in _cli(tmp_path, args, 2)
        if old is None:
            file.unlink()
        else:
            file.write_bytes(old)


def test_private_values_stay_out_of_text_json_logs_and_implicit_packets(tmp_path):
    _setup(
        tmp_path, DEBIT + "if(amount===1) throw new Error('SECRET'); return true;", True
    )
    report = _verify(tmp_path, 1, ["--profile", "agent-retry"])
    assert report["semantic_checks"][0]["evidence"]["violating"] == 6
    assert all(
        row["first_failure"] is None and "deltas" not in row
        for row in report["semantic_checks"][0]["evidence"]["properties"]
    )
    packet = (tmp_path / ".maid/last-failure-packet.json").read_text()
    assert "SECRET" not in packet and not json.loads(packet).get("counterexamples")
    text = _cli(tmp_path, VERIFY + ["--summary"], 1)
    assert "transition" in text and "initial=" not in text
    assert "typescript-transition-v1" in text and "inputs withheld" in text


def test_existing_python_and_scalar_profiles_remain_compatible(tmp_path):
    from tests.cli.test_enforce_typescript_verification import (
        _project as scalar_project,
        VIEW as scalar_view,
    )

    scalar_project(tmp_path)
    assert _cli(tmp_path, VERIFY + scalar_view, 1)["obligations"]["version"] == 8
    root = tmp_path / "python"
    root.mkdir()
    _python(root)
    assert _cli(root, VERIFY + scalar_view, 0)["obligations"]["version"] == 6


def test_consistent_historical_success_cannot_discharge_a_live_gate(tmp_path):
    _setup(tmp_path, GOOD, lock=False)
    saved = _cli(tmp_path, VERIFY + VIEW, 0)
    args = _save(tmp_path, saved)
    assert (
        _cli(tmp_path, args, 0)["obligations"]["inspection"] == "historical-unverified"
    )
    (tmp_path / TS).write_text(_source(BAD))
    assert "error" in _cli(tmp_path, args, 2)
    faulty = _cli(tmp_path, VERIFY + VIEW, 1)
    assert _rules(faulty)["owner-fixed"] == "failed"
    # Manufacture a consistent historical success for these exact bytes.
    # A historical label must not become a cached live verdict.
    from maid_runner.__version__ import __version__
    from pathlib import Path

    def digest(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    files = {
        p: digest(tmp_path / p) for p in (M, TEST, TS, "package.json", "tsconfig.json")
    }
    env = dict(os.environ, npm_config_offline="true")
    for k in (
        "NODE_OPTIONS",
        "PYTEST_ADDOPTS",
        "PYTEST_XDIST_WORKER",
        "PYTEST_XDIST_WORKER_COUNT",
        "SHLVL",
        "_",
        "OLDPWD",
    ):
        env.pop(k, None)
    tool = shutil.which("npx")
    binary = os.path.realpath(sys.executable)
    fingerprint = _digest(
        [
            __version__,
            sys.version,
            files,
            M,
            files[M],
            env,
            {tool: digest(tool)},
            [binary, digest(binary), os.path.realpath(sys.prefix)],
        ]
    )
    assert faulty["obligations"]["context_digest"] == _digest(
        [fingerprint, faulty["requirements"]]
    )
    data = saved["obligations"]["semantic_checks"][0]["evidence"]
    current = faulty["obligations"]["semantic_checks"][0]["evidence"]
    for key in ("source_digest", "execution_digest", "emit_digest", "input_digests"):
        data[key] = current[key]
    _update_report(saved, fingerprint)
    assert (
        _cli(tmp_path, _save(tmp_path, saved), 0)["obligations"]["inspection"]
        == "historical-unverified"
    )
    assert _rules(_verify(tmp_path))["owner-fixed"] == "failed"
