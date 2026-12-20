"""Real Git assessment, task selection, freshness and dependent verdicts."""

import json
from pathlib import Path
import subprocess
import sys
import pytest
from maid_runner.cli.commands._main import main

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervised Python",
)
_VERIFY = [
    "verify",
    "--no-changed-scope",
    "--keep-going",
    "--since",
    "HEAD",
    "--test-scope",
    "task",
]
_ASSESS = ["assess", "--since", "HEAD"]


def _m(n):
    return f"manifests/{n}.manifest.yaml"


def _git(*args):
    return subprocess.check_output(
        ["git", "-c", "user.name=fixture", "-c", "user.email=dev@example.com", *args],
        text=True,
    ).strip()


def _change():
    p = Path(_m("p"))
    p.write_text(p.read_text().replace("x >= 0", "x > 0"))


def _project(root, mp, *, small=False, policy=False, fault="", edit=True):
    mp.chdir(root)
    _git("init", "-q")
    Path("manifests").mkdir()
    marker = root.parent / (root.name + ".calls")
    deps = (
        dict(p="", a="p")
        if small
        else dict(p="", a="p", b="", c="abe", d="c", e="d", u="")
    )
    for n, edges in deps.items():
        art = dict(
            kind="function", name=n, returns="int", args=[dict(name="x", type="int")]
        )
        if n == "p":
            art["contract"] = dict(
                domains={"x": dict(min=0, max=2)},
                requires=["x >= 0"],
                ensures=[dict(id="equal", expression="result == x")],
            )
        test = f"test_{n}.py"
        doc = dict(
            schema="2",
            goal="check " + n,
            type="feature",
            created="2026-10-01T01:00:00Z",
            files=dict(create=[dict(path=n + ".py", artifacts=[art])], read=[test]),
            validate=[f"python -m pytest -q {test}"],
        )
        if n == "b":
            doc["files"]["read"].append("p.py")
        if policy and n == "a":
            doc["verification"] = dict(require=["behavioral"])
            doc["assumptions"] = [
                dict(
                    id="remote",
                    dependency="Example",
                    guarantee="Stable",
                    evidence="external",
                )
            ]
        Path(_m(n)).write_text(json.dumps(doc))
        Path(n + ".py").write_text(
            "".join(f"import {e}\n" for e in edges)
            + f"def {n}(x:int)->int:\n    return x + 0\n"
        )
        Path(test).write_text(
            f"from {n} import {n}\n\ndef test_{n}():\n    with open({str(marker)!r},'a') as stream:stream.write('{n}')\n    assert {n}(1)=={9 if fault==n else 1}\n"
        )
    _git("add", ".")
    _git("commit", "-qm", "fixture")
    if edit:
        _change()
    return marker


def _json(cap, args, expected=0):
    cap.readouterr()
    rc = main([*args, "--json"])
    out = cap.readouterr().out
    assert rc == expected, out[:2200]
    return json.loads(out)


def _owners(result):
    return result["contract_impact"]["owners"]


def _stage(result, name):
    return next(s for s in result["stages"] if s["name"] == name)


def test_assess_text_and_json_show_stable_candidate_reasons_without_running_targets(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch)
    data = _json(capsys, _ASSESS)
    assert _owners(data) == sorted(map(_m, "pabcde"))
    assert not data["contract_impact"]["observed_calls"]
    assert data["contract_impact"]["reasons"] and "x > 0" not in json.dumps(
        data["contract_impact"]
    )
    assert main(_ASSESS) == 0
    text = capsys.readouterr().out
    assert "modified" in text and "p.py" in text and "x > 0" not in text
    assert _m("e") in text and "candidate" in text.lower() and not marker.exists()


def test_printed_verify_command_retains_baseline_directory_and_locked_profile_gates(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    args = ["assess", "--base-ref", "HEAD", "--manifest-dir", "manifests"]
    data = _json(capsys, args)
    cmd = data["verify_argv"]
    assert (
        cmd[-2:] == ["--base-ref", "HEAD"]
        and cmd[cmd.index("--manifest-dir") + 1] == "manifests"
    )
    assert data["contract_impact"]["comparison"]["baseline_commit"] == _git(
        "rev-parse", "HEAD"
    )
    if data["profile"] == "deep":
        assert {"--require-plan-lock", "--require-red-evidence", "--test-scope"} <= set(
            cmd
        )


def test_verify_recomputes_impact_after_assessment_or_source_drift(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch)
    assert _m("u") not in _owners(_json(capsys, _ASSESS))
    Path("u.py").write_text("import p\n" + Path("u.py").read_text())
    assert _m("u") in _owners(_json(capsys, _VERIFY))
    assert "u" in marker.read_text()


def test_provider_only_change_rechecks_reachable_owners_once_and_excludes_control(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.result import VerificationResult
    from maid_runner.core.verify_summary import VerifySummary, build_verify_summary
    from maid_runner.core.contract_changes import compare_semantic_contracts
    from maid_runner.core.contract_impact import trace_contract_dependents
    from maid_runner.core.diff_scope import DiffScopeBaseline

    marker = _project(tmp_path, monkeypatch)
    impact = trace_contract_dependents(
        tmp_path,
        "manifests",
        compare_semantic_contracts(
            tmp_path, "manifests", DiffScopeBaseline("since", "HEAD")
        ),
    )
    result = VerificationResult((), contract_impact=impact)
    summary = build_verify_summary(result)
    assert (
        isinstance(summary, VerifySummary)
        and summary.contract_impact == result.contract_impact == impact
    )
    assert _owners(_json(capsys, _VERIFY + ["--summary"])) == sorted(map(_m, "pabcde"))
    assert sorted(marker.read_text()) == sorted("pabcde")


def test_failed_transitive_consumer_blocks_handoff_until_repaired(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, fault="e")
    failed = _json(capsys, _VERIFY, 1)
    assert not failed["success"] and not _stage(failed, "tests")["success"]
    assert "e" in marker.read_text()
    p = Path("test_e.py")
    p.write_text(p.read_text().replace("==9", "== 1"))
    assert _json(capsys, _VERIFY)["success"]


def test_deleted_edge_preserves_historical_consumer_selection(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch)
    Path("a.py").write_text(Path("a.py").read_text().replace("import p", ""))
    impact = _json(capsys, _VERIFY)["contract_impact"]
    assert any(
        r["owner"] == _m("a") and "baseline" in r["snapshots"]
        for r in impact["reasons"]
    )
    assert sorted(marker.read_text()) == sorted("pabcde")


def test_stale_index_or_incomplete_resolution_rebuilds_or_runs_full_scope(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch)
    Path("u.py").write_text(Path("u.py").read_text() + "\nif False: __import__(name)\n")
    impact = _json(capsys, _VERIFY)["contract_impact"]
    assert (
        impact["full_scope"]
        and impact["widening_reasons"]
        and "u" in marker.read_text()
    )


def test_missing_baseline_widens_or_blocks_and_invalid_assess_flags_stay_errors(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, small=True)
    for args in (["assess"], _ASSESS + ["--base-ref", "HEAD"]):
        assert "error" in _json(capsys, args, 2)
    args = [v for v in _VERIFY if v not in ("--since", "HEAD")]
    assert _json(capsys, args)["contract_impact"]["full_scope"]
    assert sorted(marker.read_text()) == ["a", "p"]


def test_formatting_only_change_preserves_normal_selection_without_semantic_expansion(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, edit=False)
    path = Path(_m("p"))
    path.write_text("# comment\n" + path.read_text())
    assert _owners(_json(capsys, _VERIFY)) == []
    assert marker.read_text() == "p"


def test_warm_coverage_knockout_and_test_caches_cannot_hide_changed_provider(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, small=True, edit=False)
    skip = marker.with_suffix(".skip")
    test = Path("test_a.py")
    test.write_text(
        "from pathlib import Path\n"
        + test.read_text().replace(
            "    assert a",
            f"    if not Path({str(skip)!r}).exists():\n        assert a",
        )
    )
    _git("add", ".")
    _git("commit", "-qm", "warm")
    gates = ["--artifact-coverage", "--knockout", "--knockout-allow-dirty"]
    warm = _json(capsys, ["verify", "--no-changed-scope", "--keep-going", *gates])
    assert warm["success"] and "a" in marker.read_text()
    marker.unlink()
    skip.touch()
    _change()
    data = _json(capsys, _VERIFY + gates, 1)
    assert not _stage(data, "artifact_coverage")["success"]
    assert not _stage(data, "knockout")["success"]
    assert "a" in marker.read_text() and _stage(data, "tests")["success"]


def test_empty_impact_never_overrides_changed_project_or_environment_identity(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, small=True, edit=False)
    p = Path(_m("a"))
    p.write_text(p.read_text() + "\n")
    test = Path("test_a.py")
    test.write_text(
        "import os\n" + test.read_text() + "    assert not os.getenv('IMPACT_FAIL')\n"
    )
    assert not _owners(_json(capsys, _VERIFY))
    marker.unlink()
    Path("unrelated.txt").write_text("different")
    monkeypatch.setenv("IMPACT_FAIL", "1")
    assert not _json(capsys, _VERIFY, 1)["success"] and marker.read_text() == "a"


def test_grouped_commands_remain_attributed_to_each_selected_owner(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, edit=False)
    for name in "ab":
        p = Path(_m(name))
        d = json.loads(p.read_text())
        d.update(
            validate=["python -m pytest -q test_a.py test_b.py"],
            verification=dict(require=["behavioral"]),
        )
        p.write_text(json.dumps(d))
    _git("add", ".")
    _git("commit", "-qm", "group")
    _change()
    data = _json(capsys, _VERIFY + ["--test-jobs", "2"])
    assert sorted(marker.read_text()) == sorted("pabcde")
    assert {
        r["manifest"]
        for r in data["requirements"]
        if r["rule"] == "tests" and r["required"] and r["status"] == "satisfied"
    } == {_m("p"), _m("a"), _m("b")}


def test_dependent_policy_and_trust_links_match_live_and_passive_reports(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch, small=True, policy=True)
    saved = _json(capsys, _VERIFY + ["--summary", "--obligations", _m("a")])
    r = saved["obligations"]
    assert r["plan"]["in_test_scope"] and _m("a") in r["policy"]["selected"]
    assert _m("a") in r["trust_boundaries"]["selected"]
    report = marker.with_suffix(".json")
    report.write_text(json.dumps(saved))
    args = ["obligations", _m("a"), "--report", str(report)]
    assert _json(capsys, args) == saved
    import hashlib

    assert r["contract_impact"]["owners"] == [_m("a"), _m("p")]
    for strip in (False, True):
        forged = json.loads(json.dumps(saved))
        altered = forged["obligations"]
        altered["contract_impact"]["owners"].remove(_m("a"))
        if strip:
            del altered["contract_impact"]
        del altered["provenance"]
        altered["provenance"] = hashlib.sha256(
            json.dumps(
                [altered["context_digest"], saved["success"], altered],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        report.write_text(json.dumps(forged))
        assert "error" in _json(capsys, args, 2)
    report.write_text(json.dumps(saved))
    Path("a.py").write_text(Path("a.py").read_text() + "\n")
    assert "error" in _json(capsys, args, 2)


def test_missing_evidence_skipped_checks_and_midrun_drift_cannot_pass(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, small=True)
    p = Path("test_a.py")
    p.write_text(p.read_text() + "    open('a.py','a').write('\\n')\n")
    assert not _json(capsys, _VERIFY, 1)["success"]
    # Remove the only semantic policy. An unresolved import forces full scope
    # and no semantic backend remains to catch a stale source on our behalf.
    path = Path(_m("p"))
    data = json.loads(path.read_text())
    del data["files"]["create"][0]["artifacts"][0]["contract"]
    path.write_text(json.dumps(data))
    Path("a.py").write_text(Path("a.py").read_text() + "if False: import unresolved\n")
    drift = _json(capsys, _VERIFY, 1)
    assert (
        drift["contract_impact"]["full_scope"]
        and not _stage(drift, "contract_impact")["success"]
    )


def test_full_verification_and_unrelated_required_stages_are_never_narrowed(
    tmp_path, monkeypatch, capsys
):
    marker = _project(tmp_path, monkeypatch)
    assert _json(capsys, _VERIFY[:-1] + ["repository"])["success"]
    assert sorted(marker.read_text()) == sorted("pabcdeu")
    assert not _json(capsys, _VERIFY + ["--require-plan-lock"], 1)["success"]


def test_impact_never_expands_writable_scope_or_rewrites_consumer_locks(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, small=True, edit=False)
    bridge = Path("bridge.py")
    bridge.write_text("import p\n")
    a = Path(_m("a"))
    doc = json.loads(a.read_text())
    doc["files"]["read"].append("bridge.py")
    a.write_text(json.dumps(doc))
    _git("add", ".")
    _git("commit", "-qm", "read-only dependency")
    before = a.read_bytes()
    _change()
    bridge.write_text("import p\n# unauthorized edit\n")
    d = _json(
        capsys, ["verify", "--test-scope", "task", "--since", "HEAD", "--keep-going"], 1
    )
    assert (
        not _stage(d, "changed_scope")["success"]
        and _m("a") in _owners(d)
        and Path(_m("a")).read_bytes() == before
    )
