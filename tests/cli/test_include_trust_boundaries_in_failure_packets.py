"""Failure packet evidence must stay scoped, bounded and safe to clear."""

from dataclasses import replace
import json
import os
from pathlib import Path
import textwrap

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.failure_packet import (
    build_failure_packet,
    clear_failure_packet,
    write_failure_packet,
)
from maid_runner.core.result import (
    ErrorCode,
    Location,
    ValidationError,
    VerificationResult,
    VerificationStageResult,
)
from maid_runner.core.trust_boundaries import TrustBoundary
from maid_runner.core.types import Assumption

M = "manifests/pay.manifest.yaml"
COMMAND = ["verify", "--json", "--no-changed-scope"]


def _project(root, monkeypatch):
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    Path("pay.py").write_text(
        "def authorize() -> bool:\n    ok=True\n    return ok\n\ndef capture() -> bool:\n    ok=True\n    return ok\n"
    )
    Path("test_pay.py").write_text(
        "from pay import authorize,capture\n\ndef test_pay():\n    assert authorize() and callable(capture)\n"
    )
    assumptions = [
        dict(
            id="gateway",
            dependency="BANK_CANARY",
            guarantee="SETTLEMENT_CANARY",
            evidence="mocked",
        ),
        dict(
            id="rollback", dependency="Ledger", guarantee="Atomic", evidence="external"
        ),
    ]
    arts = [
        dict(kind="function", name=n, assumption_ids=ids, args=[], returns="bool")
        for n, ids in (("authorize", ["gateway"]), ("capture", ["gateway", "rollback"]))
    ]
    d = dict(
        schema="2",
        goal="Fake payment",
        type="feature",
        files=dict(create=[dict(path="pay.py", artifacts=arts)], read=["test_pay.py"]),
        validate=["python -m pytest test_pay.py -q"],
        assumptions=assumptions,
        verification=dict(require=["runtime"]),
    )
    Path(M).write_text(yaml.safe_dump(d))
    return root.parent / (root.name + ".packet")


def _boundary(name="bank", key="function:capture"):
    return TrustBoundary(
        M,
        Assumption(name, "BANK_CANARY", "SETTLEMENT_CANARY", "mocked"),
        False,
        True,
        (("pay.py", key),),
        ("v1:" + "a" * 64,),
    )


def _packet(tmp_path, rows, known=True):
    error = ValidationError(
        ErrorCode.INTERNAL_ERROR, "test", location=Location(file=M) if known else None
    )
    result = VerificationResult(
        (VerificationStageResult("tests", False, _errors=(error,)),),
        trust_boundaries=rows,
    )
    return build_failure_packet(COMMAND, 1, tmp_path, result)


def _delta(path, packet):
    write_failure_packet(packet, path)
    content = path.read_bytes()
    base = json.loads(content)
    del base["trust_boundaries"]
    write_failure_packet(base, path)
    return len(content) - len(path.read_bytes())


def test_failed_settlement_packet_matches_the_report_and_shares_assumptions_once(
    tmp_path, monkeypatch, capsys
):
    path = _project(tmp_path, monkeypatch)
    for failed, names in (
        ("capture", ["gateway", "rollback"]),
        ("authorize", ["gateway"]),
    ):
        if failed == "authorize":
            Path("test_pay.py").write_text(
                "from pay import authorize,capture\n\ndef test_pay():\n    assert callable(authorize) and capture() is True\n"
            )
        assert main(COMMAND + ["--packet", str(path)]) == 1
        report = json.loads(capsys.readouterr().out)
        packet = json.loads(path.read_text())
        trust = packet["trust_boundaries"]
        assert trust["attribution"] == "artifact"
        assert [b["id"] for b in trust["declarations"]] == names
        failed_id = next(
            r["obligation_id"]
            for r in report["requirements"]
            if r["rule"] == "coverage" and r["qualified_name"] == failed
        )
        for b in trust["declarations"]:
            ref = next(
                x
                for x in report["trust_boundaries"]["declarations"]
                if x["id"] == b["id"]
            )
            assert b["failed_obligation_ids"] == [failed_id]
            assert all(
                b[k] == ref[k]
                for k in (
                    "manifest_path",
                    "evidence",
                    "artifact_keys",
                    "obligation_ids",
                    "manifest_wide",
                )
            )


def test_unknown_owner_never_implies_an_artifact_link(tmp_path):
    trust = _packet(tmp_path, (_boundary(),), False)["trust_boundaries"]
    assert trust["attribution"] == "unknown" and not trust["declarations"]
    other = replace(_boundary(), manifest_path="manifests/other.manifest.yaml")
    scoped = _packet(tmp_path, (_boundary(), other))["trust_boundaries"]
    assert [item["manifest_path"] for item in scoped["declarations"]] == [M]
    known = _packet(tmp_path, (_boundary(),))["trust_boundaries"]
    assert (
        known["attribution"] == "manifest-only"
        and known["declarations"][0]["failed_obligation_ids"] == []
    )


def test_captured_boundaries_survive_manifest_removal(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    result = run_verify("manifests", tmp_path)
    Path(M).unlink()
    packet = build_failure_packet(COMMAND, 1, tmp_path, result)
    assert [e["id"] for e in packet["trust_boundaries"]["declarations"]] == [
        "gateway",
        "rollback",
    ]


def test_trust_section_omits_sensitive_text_and_escapes_controls(tmp_path):
    packet = _packet(tmp_path, (_boundary(key="function:clé\x1bcolor"),))
    path = tmp_path / "packet"
    write_failure_packet(packet, path)
    trust = json.loads(path.read_text())["trust_boundaries"]
    assert trust["total"] == 1
    assert all(
        label not in str(trust)
        for label in (
            "BANK_CANARY",
            "SETTLEMENT_CANARY",
            str(tmp_path),
            "argv",
            "environment",
        )
    )
    assert b"\x1b" not in path.read_bytes()
    assert "\x1b" not in trust["declarations"][0]["artifact_keys"][0][1]


def test_oversize_projection_reports_omissions_within_utf8_budget(tmp_path):
    path = tmp_path / "packet"
    first = _boundary(key="function:é%")
    size = _delta(path, _packet(tmp_path, (first,)))
    exact = replace(
        first,
        artifact_keys=(("pay.py", first.artifact_keys[0][1] + "x" * (16384 - size)),),
    )
    packet = _packet(tmp_path, (exact,))
    assert _delta(path, packet) == 16384
    overflow = replace(
        exact, artifact_keys=(("pay.py", exact.artifact_keys[0][1] + "x"),)
    )
    trust = _packet(tmp_path, (overflow,))["trust_boundaries"]
    assert trust["total"] == trust["omitted"] == 1 and trust["declarations"] == []
    many = tuple(_boundary(f"a{i:03}") for i in range(150))
    packet = _packet(tmp_path, many)
    trust = packet["trust_boundaries"]
    assert trust == _packet(tmp_path, many[::-1])["trust_boundaries"]
    assert 0 < len(trust["declarations"]) == 150 - trust["omitted"] < 150
    assert _delta(path, packet) <= 16384


def test_malformed_or_linked_packets_refuse_overwrite_and_clear(tmp_path):
    valid = _packet(tmp_path, (_boundary(),))
    path = tmp_path / "packet"
    original = valid["trust_boundaries"]
    entry = original["declarations"][0]
    for malformed in (
        None,
        {},
        dict(original, extra=True),
        dict(original, omitted=-1),
        dict(original, total=True),
        dict(original, declarations=[dict(entry, guarantee="secret")]),
        dict(original, declarations=[dict(entry, obligation_ids=[123])]),
        dict(original, declarations=[dict(entry, manifest_path="../escape")]),
    ):
        bad = dict(valid, trust_boundaries=malformed)
        path.write_text(json.dumps(bad))
        before = path.read_bytes()
        with pytest.raises(ValueError):
            write_failure_packet(bad, tmp_path / "invalid")
        with pytest.raises(ValueError):
            write_failure_packet(valid, path)
        with pytest.raises(ValueError):
            clear_failure_packet(path)
        assert before == path.read_bytes()
    path.write_text(json.dumps(valid))
    before = path.read_bytes()
    for link in (os.symlink, os.link):
        alias = tmp_path / "alias"
        link(path, alias)
        with pytest.raises((ValueError, OSError)):
            write_failure_packet(valid, alias)
        with pytest.raises((ValueError, OSError)):
            clear_failure_packet(alias)
        assert before == path.read_bytes()
        alias.unlink()


def test_successful_repair_clears_assumptions_and_requirements_in_place(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch)
    assert main(COMMAND + ["--packet", str(path)]) == 1
    inode = path.stat().st_ino
    assert {"requirements", "trust_boundaries"} <= json.loads(path.read_text()).keys()
    Path("test_pay.py").write_text(
        "from pay import authorize,capture\n\ndef test_pay():\n    assert authorize() and capture()\n"
    )
    assert main(COMMAND + ["--packet", str(path)]) == 0
    cleared = json.loads(path.read_text())
    assert (
        not ({"requirements", "trust_boundaries"} & cleared.keys())
        and cleared["exit_code"] == 0
        and path.stat().st_ino == inode
    )
    write_failure_packet(_packet(tmp_path, (_boundary(),)), path)
    assert clear_failure_packet(path) and "trust_boundaries" not in json.loads(
        path.read_text()
    )


def test_legacy_packets_keep_existing_shapes_and_exit_codes(tmp_path):
    packet = _packet(tmp_path, ())
    assert "trust_boundaries" not in packet and packet["exit_code"] == 1
    path = tmp_path / "packet"
    write_failure_packet(packet, path)
    assert json.loads(path.read_text()) == packet and clear_failure_packet(path)


def test_documented_mocked_settlement_example_runs_without_external_calls(
    tmp_path, monkeypatch, capsys
):
    text = (
        Path(__file__).resolve().parents[2] / "docs/reference/examples.rst"
    ).read_text()
    monkeypatch.chdir(tmp_path)
    for filename in (M, "pay.py", "test_pay.py"):
        block = (
            text.split(".. settlement-file " + filename + "\n")[1]
            .split("\n\n", 1)[1]
            .split("\n\n.. end-settlement-file")[0]
        )
        path = Path(filename)
        path.parent.mkdir(exist_ok=True)
        path.write_text(textwrap.dedent(block))
    assert main(COMMAND) == 0
    assert json.loads(capsys.readouterr().out)["trust_boundaries"]["counts"] == dict(
        mocked=1, external=1, unverified=0
    )
    test = Path("test_pay.py")
    test.write_text(
        test.read_text().replace("assert capture()", "assert callable(capture)")
    )
    packet = tmp_path.parent / (tmp_path.name + ".doc")
    assert main(COMMAND + ["--packet", str(packet)]) == 1
    assert [
        b["id"]
        for b in json.loads(packet.read_text())["trust_boundaries"]["declarations"]
    ] == ["gateway", "rollback"]


def test_unsafe_scopes_do_not_break_packet_writes_or_expand_assumptions(tmp_path):
    for path in ("/private/checkout/pay.py", "../private/pay.py", "C:/private/pay.py"):
        bad = replace(_boundary("private"), artifact_keys=((path, "class:Payment"),))
        packet = _packet(tmp_path, (bad, _boundary()))
        target = tmp_path / "packet"
        write_failure_packet(packet, target)
        trust = json.loads(target.read_text())["trust_boundaries"]
        assert [b["id"] for b in trust["declarations"]] == ["bank"]
        assert "private" not in str(trust)
        assert trust["omitted"] == 1


def test_embedded_paths_in_signatures_are_omitted_as_complete_entries(tmp_path):
    from maid_runner.core.types import ArtifactKind, ArtifactSpec

    path = tmp_path / "packet"
    for secret in (
        str(tmp_path / "private.ini"),
        r"C:\private\config.ini",
        "https://service.invalid/private",
    ):
        art = ArtifactSpec(
            ArtifactKind.FUNCTION, "charge", signature=f"(config='{secret}')"
        )
        packet = _packet(
            tmp_path, (_boundary("private", art.contract_key()), _boundary())
        )
        write_failure_packet(packet, path)
        section = json.loads(path.read_text())["trust_boundaries"]
        assert section["total"] == 2 and section["omitted"] == 1
        assert [entry["id"] for entry in section["declarations"]] == ["bank"]
        assert "private" not in str(section)
        section["declarations"][0]["artifact_keys"][0][1] = art.contract_key()
        with pytest.raises(ValueError):
            write_failure_packet(dict(packet, trust_boundaries=section), path)


def test_packet_omits_sensitive_ordinary_keys_and_keeps_escaped_owners_distinct(
    tmp_path,
):
    owners = [
        "manifests/pay\tments.manifest.yaml",
        "manifests/pay<U+0009>ments.manifest.yaml",
        "manifests/pay%000009ments.manifest.yaml",
    ]
    keys = (("pay.py", "function:a\tz"), ("pay.py", "function:a$z"))
    rows = tuple(
        replace(_boundary(), manifest_path=p, artifact_keys=keys) for p in owners
    )
    errors = tuple(
        ValidationError(ErrorCode.INTERNAL_ERROR, "test", location=Location(file=p))
        for p in owners
    )
    result = VerificationResult(
        (VerificationStageResult("tests", False, _errors=errors),),
        trust_boundaries=rows,
    )
    out = tmp_path / "packet"
    packet = build_failure_packet(COMMAND, 1, tmp_path, result)
    write_failure_packet(packet, out)
    trust = json.loads(out.read_text())["trust_boundaries"]
    assert trust["total"] == 3 and trust["omitted"] == 0
    assert len({item["manifest_path"] for item in trust["declarations"]}) == 3
    assert all(
        item["artifact_keys"] == sorted(item["artifact_keys"])
        for item in trust["declarations"]
    )
    for entry in trust["declarations"]:
        assert len({tuple(key) for key in entry["artifact_keys"]}) == 2
        assert ["pay.py", "function:a$z"] in entry["artifact_keys"]
        assert "\t" not in entry["manifest_path"]
        assert all("\t" not in part for key in entry["artifact_keys"] for part in key)
    unsafe = _boundary("unsafe", key="function:charge API_TOKEN=CANARY")
    packet = _packet(tmp_path, (_boundary(), unsafe))
    write_failure_packet(packet, out)
    trust = json.loads(out.read_text())["trust_boundaries"]
    assert "CANARY" not in str(trust) and trust["omitted"] == 1
    assert [item["id"] for item in trust["declarations"]] == ["bank"]


def test_packet_rejects_opaque_commands_in_signatures_and_names(tmp_path):
    from maid_runner.core.types import ArtifactKind, ArtifactSpec

    canary = "curl -H Authorization:Bearer-CANARY"
    public = ArtifactSpec(ArtifactKind.FUNCTION, "charge", signature="(int)")
    target = tmp_path / "packet"
    for key in (
        replace(public, signature=canary).contract_key(),
        "function:" + canary,
        "method:Pay.charge;CANARY",
        "function:charge|CANARY",
    ):
        section_packet = _packet(
            tmp_path,
            (_boundary("unsafe", key), _boundary("safe", public.contract_key())),
        )
        write_failure_packet(section_packet, target)
        trust = json.loads(target.read_text())["trust_boundaries"]
        assert [e["id"] for e in trust["declarations"]] == ["safe"]
        assert trust["declarations"][0]["artifact_keys"] == [
            ["pay.py", public.contract_key()]
        ]
        assert trust["omitted"] == 1 and "CANARY" not in str(trust)
        trust["declarations"][0]["artifact_keys"][0][1] = key
        before = target.read_bytes()
        with pytest.raises(ValueError):
            write_failure_packet(dict(section_packet, trust_boundaries=trust), target)
        assert target.read_bytes() == before


def test_packet_rejects_command_paths_at_both_identity_levels(tmp_path):
    out = tmp_path / "packet"
    safe = replace(
        _boundary(), artifact_keys=(("My package/Pay now.py", "function:pay"),)
    )
    for value in (
        "python /private/checkout/pay.py --key CANARY",
        "curl -H 'Authorization: Bearer CANARY' service",
        "cat secrets.txt | echo CANARY",
        "tool --token CANARY.py",
        "tool --token CANARY.manifest.yaml",
    ):
        entry = replace(_boundary("command"), artifact_keys=((value, "function:pay"),))
        packet = _packet(tmp_path, (safe, entry))
        write_failure_packet(packet, out)
        trust = json.loads(out.read_text())["trust_boundaries"]
        assert trust["omitted"] == 1 and "CANARY" not in str(trust)
        assert (
            trust["declarations"][0]["artifact_keys"][0][0] == "My package/Pay now.py"
        )
        for owner in (False, True):
            invalid = json.loads(out.read_text())
            item = invalid["trust_boundaries"]["declarations"][0]
            if owner:
                item["manifest_path"] = value
            else:
                item["artifact_keys"][0][0] = value
            with pytest.raises(ValueError):
                write_failure_packet(invalid, out)
            assert json.loads(out.read_text()) == packet


def test_repo_failure_retains_owner_outside_task_test_selection(tmp_path):
    excluded = replace(_boundary(), in_test_scope=False)
    other = replace(excluded, manifest_path="manifests/other.manifest.yaml")
    error = ValidationError(
        ErrorCode.FILE_NOT_FOUND, "missing", location=Location(file=M)
    )
    stage = VerificationStageResult("implementation", False, _errors=(error,))
    result = VerificationResult((stage,), trust_boundaries=(excluded, other))
    packet = build_failure_packet(COMMAND, 1, tmp_path, result)
    section = packet["trust_boundaries"]
    assert section["attribution"] == "manifest-only"
    assert [b["manifest_path"] for b in section["declarations"]] == [M]
    assert section["declarations"][0]["failed_obligation_ids"] == []


def test_mixed_owner_retains_independent_scope_without_false_artifact_link(tmp_path):
    from maid_runner.core.verification_obligation import VerificationObligation
    from maid_runner.core.verification_requirements import VerificationRequirement
    from maid_runner.core.requirement_verdict import apply_verification_requirements

    expected = VerificationObligation(
        manifest_path=M,
        scope="artifact",
        rule="coverage",
        evidence_kind="runtime",
        required=True,
        requirement="authorize executed",
        qualified_name="authorize",
        artifact_kind="function",
        file_path="pay.py",
    )
    plan = VerificationRequirement(expected, ("manifest:" + M,))
    missing = replace(
        plan,
        obligation=replace(
            expected,
            status="failed",
            diagnostic="Check failed",
            source="artifact_coverage",
        ),
    )
    error = ValidationError(
        ErrorCode.FILE_NOT_FOUND, "missing", location=Location(file=M)
    )
    stage = VerificationStageResult("implementation", False, _errors=(error,))
    gateway = replace(
        _boundary("gateway", "function:authorize"),
        obligation_ids=(expected.obligation_id,),
    )
    result = apply_verification_requirements(
        VerificationResult(
            (stage,),
            expected_requirements=(plan,),
            requirements=(missing,),
            trust_boundaries=(gateway, _boundary("rollback")),
        )
    )
    packet = build_failure_packet(COMMAND, 1, tmp_path, result)
    path = tmp_path / "packet"
    write_failure_packet(packet, path)
    section = json.loads(path.read_text())["trust_boundaries"]
    assert section["attribution"] == "mixed"
    assert {b["id"]: b["failed_obligation_ids"] for b in section["declarations"]} == {
        "gateway": [expected.obligation_id],
        "rollback": [],
    }
    assert len(section["declarations"]) == 2
    assert {e["id"]: e["artifact_keys"] for e in section["declarations"]} == {
        "gateway": [["pay.py", "function:authorize"]],
        "rollback": [["pay.py", "function:capture"]],
    }
