"""Exercise the published retry decisions against live CLI and import observations."""

import json
import subprocess
import sys
from pathlib import Path
from tests.cli.test_verify_typescript_impact_reuse import (
    locked as locked,
    isolate as isolate,
    _capture,
    _calls,
    _impact,
    _same_stat,
    _log,
    _src,
    _inspect,
    _ran,
    _expected,
    LIVE,
    _cli,
    HAND,
)

pytestmark = LIVE
ROOT = Path(__file__).resolve().parents[2]
M = "manifests/math.manifest.yaml"


def _code():
    text = (ROOT / "docs/agent-retry-protocol.md").read_text()
    assert "<!-- retry-freshness -->" in text
    return (
        text.split("<!-- retry-freshness -->")[1]
        .split("~~~python\n")[1]
        .split("\n~~~")[0]
    )


def _example(tmp_path):
    ns = {"__name__": "retry"}
    exec(compile(_code(), "retry", "exec"), ns)
    root = tmp_path.parent / (tmp_path.name + "-mixed")
    ns["prepare"](root)
    assert root.is_dir()
    return root, ns["verify"], ns["inspect"]


def _e(report):
    [check] = [
        c for c in report["obligations"]["semantic_checks"] if c["manifest_path"] == M
    ]
    return check["evidence"]


def test_published_retry_steps_warm_and_restore_a_known_good_project(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", _code()],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=130,
    )
    assert result.returncode == 0, result.stderr[-500:]
    assert result.stdout.split() == [
        "satisfied",
        "satisfied",
        "historical-unverified",
        "failed",
        "satisfied",
    ]
    guide = (
        (ROOT / "docs/agent-retry-protocol.md")
        .read_text()
        .split("## Retry a mixed verification")[1]
    )
    assert (
        "test_artifact_coverage_evidence_cache.py" in guide
        and "test_warm_coverage_knockout_and_test_caches_cannot_hide_changed_provider"
        in guide
    )


def test_same_size_source_change_invalidates_old_observations_with_preserved_mtime(
    tmp_path,
):
    root, verify, inspect = _example(tmp_path)

    def observed(project, code):
        _log(tmp_path).write_text("")
        report = verify(project, code)
        assert _ran(tmp_path) == ["tests/math.test.ts"]
        assert any(
            "ts_semantic_worker.cjs" in line
            for line in _log(tmp_path).read_text().splitlines()
        )
        return report

    first = observed(root, 0)
    view = root.parent / "view.json"
    view.write_text(json.dumps(first))
    assert _e(observed(root, 0)) == _e(first)
    path = root / "src/math.ts"
    stat = path.stat()
    _same_stat(path, b"!== 41", b"!== 42")
    assert stat.st_mtime_ns == path.stat().st_mtime_ns
    before = _log(tmp_path).read_bytes()
    assert "error" in inspect(root, view, 2)
    assert _log(tmp_path).read_bytes() == before
    bad = observed(root, 1)
    assert _e(bad)["violating"] == 3 and _e(bad)["status"] == "failed"
    assert {r["manifest"] for r in bad["requirements"] if r["status"] == "failed"} == {
        M
    }
    fresh, _, _ = _example(tmp_path.parent / (tmp_path.name + "-fresh"))
    _same_stat(fresh / "src/math.ts", b"!== 41", b"!== 42")
    independent = _e(observed(fresh, 1))
    for field in (
        "checked",
        "violating",
        "passed",
        "status",
        "source_digest",
        "properties",
    ):
        assert independent[field] == _e(bad)[field]
    _same_stat(path, b"!== 42", b"!== 41")
    assert _e(observed(root, 0)) == _e(first)


def test_pin_and_config_changes_have_distinct_blocking_evidence(tmp_path):
    root, verify, _ = _example(tmp_path)
    good = _e(verify(root, 0))
    pin = root / "tests/math.test.ts"
    saved = pin.read_bytes()
    pin.write_bytes(saved + b"\n")
    assert any(
        row["manifest"] == M
        and row["rule"] == "plan_lock"
        and row["required"]
        and row["status"] == "failed"
        for row in verify(root, 1)["requirements"]
    )
    pin.write_bytes(saved)
    assert _e(verify(root, 0)) == good
    config = root / "tsconfig.json"
    before = config.read_bytes()
    data = json.loads(before)
    data["compilerOptions"]["module"] = "CommonJS"
    config.write_text(json.dumps(data))
    unsupported = _e(verify(root, 1))
    assert unsupported["status"] == "unsupported" and not unsupported["checked"]
    config.write_bytes(before)
    assert _e(verify(root, 0)) == good


def test_compiler_byte_change_and_new_shadow_cannot_reuse_the_warm_verdict(tmp_path):
    assert _capture(tmp_path)["success"] and _calls(tmp_path) == 2
    compiler = tmp_path / "node_modules/typescript/lib/typescript.js"
    raw = compiler.read_bytes()
    _same_stat(compiler, b"5.9.3", b"5.9.4")
    assert _impact(tmp_path)["full_scope"]
    compiler.write_bytes(raw)
    assert not _impact(tmp_path)["full_scope"]
    shadow = tmp_path / "src/p.js"
    shadow.write_text("export function p(){return 2}")
    assert _impact(tmp_path)["full_scope"]
    shadow.unlink()
    assert not _impact(tmp_path)["full_scope"]


def test_consumer_checks_follow_historical_edges_across_invocations(tmp_path):
    first = _capture(tmp_path)
    assert first["obligations"]["version"] == 11 and _calls(tmp_path) == 2
    assert _inspect(tmp_path, first)["success"] and _calls(tmp_path) == 2
    assert _capture(tmp_path)["success"] and _calls(tmp_path) == 4
    a = tmp_path / "src/a.ts"
    original = a.read_bytes()
    _same_stat(a, b"p(x)", b"p(2)")
    report = _cli(tmp_path, HAND + ["--json"], 1)
    assert not report["success"] and "tests" in str(report["findings"])
    a.write_bytes(original)
    assert _capture(tmp_path)["success"]
    a.write_text(_src("a"))
    _log(tmp_path).write_text("")
    impact = _capture(tmp_path)["obligations"]["contract_impact"]
    assert _ran(tmp_path) == _expected()
    assert any(
        "baseline" in r["snapshots"] and "src/a.ts" in r["nodes"]
        for r in impact["reasons"]
    )


def test_passive_report_and_approved_replay_cannot_replace_live_validation(tmp_path):
    root, verify, inspect = _example(tmp_path)
    path = root / "src/math.ts"
    _same_stat(path, b"!== 41", b"!== 42")
    py = root / "calc.py"
    original = py.read_text()
    py.write_text(
        original.replace("return max(a, b)", "return 0 if a==42 else max(a,b)")
    )
    packet = root.parent / "local.packet"
    first = verify(root, 1, packet)
    view = root.parent / "private.json"
    view.write_text(json.dumps(first))
    before = _log(tmp_path).read_bytes()
    assert (
        inspect(root, view, 1)["obligations"]["inspection"] == "historical-unverified"
    )
    assert before == _log(tmp_path).read_bytes()
    saved = packet.read_bytes()
    records = json.loads(saved)["counterexamples"]["records"]
    private = [r for r in records if r["manifest_path"] == "manifests/z.manifest.yaml"]
    assert private and all(
        r["witness"] is None and r["redaction_reason"] == "not-approved"
        for r in private
    )
    records = [r for r in records if r["manifest_path"] == M]
    assert records and all(r["witness"]["actual"] == ["i", "0"] for r in records)
    case = next(
        r for r in records if r["property_id"] == "lower-a" and r["role"] == "original"
    )
    args = ["replay", case["counterexample_id"], "--packet", str(packet), "--json"]
    assert _cli(root, args, 1)["status"] == "reproduced"
    _same_stat(path, b": 0", b": 1")
    assert _cli(root, args, 1)["status"] == "changed-failure"
    assert packet.read_bytes() == saved
    assert (
        _e(verify(root, 1, packet))["status"] == "failed"
        and packet.read_bytes() != saved
    )
    current = json.loads(packet.read_bytes())["counterexamples"]["records"]
    fresh = [r for r in current if r["manifest_path"] == M]
    assert fresh and all(r["witness"]["actual"] == ["i", "1"] for r in fresh)
    assert {r["counterexample_id"] for r in fresh}.isdisjoint(
        r["counterexample_id"] for r in records
    )
    assert all(r["witness"] is None for r in current if r["manifest_path"] != M)
    py.write_text(original)
    _same_stat(path, b"!== 42", b"!== 41")
    assert _e(verify(root, 0, packet))["checked"] == 6
    assert not json.loads(packet.read_bytes()).get(
        "counterexamples"
    ) and "error" in _cli(root, args, 2)
