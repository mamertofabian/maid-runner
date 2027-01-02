"""End-to-end finite-domain verification and passive inspection."""

from pathlib import Path
import json
import hashlib
import subprocess
import sys
import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.verify_summary import build_verify_summary

M = "manifests/math.manifest.yaml"
BAD = "def maximum(a: int, b: int) -> int:\n    return 0 if a==42 else max(a,b)\n"
GOOD = "def maximum(a: int, b: int) -> int:\n    return max(a,b)\n"
TEST = "from numbers_demo import maximum\n\ndef test_both():\n    assert maximum(1,2)==2 and maximum(3,2)==3\n"
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]
live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux supervision required",
)


def _project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("manifests").mkdir()
    Path("numbers_demo.py").write_text(BAD)
    Path("test_numbers.py").write_text(TEST)
    a = dict(
        kind="function",
        name="maximum",
        returns="int",
        args=[dict(name=n, type="int") for n in "ab"],
    )
    a["contract"] = dict(
        domains={"a": {"min": 42, "max": 42}, "b": {"min": 10, "max": 10}},
        ensures=[
            dict(id=k, expression=e)
            for k, e in [
                ("lower-a", "result >= a"),
                ("lower-b", "result >= b"),
                ("member", "result == a or result == b"),
            ]
        ],
    )
    d = dict(
        schema="2",
        goal="maximum",
        type="feature",
        files=dict(
            create=[dict(path="numbers_demo.py", artifacts=[a])],
            read=["test_numbers.py"],
        ),
        validate=["python -m pytest test_numbers.py -q"],
    )
    _save(d)
    return d, a


def _save(data):
    Path(M).write_text(yaml.safe_dump(data))


def _json(capsys, args, code):
    rc = main(args)
    out = capsys.readouterr().out
    assert rc == code, out
    return json.loads(out)


def _properties(payload):
    return [r for r in payload["requirements"] if r["rule"] == "property"]


@live
def test_maximum_semantics_alone_flip_the_full_verdict_and_repair_restores_it(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    c = a.pop("contract")
    _save(d)
    args = VERIFY + ["--json", "--artifact-coverage", "--knockout", "--no-cache"]
    before = _json(capsys, args, 0)
    c["domains"] = {n: {"min": 0, "max": 255} for n in "ab"}
    a["contract"] = c
    _save(d)
    failed = _json(capsys, args, 1)
    for data in (before, failed):
        assert {
            "schema",
            "behavioral",
            "implementation",
            "tests",
            "artifact_coverage",
            "knockout",
        } <= {s["name"] for s in data["stages"] if s["success"]}
    assert [s["name"] for s in failed["stages"] if not s["success"]] == ["requirements"]
    e = failed["semantic_checks"][0]["evidence"]
    assert (e["checked"], e["passed"], e["violating"]) == (65536, 65280, 256)
    assert [
        (p["violations"], p["first_failure"]["inputs"]) for p in e["properties"]
    ] == [(256, [42, 0]), (255, [42, 1]), (255, [42, 1])]
    Path("numbers_demo.py").write_text(GOOD)
    fixed = _json(capsys, args, 0)
    assert fixed["semantic_checks"][0]["evidence"]["passed"] == 65536
    assert [r["obligation_id"] for r in _properties(failed)] == [
        r["obligation_id"] for r in _properties(fixed)
    ]


@live
def test_each_property_has_one_stable_required_id_and_independent_status(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    a["contract"]["domains"]["b"] = dict(min=0, max=0)
    d["verification"] = a["verification"] = dict(require=["property"])
    _save(d)
    rows = _properties(_json(capsys, VERIFY + ["--json"], 1))
    assert len(rows) == 3 and all(r["required"] for r in rows)
    assert {r["property_id"]: r["status"] for r in rows} == {
        "lower-a": "failed",
        "lower-b": "satisfied",
        "member": "satisfied",
    }
    assert all(
        any(o.startswith("contract:") for o in r["origins"])
        and any(o.startswith("manifest:") for o in r["origins"])
        for r in rows
    )


@live
def test_uncontracted_property_requests_remain_unsupported(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    Path("numbers_demo.py").write_text(
        GOOD + "\ndef other() -> int:\n    n=3\n    return n\n"
    )
    Path("test_numbers.py").write_text(
        TEST
        + "\nfrom numbers_demo import other\ndef test_other():\n    assert other()==3\n"
    )
    d["files"]["create"][0]["artifacts"].append(
        dict(kind="function", name="other", args=[], returns="int")
    )
    d["verification"] = {"require": ["property"]}
    _save(d)
    rows = _properties(_json(capsys, VERIFY + ["--json"], 1))
    assert len(rows) == 4 and all(
        r["status"]
        == ("unsupported" if r["qualified_name"] == "other" else "satisfied")
        for r in rows
    )


@live
def test_profiles_and_task_scope_run_each_selected_contract_once(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    d["verification"] = a["verification"] = dict(require=["property"])
    _save(d)
    marker = tmp_path.parent / (tmp_path.name + ".calls")
    Path("numbers_demo.py").write_text(
        GOOD.replace(
            "    return",
            f"    if a==42:\n        with open({str(marker)!r},'a') as stream: stream.write('x')\n    return",
        )
    )
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "base",
        ],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    args = VERIFY + VIEW + ["--since", "HEAD", "--test-scope", "task"]
    excluded = _json(capsys, args, 0)
    assert not marker.exists() and all(
        r["status"] == "skipped" for r in _properties(excluded)
    )
    Path(M).write_text(Path(M).read_text() + "\n")
    _json(capsys, args, 0)
    assert marker.read_text() == "x"


def test_failed_prerequisites_and_fail_fast_preserve_unrun_obligations(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path("numbers_demo.py").write_text(
        GOOD.replace(
            "    return", "    if a==42: open('invoked','w').close()\n    return"
        )
    )
    for flags in (["--fail-fast"], ["--keep-going"]):
        data = _json(capsys, VERIFY + flags + ["--require-plan-lock", "--json"], 1)
        assert not Path("invoked").exists()
        assert len(_properties(data)) == 3 and all(
            r["status"] == "pending" for r in _properties(data)
        )


@live
def test_missing_stale_and_incomplete_semantic_evidence_cannot_pass(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    a["contract"]["requires"] = ["False"]
    _save(d)
    empty = _json(capsys, VERIFY + ["--json"], 1)
    assert empty["semantic_checks"][0]["evidence"]["eligible"] == 0
    assert all(r["status"] == "inconclusive" for r in _properties(empty))
    del a["contract"]["requires"]
    _save(d)
    Path("numbers_demo.py").write_text(
        GOOD.replace(
            "    return", "    if a==42: open('changed','w').close()\n    return"
        )
    )
    stale = _json(capsys, VERIFY + ["--json"], 1)
    assert all(r["status"] == "inconclusive" for r in _properties(stale))


@live
def test_semantic_success_cannot_override_a_failing_test_or_sibling(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    Path("numbers_demo.py").write_text(GOOD)
    Path("test_numbers.py").write_text(TEST.replace("==2", "==9"))
    failure = _json(capsys, VERIFY + ["--keep-going", "--json"], 1)
    assert not failure["success"] and any(
        s["name"] == "tests" and not s["success"] for s in failure["stages"]
    )
    Path("test_numbers.py").write_text(TEST + "\n")
    for src, dst in (
        (M, "manifests/peer.manifest.yaml"),
        ("test_numbers.py", "test_peer.py"),
    ):
        Path(dst).write_text(
            Path(src)
            .read_text()
            .replace("numbers_demo", "peer")
            .replace("test_numbers", "test_peer")
        )
    Path("peer.py").write_text(BAD)
    data = _json(capsys, VERIFY + VIEW + ["--keep-going"], 1)
    assert not data["success"] and {
        r["manifest"] for r in _properties(data) if r["status"] == "failed"
    } == {"manifests/peer.manifest.yaml"}


@live
def test_text_json_summary_api_and_failure_packets_agree(tmp_path, monkeypatch, capsys):
    from maid_runner.core.result import SemanticCheck, VerificationResult
    from maid_runner.core.verify_summary import VerifySummary

    _project(tmp_path, monkeypatch)
    run: VerificationResult = run_verify("manifests", tmp_path)
    summary: VerifySummary = build_verify_summary(run)
    assert run.semantic_checks == summary.semantic_checks
    check = run.semantic_checks[0]
    assert isinstance(check, SemanticCheck) and (
        check.manifest_path,
        check.qualified_name,
        check.method,
    ) == (M, "maximum", "exhaustive")
    assert (
        check.domains == (("a", 42, 42), ("b", 10, 10))
        and check.evidence.violating == 1
        and len(check.obligation_ids) == 3
    )
    packet = tmp_path.parent / (tmp_path.name + ".packet")
    for flags in ([], ["--summary"]):
        data = _json(capsys, VERIFY + flags + ["--packet", str(packet), "--json"], 1)
        assert data["semantic_checks"][0]["obligation_ids"] == list(
            check.obligation_ids
        )
        assert json.loads(packet.read_text())["requirements"] == data["requirements"]
        assert main(VERIFY + flags) == 1
        text = capsys.readouterr().out
        assert all(
            x in text
            for x in ("exhaustive", "42", "10", "lower-a", "violating", "actual")
        )


@live
def test_property_rows_preserve_shared_and_external_trust_links(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    d["assumptions"] = [
        dict(id="math", dependency="calculator", guarantee="exact", evidence="external")
    ]
    a["assumption_ids"] = ["math"]
    _save(d)
    data = _json(capsys, VERIFY + VIEW, 1)
    report = data["obligations"]
    assert report["version"] == 4
    trust = report["trust_boundaries"]
    assert trust["counts"]["external"] == 1
    assert set(r["obligation_id"] for r in _properties(data)) <= set(
        trust["declarations"][0]["obligation_ids"]
    )


def test_passive_inspection_never_imports_or_executes_targets(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path("numbers_demo.py").write_text("open('imported','w').close()\n" + GOOD)
    report = _json(capsys, ["obligations", M, "--json"], 1)["obligations"]
    assert report["version"] == 4 and report["semantic_checks"] == []
    assert {
        r["property_id"]
        for r in report["records"]
        if r["status"] == "pending" and r["rule"] == "property"
    } == {"lower-a", "lower-b", "member"}
    assert not Path("imported").exists()


@live
def test_v4_replay_rejects_swapped_downgraded_and_inconsistent_evidence(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    saved = _json(capsys, VERIFY + VIEW, 1)
    path = tmp_path.parent / (tmp_path.name + ".json")
    read = ["obligations", M, "--report", str(path), "--json"]
    path.write_text(json.dumps(saved))
    assert _json(capsys, read, 1) == saved
    report = saved["obligations"]
    assert report["version"] == 4
    for change in (
        dict(version=2),
        dict(semantic_checks=[]),
        dict(
            semantic_checks=[
                dict(
                    report["semantic_checks"][0],
                    manifest_path="manifests/other.manifest.yaml",
                )
            ]
        ),
    ):
        path.write_text(json.dumps(dict(saved, obligations=dict(report, **change))))
        assert "error" in _json(capsys, read, 2)
    path.write_text(json.dumps(saved))
    Path("numbers_demo.py").write_text(GOOD)
    assert "error" in _json(capsys, read, 2)


def test_legacy_profiles_and_v1_to_v3_reports_retain_compatibility(
    tmp_path, monkeypatch, capsys
):
    d, a = _project(tmp_path, monkeypatch)
    del a["contract"]
    for v in (1, 2, 3):
        if v == 2:
            d["verification"] = dict(require=["structural"])
        if v == 3:
            d["assumptions"] = [
                dict(
                    id="bank", dependency="gateway", guarantee="paid", evidence="mocked"
                )
            ]
        _save(d)
        data = _json(capsys, VERIFY + VIEW, 0)
        assert (
            data["obligations"]["version"] == v
            and "semantic_checks" not in data["obligations"]
        )


@live
def test_saved_semantic_evidence_rejects_impossible_counts_and_invalid_witnesses(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    saved = _json(capsys, VERIFY + VIEW, 1)
    check = saved["obligations"]["semantic_checks"][0]
    evidence = check["evidence"]
    props = evidence["properties"]
    path = tmp_path.parent / (tmp_path.name + ".json")

    def digest(report):
        body = {k: v for k, v in report.items() if k != "provenance"}
        return hashlib.sha256(
            json.dumps(
                [report["context_digest"], saved["success"], body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()

    assert digest(saved["obligations"]) == saved["obligations"]["provenance"]
    for change in (
        dict(properties=[dict(props[0], violations=0), *props[1:]]),
        dict(
            properties=[
                dict(p, first_failure=dict(p["first_failure"], inputs=[43, 10]))
                for p in props
            ]
        ),
        dict(candidates=2),
        dict(violating=0),
        dict(properties=[dict(p, violations=0, first_failure=None) for p in props]),
        dict(properties=[dict(p, first_failure=None) for p in props]),
        dict(
            properties=[
                dict(p, first_failure=dict(p["first_failure"], actual=2**63))
                for p in props
            ]
        ),
    ):
        altered = dict(check, evidence=dict(evidence, **change))
        report = dict(saved["obligations"], semantic_checks=[altered])
        report["provenance"] = digest(report)
        path.write_text(json.dumps(dict(saved, obligations=report)))
        assert "error" in _json(
            capsys, ["obligations", M, "--report", str(path), "--json"], 2
        )


@live
def test_ignored_target_changed_by_green_test_invalidates_semantic_evidence(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path(".gitignore").write_text("numbers_demo.py\n__pycache__/\n.pytest_cache/\n")
    Path("test_numbers.py").write_text(
        TEST
        + f"    from pathlib import Path\n    Path('numbers_demo.py').write_text({GOOD!r})\n"
    )
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "base",
        ],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    assert (
        subprocess.run(["git", "check-ignore", "-q", "numbers_demo.py"]).returncode == 0
    )
    failed = _json(capsys, VERIFY + ["--json", "--keep-going"], 1)
    assert Path("numbers_demo.py").read_text() == GOOD
    assert any(s["name"] == "tests" and s["success"] for s in failed["stages"])
    assert len(_properties(failed)) == 3 and all(
        r["status"] == "inconclusive" for r in _properties(failed)
    )


@live
def test_later_worker_cannot_invalidate_an_earlier_ignored_target_silently(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    Path("numbers_demo.py").write_text(GOOD)
    Path(".gitignore").write_text("numbers_demo.py\n__pycache__/\n.pytest_cache/\n")
    Path("manifests/peer.manifest.yaml").write_text(
        Path(M)
        .read_text()
        .replace("numbers_demo", "peer")
        .replace("test_numbers", "test_peer")
    )
    Path("test_peer.py").write_text(TEST.replace("numbers_demo", "peer"))
    Path("peer.py").write_text(
        GOOD.replace(
            "    return",
            f"    if a==42:\n        from pathlib import Path\n        Path('numbers_demo.py').write_text({BAD!r})\n    return",
        )
    )
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "base",
        ],
    ):
        subprocess.run(["git", *args], check=True, capture_output=True)
    failed = _json(capsys, VERIFY + ["--json", "--keep-going"], 1)
    assert Path("numbers_demo.py").read_text() == BAD
    assert len(failed["semantic_checks"]) == 2
    assert {r["status"] for r in _properties(failed) if r["manifest"] == M} == {
        "inconclusive"
    }
