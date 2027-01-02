"""Behavioral checks for declaration scope, verification and passive replay."""

from dataclasses import replace
from pathlib import Path
import json
import subprocess
import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.obligation_evidence import expected_obligations
from maid_runner.core.types import Manifest, ArtifactKind, ArtifactSpec, FileSpec
from maid_runner.core.verify_summary import VerifySummary, build_verify_summary
from maid_runner.core.result import VerificationResult

M = "manifests/pay.manifest.yaml"
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]
READ = ["obligations", M, "--json"]


def _declarations():
    return [
        dict(
            id="gateway",
            dependency="Bank",
            guarantee="Success means settlement",
            evidence="mocked",
        ),
        dict(
            id="rollback",
            dependency="Ledger",
            guarantee="Atomic rollback",
            evidence="external",
        ),
    ]


def _owner():
    from maid_runner.core.types import Assumption

    arts = tuple(
        ArtifactSpec(ArtifactKind.FUNCTION, name, assumption_ids=ids)
        for name, ids in (
            ("authorize", ("gateway",)),
            ("capture", ("gateway", "rollback")),
        )
    )
    return Manifest(
        "pay",
        M,
        "pay",
        (("pytest", "tests"),),
        files_create=(FileSpec("pay.py", arts),),
        assumptions=tuple(Assumption(**d) for d in _declarations()),
    )


def _keys(m):
    return tuple(
        (f.path, a.contract_key()) for f in m.files_create for a in f.artifacts
    )


def _project(root, monkeypatch):
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    Path("pay.py").write_text(
        "def authorize() -> int:\n    result=1\n    return result\n\ndef capture() -> int:\n    result=2\n    return result\n"
    )
    Path("test_pay.py").write_text(
        "from pay import authorize,capture\n\ndef test_pay():\n    assert authorize()==1 and capture()==2\n"
    )
    arts = [
        dict(kind="function", name=n, assumption_ids=ids, args=[], returns="int")
        for n, ids in (("authorize", ["gateway"]), ("capture", ["gateway", "rollback"]))
    ]
    d = dict(
        schema="2",
        goal="pay",
        type="feature",
        files=dict(create=[dict(path="pay.py", artifacts=arts)], read=["test_pay.py"]),
        validate=["python -m pytest test_pay.py -q"],
        assumptions=_declarations(),
    )
    Path(M).write_text(yaml.safe_dump(d))
    return d


def _json(capsys, args, code=0):
    rc = main(args)
    output = capsys.readouterr().out
    assert rc == code, output
    return json.loads(output)


def test_shared_gateway_and_rollback_have_exact_links_and_counts():
    from maid_runner.core.trust_boundaries import (
        TrustBoundary,
        project_trust_boundaries,
    )

    m = _owner()
    rows = expected_obligations(m, ("schema", "tests"), True)
    result = project_trust_boundaries(m, _keys(m), rows, True)
    assert len(result) == 2
    for boundary in result:
        assert isinstance(boundary, TrustBoundary)
        assert (
            boundary.manifest_path == M
            and boundary.in_test_scope
            and not boundary.manifest_wide
        )
        shared = boundary.assumption.id == "gateway"
        assert boundary.artifact_keys == tuple(
            sorted(_keys(m) if shared else _keys(m)[1:])
        )
        assert boundary.obligation_ids == tuple(
            sorted(
                r.obligation_id
                for r in rows
                if r.scope == "artifact" and (shared or r.qualified_name == "capture")
            )
        )


def test_unreferenced_assumptions_cover_only_the_owning_manifest():
    from maid_runner.core.trust_boundaries import project_trust_boundaries

    m = _owner()
    m = replace(
        m, assumptions=m.assumptions + (replace(m.assumptions[0], id="global"),)
    )
    rows = expected_obligations(m, ("tests",), True)
    global_row = next(
        b
        for b in project_trust_boundaries(m, _keys(m), rows, True)
        if b.assumption.id == "global"
    )
    assert global_row.manifest_wide and global_row.obligation_ids == tuple(
        r.obligation_id for r in rows
    )
    with pytest.raises(ValueError):
        project_trust_boundaries(
            m, _keys(m), (replace(rows[0], manifest_path="other.yaml"),), True
        )


def test_duplicate_local_ids_across_manifests_stay_distinct(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    for f in (M, "pay.py", "test_pay.py"):
        Path(f.replace("pay", "peer")).write_text(
            Path(f).read_text().replace("pay", "peer")
        )
    trust = _json(capsys, VERIFY + ["--json"])["trust_boundaries"]
    assert trust["counts"] == dict(mocked=2, external=2, unverified=0)
    assert len({(b["manifest_path"], b["id"]) for b in trust["declarations"]}) == 4


def test_overloads_replacements_and_reordering_preserve_scope():
    from maid_runner.core.trust_boundaries import project_trust_boundaries

    m = _owner()
    f = m.files_create[0]
    arts = tuple(
        replace(a, name="pay", signature=s)
        for a, s in zip(f.artifacts, ("(str)", "(int)"))
    )
    m = replace(m, files_create=(replace(f, artifacts=arts),))
    rows = expected_obligations(m, ("tests",), True)
    keys = _keys(m)
    result = project_trust_boundaries(m, keys, rows, True)
    assert result == project_trust_boundaries(
        replace(m, assumptions=m.assumptions[::-1]), keys[::-1], rows[::-1], True
    )
    assert result[1].obligation_ids == tuple(
        r.obligation_id for r in rows if r.signature == "(int)"
    )
    active = project_trust_boundaries(m, keys[:1], rows, True)
    assert len(active) == 1 and active[0].assumption.id == "gateway"
    assert active[0].obligation_ids == tuple(
        r.obligation_id for r in rows if r.signature == "(str)"
    )


def test_task_exclusions_and_early_failures_preserve_selected_boundaries(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path("pay.py").write_text("def missing(): return 1\n")
    run: VerificationResult = run_verify("manifests", tmp_path)
    summary: VerifySummary = build_verify_summary(run)
    assert (
        not summary.success
        and len(run.trust_boundaries) == 2
        and run.trust_boundaries == summary.trust_boundaries
    )
    data = _json(capsys, VERIFY + ["--json", "--delivered="], 1)
    assert data["trust_boundaries"]["counts"]["mocked"] == 1


def test_text_and_json_distinguish_checks_observations_and_assumptions(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    for args in (VERIFY, VERIFY + ["--summary"], VERIFY + VIEW[:-1]):
        assert main(args) == 0
        text = capsys.readouterr().out
        assert all(
            x in text
            for x in (
                "Declared assumptions",
                "gateway",
                "mocked",
                "external",
                "Success means settlement",
            )
        )
    full = _json(capsys, VERIFY + ["--json"])["trust_boundaries"]
    summary = _json(capsys, VERIFY + ["--summary", "--json"])["trust_boundaries"]
    assert full == summary and full["counts"] == dict(
        mocked=1, external=1, unverified=0
    )
    assert {b["id"]: b["evidence"] for b in full["declarations"]} == {
        "gateway": "mocked",
        "rollback": "external",
    }


def test_mocked_guarantees_never_change_policy_verdicts_or_schedule_producers(
    tmp_path, monkeypatch, capsys
):
    d = _project(tmp_path, monkeypatch)
    d["verification"] = {"require": ["property"]}
    Path(M).write_text(yaml.safe_dump(d))
    with_assumptions = _json(capsys, VERIFY + ["--json"], 1)
    del d["assumptions"]
    for a in d["files"]["create"][0]["artifacts"]:
        del a["assumption_ids"]
    Path(M).write_text(yaml.safe_dump(d))
    without = _json(capsys, VERIFY + ["--json"], 1)
    assert with_assumptions["requirements"] == without["requirements"]
    assert [s["name"] for s in with_assumptions["stages"]] == [
        s["name"] for s in without["stages"]
    ]


def test_passive_v3_replay_rejects_drift_stripping_and_downgrades(
    tmp_path, monkeypatch, capsys
):
    d = _project(tmp_path, monkeypatch)
    path = tmp_path.parent / (tmp_path.name + ".report")
    for policy in (False, True):
        if policy:
            d["verification"] = {"require": ["structural"]}
        Path(M).write_text(yaml.safe_dump(d))
        saved = _json(capsys, VERIFY + VIEW)
        data = saved["obligations"]
        assert data["version"] == 3
        read = READ + ["--report", str(path)]
        path.write_text(json.dumps(saved))
        assert _json(capsys, read) == saved
        downgraded = dict(data, version=2 if policy else 1)
        del downgraded["trust_boundaries"]
        path.write_text(json.dumps(dict(saved, obligations=downgraded)))
        assert "error" in _json(capsys, read, 2)
        t = data["trust_boundaries"]
        for change in (
            {"version": 1},
            {"version": 2},
            {"trust_boundaries": None},
            {"trust_boundaries": dict(t, counts={})},
            {"trust_boundaries": dict(t, declarations=[])},
        ):
            path.write_text(json.dumps(dict(saved, obligations=dict(data, **change))))
            assert "error" in _json(capsys, read, 2)
    path.write_text(json.dumps(saved))
    d["assumptions"][0]["guarantee"] = "Changed"
    Path(M).write_text(yaml.safe_dump(d))
    assert "error" in _json(capsys, read, 2)


def test_legacy_v1_and_v2_inspection_preserves_absent_policy_behavior(
    tmp_path, monkeypatch, capsys
):
    d = _project(tmp_path, monkeypatch)
    del d["assumptions"]
    for a in d["files"]["create"][0]["artifacts"]:
        del a["assumption_ids"]
    for version in (1, 2):
        if version == 2:
            d["verification"] = {"require": ["structural"]}
        Path(M).write_text(yaml.safe_dump(d))
        view = _json(capsys, VERIFY + VIEW)["obligations"]
        assert view["version"] == version and "trust_boundaries" not in view
        for flags in ([], ["--summary"]):
            assert main(VERIFY + flags) == 0
            assert "none declared" in capsys.readouterr().out.lower()
            assert "trust_boundaries" not in _json(capsys, VERIFY + flags + ["--json"])
        assert (
            main(READ[:-1]) == 1 and "none declared" in capsys.readouterr().out.lower()
        )


def test_inspection_without_report_links_pending_checks_without_execution(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path("test_pay.py").write_text("open('invoked','w').close()")
    view = _json(capsys, READ, 1)["obligations"]
    trust = view["trust_boundaries"]
    assert trust["counts"]["mocked"] == 1 and not Path("invoked").exists()
    assert set(trust["declarations"][0]["obligation_ids"]) == {
        r["obligation_id"] for r in view["records"] if r["scope"] == "artifact"
    }


def test_no_policy_replay_preserves_swapped_selection_with_unmatched_owner(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    for f in (M, "pay.py", "test_pay.py"):
        Path(f.replace("pay", "peer")).write_text(
            Path(f).read_text().replace("pay", "peer")
        )
    peer = "manifests/peer.manifest.yaml"
    d = yaml.safe_load(Path(peer).read_text())
    d["files"]["create"][0]["artifacts"] = [
        dict(kind="class", name="Service", assumption_ids=["gateway"]),
        dict(kind="attribute", name="amount", of="Service", type="int"),
    ]
    d["assumptions"] = d["assumptions"][:1]
    Path(peer).write_text(yaml.safe_dump(d))
    Path("peer.py").write_text("class Service:\n    amount: int=3\n")
    Path("test_peer.py").write_text(
        "from peer import Service\n\ndef test_service():\n    assert Service.amount==3\n"
    )

    def git(*args):
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=fixture@example.test",
                "-c",
                "user.name=fixture",
                *args,
            ],
            capture_output=True,
            check=True,
        )

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    report = tmp_path.parent / (tmp_path.name + ".selection")
    for selected in (M, peer):
        git("restore", "manifests")
        Path(selected).write_text(Path(selected).read_text() + "\n")
        saved = _json(
            capsys, VERIFY + VIEW + ["--test-scope", "task", "--since", "HEAD"]
        )
        report.write_text(json.dumps(saved))
        git("add", selected)
        git("commit", "-qm", "change selected baseline only")
        assert main(["obligations", M, "--report", str(report)]) == 0
        text = capsys.readouterr().out
        assert (
            "excluded" in text.lower()
            and "mocked=1" in text
            and f"external={int(selected==M)}" in text
        )
        replay = _json(capsys, READ + ["--report", str(report)])
        assert replay == saved
        trust = replay["obligations"]["trust_boundaries"]
        assert trust["counts"] == dict(
            mocked=1, external=int(selected == M), unverified=0
        )
        assert all(
            b["in_test_scope"] == (b["manifest_path"] == selected)
            for b in trust["declarations"]
        )
        assert (
            next(b for b in trust["declarations"] if b["manifest_path"] == peer)[
                "obligation_ids"
            ]
            == []
        )


def test_live_replacement_and_replay_never_widen_retired_links(
    tmp_path, monkeypatch, capsys
):
    d = _project(tmp_path, monkeypatch)
    d["created"] = "2026-06-01T00:00:00Z"
    Path(M).write_text(yaml.safe_dump(d))
    replacement = dict(
        kind="function", name="capture", args=[], returns="int", replaces="pay"
    )
    update = dict(
        schema="2",
        goal="Update",
        type="feature",
        created="2026-06-02T00:00:00Z",
        files=dict(
            edit=[dict(path="pay.py", artifacts=[replacement])], read=["test_update.py"]
        ),
        validate=["python -m pytest test_update.py -q"],
    )
    Path("test_update.py").write_text(
        "from pay import capture\n\ndef test_update():\n    assert capture()==2\n"
    )
    Path("manifests/update.manifest.yaml").write_text(yaml.safe_dump(update))
    saved = _json(capsys, VERIFY + VIEW)
    path = tmp_path.parent / (tmp_path.name + ".saved")
    path.write_text(json.dumps(saved))
    for out in (saved, _json(capsys, READ + ["--report", str(path)])):
        trust = out["obligations"]["trust_boundaries"]
        assert trust["counts"] == dict(mocked=1, external=0, unverified=0)
        assert [b["id"] for b in trust["declarations"]] == ["gateway"]
        assert trust["declarations"][0]["artifact_keys"] == [
            ["pay.py", "function:authorize"]
        ]

    del d["assumptions"]
    for art in d["files"]["create"][0]["artifacts"]:
        del art["assumption_ids"]
    Path(M).write_text(yaml.safe_dump(d))
    baseline = _json(capsys, VERIFY + VIEW)
    update["assumptions"] = _declarations()
    Path("manifests/update.manifest.yaml").write_text(yaml.safe_dump(update))
    peer_only = _json(capsys, VERIFY + VIEW)
    assert any(
        r["qualified_name"] == "capture" for r in baseline["obligations"]["records"]
    )
    for case in (peer_only, saved):
        assert case["obligations"]["records"] == baseline["obligations"]["records"]
        assert case["success"] == baseline["success"]


def test_duplicate_declarations_and_path_aliases_preserve_gate_and_links(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.trust_boundaries import project_trust_boundaries

    m = _owner()
    rows = expected_obligations(m, ("tests",), True)
    alias = replace(m, files_create=(replace(m.files_create[0], path="./pay.py"),))
    assert project_trust_boundaries(
        alias, _keys(alias), rows, True
    ) == project_trust_boundaries(m, _keys(m), rows, True)
    d = _project(tmp_path, monkeypatch)
    baseline = run_verify("manifests", tmp_path)
    spec = d["files"]["create"][0]
    spec["artifacts"].append(dict(spec["artifacts"][0]))
    Path(M).write_text(yaml.safe_dump(d))
    duplicated = run_verify("manifests", tmp_path)
    assert [(s.name, s.success) for s in baseline.stages] == [
        (s.name, s.success) for s in duplicated.stages
    ]
    assert duplicated.trust_boundaries == baseline.trust_boundaries
    view = _json(capsys, VERIFY + VIEW)["obligations"]
    assert view["trust_boundaries"]["counts"]["mocked"] == 1
    assert len({r["obligation_id"] for r in view["records"]}) == len(view["records"])


def test_invalid_artifact_paths_retain_existing_verification_errors(
    tmp_path, monkeypatch
):
    data = _project(tmp_path, monkeypatch)
    for path in ("../outside.py", str(tmp_path / "pay.py")):
        data["files"]["create"][0]["path"] = path
        plain = dict(data)
        plain.pop("assumptions")
        plain["files"] = dict(
            create=[
                dict(
                    path=path,
                    artifacts=[
                        {k: v for k, v in a.items() if k != "assumption_ids"}
                        for a in data["files"]["create"][0]["artifacts"]
                    ],
                )
            ],
            read=["test_pay.py"],
        )
        Path(M).write_text(yaml.safe_dump(plain))
        baseline = run_verify("manifests", tmp_path)
        Path(M).write_text(yaml.safe_dump(data))
        actual = run_verify("manifests", tmp_path)
        assert [(s.name, s.success) for s in actual.stages] == [
            (s.name, s.success) for s in baseline.stages
        ]
        assert actual.trust_boundaries == ()


def test_global_links_are_identical_on_fail_fast_and_delivery(
    tmp_path, monkeypatch, capsys
):
    data = _project(tmp_path, monkeypatch)
    data["assumptions"].append(
        dict(
            id="global",
            dependency="Network",
            guarantee="Network available",
            evidence="unverified",
        )
    )
    Path(M).write_text(yaml.safe_dump(data))
    for extra in (["--delivered="], []):
        if not extra:
            Path("pay.py").write_text("def absent(): return 0\n")
        saved = _json(capsys, VERIFY + VIEW + extra, 1)["obligations"]
        expected = {r["obligation_id"] for r in saved["records"]}
        assert any(
            r["rule"] == ("delivery_attestation" if extra else "tests")
            for r in saved["records"]
        )
        for flags in (["--json"], ["--summary", "--json"]):
            full = _json(capsys, VERIFY + flags + extra, 1)["trust_boundaries"]
            global_row = next(b for b in full["declarations"] if b["id"] == "global")
            assert set(global_row["obligation_ids"]) == expected
            assert full["declarations"] == saved["trust_boundaries"]["declarations"]


def test_unrepresentable_acceptance_does_not_block_ordinary_checks(
    tmp_path, monkeypatch, capsys
):
    data = _project(tmp_path, monkeypatch)
    data["acceptance"] = {"tests": [[]]}
    Path(M).write_text(yaml.safe_dump(data))
    run = run_verify("manifests", tmp_path)
    assert all(stage.success for stage in run.stages) and len(run.trust_boundaries) == 2
    view = _json(capsys, VERIFY + VIEW)["obligations"]
    assert view["trust_boundaries"]["counts"]["mocked"] == 1
    assert not any(r["rule"] == "acceptance" for r in view["records"])


@pytest.mark.skipif(
    Path("a\\b").name != "a\\b", reason="Literal backslash in a POSIX filename"
)
def test_nonrepresentable_owner_preserves_the_live_verdict_and_packet(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    owner = Path("manifests/pay\\ments.manifest.yaml")
    Path(M).rename(owner)
    source = owner.read_text()
    d = yaml.safe_load(source)
    del d["assumptions"]
    for a in d["files"]["create"][0]["artifacts"]:
        del a["assumption_ids"]
    owner.write_text(yaml.safe_dump(d))
    baseline = run_verify("manifests", tmp_path)
    owner.write_text(source)
    result = run_verify("manifests", tmp_path)
    assert [(s.name, s.success) for s in result.stages] == [
        (s.name, s.success) for s in baseline.stages
    ]
    assert all(s.success for s in result.stages)
    assert len(result.trust_boundaries) == 2 and all(
        not b.obligation_ids for b in result.trust_boundaries
    )
    Path("test_pay.py").write_text(
        "from pay import authorize,capture\n\ndef test_pay():\n    assert authorize() and not capture()\n"
    )
    path = tmp_path.parent / (tmp_path.name + ".owner")
    failed = _json(capsys, VERIFY + ["--json", "--packet", str(path)], 1)
    assert not failed["success"] and json.loads(path.read_text())["exit_code"] == 1
