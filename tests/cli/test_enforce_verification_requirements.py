"""Whole-run evidence verdicts, safe inspection and repair diagnostics."""

from dataclasses import replace
import json
import subprocess
from pathlib import Path
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.result import VerificationResult, VerificationStageResult
from maid_runner.core.verification_obligation import VerificationObligation

M = "manifests/price.manifest.yaml"
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]
GOOD = "def price() -> int:\n    cost=4\n    return cost\n\ndef fee() -> int:\n    cost=3\n    return cost\n"


def _project(root, monkeypatch, policy="property", local=()):
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    Path("price.py").write_text(GOOD)
    Path("test_price.py").write_text(
        "from price import price,fee\n\ndef test_price():\n    assert price()==4 and fee()==3\n"
    )
    arts = [
        dict(kind="function", name=n, args=[], returns="int") for n in ("price", "fee")
    ]
    if local:
        arts[0]["verification"] = {"require": list(local)}
    d = dict(
        schema="2",
        type="feature",
        goal="Check price",
        files=dict(
            create=[dict(path="price.py", artifacts=arts)], read=["test_price.py"]
        ),
        validate=["python -m pytest test_price.py -q"],
    )
    if policy:
        d["verification"] = {"require": [policy]}
    Path(M).write_text(yaml.safe_dump(d))


def _json(capsys, args, exit_code):
    rc = main(args)
    out = capsys.readouterr().out
    assert rc == exit_code, out
    return json.loads(out)


def _expected():
    from maid_runner.core.verification_requirements import VerificationRequirement

    row = VerificationObligation(
        manifest_path=M,
        scope="artifact",
        rule="property",
        requirement="Price positive",
        evidence_kind="property",
        file_path="price.py",
        artifact_kind="function",
        qualified_name="price",
        required=True,
    )
    return VerificationRequirement(row, ("manifest:" + M,))


def _seen(req, status="satisfied"):
    return replace(
        req,
        obligation=replace(
            req.obligation,
            status=status,
            source="runner",
            diagnostic=None if status == "satisfied" else "missing",
        ),
    )


def test_only_satisfied_required_rows_discharge_the_gate():
    from maid_runner.core.requirement_verdict import (
        RequirementVerdict,
        evaluate_verification_requirements,
    )

    req = _expected()
    for status in (
        "failed",
        "pending",
        "unsupported",
        "skipped",
        "inconclusive",
        "satisfied",
    ):
        row = _seen(req, status)
        v = evaluate_verification_requirements(
            VerificationResult((), expected_requirements=(req,), requirements=(row,))
        )
        assert isinstance(v, RequirementVerdict)
        assert v.success == (status == "satisfied")
        assert v.unmet == (() if v.success else (row,))


def test_missing_duplicate_and_optional_rows_have_distinct_verdicts():
    from maid_runner.core.requirement_verdict import evaluate_verification_requirements

    req = _expected()
    optional = replace(req, obligation=replace(req.obligation, required=False))
    result = VerificationResult((), expected_requirements=(req,))
    missing = evaluate_verification_requirements(result)
    assert not missing.success and missing.unmet[0].obligation.status == "inconclusive"
    assert missing.unmet[0].obligation.obligation_id == req.obligation.obligation_id
    for rows in (
        (_seen(req), _seen(req)),
        (_seen(optional),),
        (_seen(replace(req, origins=("other",))),),
    ):
        assert not evaluate_verification_requirements(
            replace(result, requirements=rows)
        ).success
    assert not evaluate_verification_requirements(
        VerificationResult((), requirements=(_seen(req),))
    ).success
    assert evaluate_verification_requirements(
        VerificationResult((), expected_requirements=(optional,))
    ).success


def test_property_success_never_clears_a_failing_test():
    from maid_runner.core.requirement_verdict import evaluate_verification_requirements

    req = _expected()
    v = evaluate_verification_requirements(
        VerificationResult(
            (VerificationStageResult("tests", False),),
            expected_requirements=(req,),
            requirements=(_seen(req),),
        )
    )
    assert not v.success and not v.unmet


def test_handoff_requires_runtime_globally_and_knockout_locally(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, "runtime", ("knockout",))
    Path("price.py").write_text(GOOD.replace("cost=4", "cost=-1"))
    Path("test_price.py").write_text(
        """import os
from price import price,fee

def test_price():
    omit=os.getenv("OMIT_PRICE_CHECK")
    if omit=="knockout":
        try:
            price()
        except NotImplementedError:
            pass
    else:
        assert price()==4
    if omit!="coverage":
        assert fee()==3
"""
    )
    assert main(["plan", "lock", M]) == 0
    capsys.readouterr()
    Path("price.py").write_text(GOOD)
    args = VERIFY + ["--profile", "handoff", "--summary", "--json", "--keep-going"]
    rows = _json(capsys, args, 0)["requirements"]
    assert {
        (r["rule"], r["qualified_name"])
        for r in rows
        if r["scope"] == "artifact" and r["required"] and r["status"] == "satisfied"
    } == {("coverage", "price"), ("coverage", "fee"), ("knockout", "price")}
    for rule, name in (("coverage", "fee"), ("knockout", "price")):
        monkeypatch.setenv("OMIT_PRICE_CHECK", rule)
        failed = _json(capsys, args + ["--no-cache"], 1)
        assert "tests" in failed["passed_stages"] and not failed["success"]
        expected = next(
            r for r in rows if r["rule"] == rule and r["qualified_name"] == name
        )
        unmet = [
            r
            for r in failed["requirements"]
            if r["required"] and r["status"] != "satisfied" and r["scope"] == "artifact"
        ]
        assert [(r["obligation_id"], r["status"]) for r in unmet] == [
            (
                expected["obligation_id"],
                "failed" if rule == "coverage" else "inconclusive",
            )
        ]


def test_public_verify_and_cli_preserve_failures_across_views(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    result = run_verify("manifests", tmp_path)
    assert [s.name for s in result.stages if not s.success] == ["requirements"]
    for extra in (
        ["--json"],
        ["--summary", "--json"],
        VIEW,
        ["--attestation=", "--json"],
    ):
        payload = _json(capsys, VERIFY + extra, 1)
        assert not payload["success"] and "unsupported" in json.dumps(payload)
    for flags in ([], ["--summary"]):
        assert main(VERIFY + flags) == 1
        text = capsys.readouterr().out
        assert "unsupported" in text and "property" in text and "manifest:" + M in text

    for src, target in (
        (M, "manifests/peer.manifest.yaml"),
        ("test_price.py", "test_peer.py"),
        ("price.py", "peer.py"),
    ):
        Path(target).write_text(
            Path(src).read_text().replace("price", "peer").replace("fee", "tax")
        )
    Path(M).write_text(Path(M).read_text().replace("property", "structural"))
    filtered = _json(capsys, VERIFY + VIEW, 1)
    assert not filtered["success"] and filtered["obligations"]["manifest"] == M
    report = tmp_path.parent / (tmp_path.name + ".filtered")
    report.write_text(json.dumps(filtered))
    assert not _json(capsys, ["obligations", M, "--json", "--report", str(report)], 1)[
        "success"
    ]
    assert any(
        r["manifest"] == "manifests/peer.manifest.yaml" and r["status"] == "unsupported"
        for r in filtered["requirements"]
    )


def test_limits_skips_and_unsupported_kinds_block_required_verification(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, "knockout")
    rows = _json(capsys, VERIFY + ["--json", "--knockout-limit", "1", "--advisory"], 1)[
        "requirements"
    ]
    statuses = [
        r["status"]
        for r in rows
        if r["rule"] == "knockout" and r["scope"] == "artifact"
    ]
    assert len(statuses) == 2 and "satisfied" in statuses and "inconclusive" in statuses


def test_summary_json_and_failure_packets_agree_and_redact_diagnostics(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    monkeypatch.setenv("PRIVATE_TEST_VALUE", "CANARY123")
    packet = tmp_path.parent / (tmp_path.name + ".packet")
    baseline = _json(capsys, VERIFY + ["--json"], 1)["requirements"]
    summary = _json(
        capsys, VERIFY + ["--summary", "--json", "--packet", str(packet)], 1
    )
    assert baseline == summary["requirements"]
    data = json.loads(packet.read_text())
    assert data["requirements"] == baseline and "CANARY123" not in json.dumps(baseline)
    assert M in json.dumps(data["diagnostics"]) and "next_action" in json.dumps(
        data["diagnostics"]
    )
    test = Path("test_price.py")
    original = test.read_text()
    test.write_text(
        original
        + "\nimport os\ndef test_failure():\n    assert False, os.environ['PRIVATE_TEST_VALUE']\n"
    )
    Path(M).write_text(Path(M).read_text().replace("property", "runtime"))
    for options in ([], ["--summary"]):
        failure = _json(
            capsys, VERIFY + options + ["--json", "--packet", str(packet)], 1
        )
        assert "CANARY123" not in json.dumps(failure["requirements"])
        payload = json.loads(packet.read_text())
        assert "CANARY123" not in json.dumps(payload["requirements"])
        assert any(
            r["required"] and r["status"] != "satisfied"
            for r in failure["requirements"]
        )
    test.write_text(original)
    Path(M).write_text(Path(M).read_text().replace("runtime", "structural"))
    assert main(VERIFY + ["--packet", str(packet)]) == 0
    cleared = json.loads(packet.read_text())
    assert (
        cleared["exit_code"] == 0
        and cleared["diagnostics"] == []
        and "requirements" not in cleared
    )


def test_inspection_rejects_stale_incomplete_or_downgraded_reports(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    duplicate = yaml.safe_load(Path(M).read_text())
    duplicate["validate"] *= 2
    Path(M).write_text(yaml.safe_dump(duplicate))
    saved = _json(capsys, VERIFY + VIEW, 1)
    report = tmp_path.parent / (tmp_path.name + ".json")
    data = saved["obligations"]
    assert data["version"] == 2 and any(
        r.get("origins") and r["status"] == "unsupported" for r in data["records"]
    )
    read = ["obligations", M, "--json", "--report", str(report)]
    report.write_text(json.dumps(saved))
    assert _json(capsys, read, 1)["obligations"] == data
    from maid_runner.cli.commands.obligations import cmd_obligations
    import argparse

    for malformed in (123, ["not text"]):
        records = [dict(r, diagnostic=malformed) for r in saved["requirements"]]
        report.write_text(json.dumps(dict(saved, requirements=records)))
        assert "Invalid" in _json(capsys, read, 2)["error"]
        assert (
            cmd_obligations(
                argparse.Namespace(
                    manifest=M, manifest_dir="manifests", json=True, report=str(report)
                )
            )
            == 2
        )
        capsys.readouterr()
    for change in (
        dict(version=1),
        dict(records=[]),
        dict(records=[dict(r, required=False) for r in data["records"]]),
    ):
        report.write_text(json.dumps(dict(saved, obligations=dict(data, **change))))
        assert "error" in _json(capsys, read, 2)
    report.write_text(json.dumps(saved))
    Path(M).write_text(Path(M).read_text().replace("property", "runtime"))
    assert "error" in _json(capsys, read, 2)
    assert any(
        r["rule"] == "coverage" and r["required"] and r["status"] == "pending"
        for r in _json(capsys, read[:3], 1)["obligations"]["records"]
    )


def test_legacy_profiles_and_v1_reports_retain_compatibility(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, None)
    old = _json(capsys, VERIFY + VIEW, 0)
    assert main(["obligations", M]) == 1
    assert "Verification requirements" not in capsys.readouterr().out
    assert old["obligations"]["version"] == 1 and "requirements" not in old
    report = tmp_path.parent / (tmp_path.name + ".legacy")
    report.write_text(json.dumps(old))
    assert (
        _json(capsys, ["obligations", M, "--json", "--report", str(report)], 0) == old
    )


def test_explicit_stage_origins_round_trip(tmp_path, monkeypatch, capsys):
    _project(tmp_path, monkeypatch, "structural")
    for option, rule in (
        ("--require-plan-lock", "plan_lock"),
        ("--require-red-evidence", "plan_lock"),
        ("--strict-preview", "artifact_coverage"),
    ):
        code = main(VERIFY + VIEW + [option])
        data = json.loads(capsys.readouterr().out)
        assert code in (0, 1) and any(
            r["rule"] == rule and "option:" + rule in r["origins"]
            for r in data["requirements"]
        )
        path = tmp_path.parent / (tmp_path.name + ".explicit")
        path.write_text(json.dumps(data))
        replay = main(["obligations", M, "--json", "--report", str(path)])
        assert (
            replay == code
            and json.loads(capsys.readouterr().out)["requirements"]
            == data["requirements"]
        )


def test_excluded_policy_is_visible_but_advisory_on_replay(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "user.name=fixture",
            "commit",
            "-qm",
            "fixture",
        ],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    view = _json(capsys, VERIFY + VIEW + ["--test-scope", "task", "--since", "HEAD"], 0)
    path = tmp_path.parent / (tmp_path.name + ".excluded")
    path.write_text(json.dumps(view))
    replay = _json(capsys, ["obligations", M, "--json", "--report", str(path)], 0)
    for data in (view, replay):
        properties = [
            r for r in data["obligations"]["records"] if r["rule"] == "property"
        ]
        assert len(properties) == 2 and all(
            not r["required"]
            and r["status"] == "skipped"
            and r["origins"] == ["manifest:" + M]
            for r in properties
        )


def test_inconsistent_evidence_has_one_owned_diagnostic_in_every_output(tmp_path):
    from maid_runner.core.requirement_verdict import apply_verification_requirements
    from maid_runner.core.failure_packet import build_failure_packet
    from maid_runner.cli.commands._format import (
        format_verify_result,
        format_verify_summary,
    )

    req = _expected()
    optional = replace(req, obligation=replace(req.obligation, required=False))
    legitimate = apply_verification_requirements(
        VerificationResult((), expected_requirements=(optional,))
    )
    assert not legitimate.stages
    for planned, observed in (
        (req, ()),
        (req, (_seen(req), _seen(req))),
        (req, (_seen(replace(req, origins=("wrong",))),)),
        (optional, (_seen(optional), _seen(optional))),
        (optional, (_seen(replace(optional, origins=("wrong",))),)),
    ):
        outcome = apply_verification_requirements(
            VerificationResult(
                (), expected_requirements=(planned,), requirements=observed
            )
        )
        assert not outcome.stages[-1].success
        packet = build_failure_packet(["maid", "verify"], 1, tmp_path, outcome)
        assert len(packet["requirements"]) == 1
        row = packet["requirements"][0]
        assert row["obligation_id"] == req.obligation.obligation_id
        assert row["required"] == planned.obligation.required
        assert len(packet["diagnostics"]) == 1 and packet["manifest"]
        assert (
            row["status"] == "inconclusive"
            and row["manifest"] == M
            and row["origins"] == list(req.origins)
        )
        assert any(
            item["file"] == M
            and item["next_action"]
            and row["obligation_id"] in item["message"]
            for item in packet["diagnostics"]
        )
        for formatter in (format_verify_result, format_verify_summary):
            payload = json.loads(formatter(outcome, json_mode=True))
            assert payload["success"] is False and payload["requirements"] == [row]
            assert "inconclusive" in formatter(outcome)
