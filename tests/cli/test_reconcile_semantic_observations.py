"""Raw evidence must agree with independently approved semantic identities."""

from dataclasses import replace
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.manifest import load_manifest
from maid_runner.core.semantic_expressions import prepare_semantic_contract
from maid_runner.core.verification_requirements import resolve_verification_requirements
from tools.semantic_parity import python_parity_project

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="supervision required",
)
M = "manifests/math.manifest.yaml"
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]


def _project(root):
    files = python_parity_project("maximum")
    d = yaml.safe_load(files[M])
    c = d["files"]["create"][0]["artifacts"][0]["contract"]
    c["domains"] = {"a": {"min": 42, "max": 42}, "b": {"min": 0, "max": 1}}
    c.pop("counterexample_inputs")
    files[M] = yaml.safe_dump(d)
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(text)
    return d


def _cli(root, args, code):
    output = io.StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(output):
        mp.chdir(root)
        result = main(args)
    assert result == code, output.getvalue()
    return json.loads(output.getvalue()) if "--json" in args else output.getvalue()


def _planned(root, owner=M):
    manifest = replace(load_manifest(root / M), source_path=owner)
    plan = prepare_semantic_contract(manifest.files_create[0].artifacts[0])
    rows = resolve_verification_requirements(manifest, (), None, (), True)
    obligations = tuple(
        sorted(
            (r.obligation for r in rows if r.obligation.property_id),
            key=lambda row: row.property_id,
        )
    )
    digest = "sha256:" + hashlib.sha256((root / "calc.py").read_bytes()).hexdigest()
    return owner, "calc.py", plan, obligations, digest


def _check(root):
    _project(root)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(root)
        return run_verify("manifests", root).semantic_checks[0]


def test_shared_source_keeps_distinct_owner_and_property_ids(tmp_path):
    from maid_runner.core.semantic_reconciliation import validate_semantic_check

    check = _check(tmp_path)
    left = _planned(tmp_path)
    right = _planned(tmp_path, "manifests/peer.manifest.yaml")
    other = replace(
        check,
        manifest_path=right[0],
        obligation_ids=tuple(o.obligation_id for o in right[3]),
    )
    assert set(other.obligation_ids).isdisjoint(check.obligation_ids)
    assert validate_semantic_check(*left, check) is None
    assert validate_semantic_check(*right, other) is None
    for wrong in (
        check,
        replace(other, obligation_ids=check.obligation_ids),
        replace(other, qualified_name="other"),
    ):
        with pytest.raises(ValueError):
            validate_semantic_check(*right, wrong)


def test_contradictory_missing_duplicate_and_stale_checks_are_rejected(tmp_path):
    from maid_runner.core.semantic_reconciliation import validate_semantic_check

    check = _check(tmp_path)
    plan = _planned(tmp_path)
    e = check.evidence
    ids = check.obligation_ids
    for wrong in (
        replace(e, file_path="other.py"),
        replace(e, source_digest="sha256:" + "0" * 64),
        replace(e, status="satisfied"),
        replace(e, contract_digest="wrong"),
        replace(e, properties=e.properties[::-1]),
        replace(e, properties=e.properties[:1] * 3),
        replace(e, properties=e.properties[1:]),
    ):
        with pytest.raises(ValueError):
            validate_semantic_check(*plan, replace(check, evidence=wrong))
    for invalid in (ids[:-1], ids[:1] * 3, ids[::-1], ids + ids):
        with pytest.raises(ValueError):
            validate_semantic_check(*plan, replace(check, obligation_ids=invalid))
    for field in (
        {"rule": "other"},
        {"manifest_path": "manifests/peer.manifest.yaml"},
        {"signature": "(int)"},
        {"evidence_kind": "runtime"},
    ):
        with pytest.raises(ValueError):
            rows = tuple(replace(o, **field) for o in plan[3])
            validate_semantic_check(
                *plan[:3],
                rows,
                plan[4],
                replace(check, obligation_ids=tuple(r.obligation_id for r in rows)),
            )

    # A worker returning a different target with otherwise valid evidence
    # must not be allowed to discharge the selected obligations.
    with pytest.MonkeyPatch.context() as mp:

        def wrong_target(*args):
            return replace(e, file_path="other.py")

        mp.setattr(
            "maid_runner.core.verification_requirements.run_exhaustive_check",
            wrong_target,
        )
        report = _cli(tmp_path, VERIFY + ["--json"], 1)
        assert not report.get("semantic_checks")
        assert {
            row["status"] for row in report["requirements"] if row["rule"] == "property"
        } == {"inconclusive"}


def test_strategy_and_domain_substitution_cannot_discharge_requirements(tmp_path):
    from maid_runner.core.semantic_reconciliation import validate_semantic_check

    check = _check(tmp_path)
    planned = _planned(tmp_path)
    for invalid in (
        replace(check, method="generated"),
        replace(check, method="transition"),
        replace(check, domains=(("a", 42, 42), ("b", False, True))),
        replace(check, domains=check.domains[::-1]),
    ):
        with pytest.raises(ValueError):
            validate_semantic_check(*planned, invalid)


def test_saved_inspection_is_passive_and_preserves_disclosure(tmp_path):
    _project(tmp_path)
    marker = tmp_path.parent / (tmp_path.name + ".seen")
    source = tmp_path / "calc.py"
    source.write_text(f"open({str(marker)!r}, 'w').close()\n" + source.read_text())
    saved = _cli(tmp_path, VERIFY + VIEW, 1)
    assert marker.exists()
    marker.unlink()
    path = tmp_path.parent / (tmp_path.name + ".json")
    read = ["obligations", M, "--report", str(path), "--json"]
    path.write_text(json.dumps(saved))
    assert _cli(tmp_path, read, 1) == saved
    envelope = saved["obligations"]
    check = envelope["semantic_checks"][0]
    for change in (
        dict(method="generated"),
        dict(obligation_ids=check["obligation_ids"][::-1]),
        dict(manifest_path="manifests/peer.manifest.yaml"),
        dict(domains=[["a", 42, 42], ["b", False, True]]),
    ):
        report = dict(envelope, semantic_checks=[dict(check, **change)])
        body = {k: v for k, v in report.items() if k != "provenance"}
        report["provenance"] = hashlib.sha256(
            json.dumps(
                [report["context_digest"], saved["success"], body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        path.write_text(json.dumps(dict(saved, obligations=report)))
        assert "error" in _cli(tmp_path, read, 2)
    assert not marker.exists()
    _cli(tmp_path, VERIFY + ["--packet", "--json"], 1)
    records = json.loads((tmp_path / ".maid/last-failure-packet.json").read_text())[
        "counterexamples"
    ]["records"]
    assert records and all(r.get("witness") is None for r in records)


def test_fail_fast_and_mixed_requirements_keep_trust_and_packet_scope(tmp_path):
    d = _project(tmp_path)
    d["assumptions"] = [
        dict(
            id="external",
            dependency="Calculator",
            guarantee="Exact values",
            evidence="external",
        )
    ]
    art = d["files"]["create"][0]["artifacts"][0]
    art["assumption_ids"] = ["external"]
    art["verification"] = {"require": ["runtime", "knockout"]}
    (tmp_path / M).write_text(yaml.safe_dump(d))
    packet = tmp_path.parent / (tmp_path.name + ".packet")
    report = _cli(
        tmp_path, VERIFY + ["--fail-fast", "--packet", str(packet), "--json"], 1
    )
    rows = [
        r for r in report["requirements"] if r["scope"] == "artifact" and r["required"]
    ]
    assert {"coverage", "knockout", "property"} == {r["rule"] for r in rows}
    assert any(r["rule"] == "property" and r["status"] == "failed" for r in rows)
    assert all(r["status"] == "satisfied" for r in rows if r["rule"] != "property")
    assert {r["obligation_id"] for r in rows} <= set(
        report["trust_boundaries"]["declarations"][0]["obligation_ids"]
    )
    assert json.loads(packet.read_text())["requirements"] == report["requirements"]
    # A later owner must remain unresolved on an early stop.
    for src, dst in [
        (M, "manifests/peer.manifest.yaml"),
        ("calc.py", "peer.py"),
        ("test_calc.py", "test_peer.py"),
    ]:
        (tmp_path / dst).write_text(
            (tmp_path / src).read_text().replace("calc", "peer")
        )
    partial = _cli(tmp_path, VERIFY + ["--fail-fast", "--json"], 1)
    pending = [
        r
        for r in partial["requirements"]
        if r["rule"] == "property" and r["status"] == "pending"
    ]
    assert len(pending) == 3 and len({r["manifest"] for r in pending}) == 1


def test_python_only_cli_and_legacy_reports_retain_identity(tmp_path):
    d = _project(tmp_path)
    assert "violating=2" in _cli(tmp_path, VERIFY + ["--summary"], 1)
    assert _cli(tmp_path, VERIFY + VIEW, 1)["obligations"]["version"] == 4
    del d["files"]["create"][0]["artifacts"][0]["contract"]
    for version in (1, 2, 3):
        if version == 2:
            d["verification"] = {"require": ["structural"]}
        if version == 3:
            d["assumptions"] = [
                dict(
                    id="bank",
                    dependency="Bank",
                    guarantee="Settlement",
                    evidence="mocked",
                )
            ]
        (tmp_path / M).write_text(yaml.safe_dump(d))
        view = _cli(tmp_path, VERIFY + VIEW, 0)
        assert view["obligations"]["version"] == version
        assert "semantic_checks" not in view["obligations"]
        path = tmp_path.parent / (tmp_path.name + ".json")
        path.write_text(json.dumps(view))
        assert (
            _cli(tmp_path, ["obligations", M, "--report", str(path), "--json"], 0)
            == view
        )
