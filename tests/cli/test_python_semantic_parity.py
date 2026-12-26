"""Stable observable Python results across semantic backend changes."""

import hashlib
import importlib.metadata
import io
import json
import importlib.util
from contextlib import redirect_stdout
from pathlib import Path
import sys

import pytest

from maid_runner.cli.commands._main import main
from maid_runner.core.plan_lock import manifest_hash_matches


M = "manifests/math.manifest.yaml"
VERIFY = ["verify", "--no-changed-scope"]
LIVE = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)


def _project(root, scenario):
    from tools.semantic_parity import python_parity_project

    root.mkdir(exist_ok=True)
    for name, contents in python_parity_project(scenario).items():
        path = root / name
        if (
            Path(name).is_absolute()
            or ".." in Path(name).parts
            or not path.resolve().is_relative_to(root.resolve())
        ):
            raise ValueError("Unsafe project path")
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(contents)


def _cli(root, args, code=0):
    out = io.StringIO()
    with pytest.MonkeyPatch.context() as mp, redirect_stdout(out):
        mp.chdir(root)
        rc = main(args)
    assert rc == code, out.getvalue()
    return json.loads(out.getvalue()) if "--json" in args else out.getvalue()


def _verify(root, code=1, *flags):
    return _cli(root, VERIFY + list(flags) + ["--json"], code)


def _lock(root):
    src = root / "calc.py"
    faulty = src.read_text()
    src.write_text("def maximum(a: int, b: int) -> int:\n    return -1\n")
    _cli(root, ["plan", "lock", M])
    src.write_text(faulty)
    lock = json.loads((root / ".maid/plan-locks/math.lock.json").read_text())
    assert lock["red_evidence"]["red"]
    return lock


def _digest(value):
    return (
        "v1:"
        + hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()
    )


def test_parity_projects_are_independent_and_reject_unknown_scenarios():
    from tools.semantic_parity import python_parity_project

    for name in ("maximum", "generated", "withdrawal", "empty", "imports", "trust"):
        project = python_parity_project(name)
        assert M in project and "test_calc.py" in project
        assert all(
            not Path(p).is_absolute()
            and ".." not in Path(p).parts
            and isinstance(v, str)
            for p, v in project.items()
        )
        project.clear()
        assert M in python_parity_project(name)
    with pytest.raises(ValueError):
        python_parity_project("unknown")


@LIVE
def test_maximum_replay_leaves_other_violations(tmp_path):
    _project(tmp_path, "maximum")
    _lock(tmp_path)
    flags = ["--require-plan-lock", "--require-red-evidence", "--packet"]
    check = _verify(tmp_path, 1, *flags)["semantic_checks"][0]
    evidence = check["evidence"]
    assert (evidence["checked"], evidence["violating"]) == (65536, 256)
    assert check["obligation_ids"] == [
        _digest(
            [M, "artifact", "property", "calc.py", "function", "maximum", None, None, k]
        )
        for k in ("lower-a", "lower-b", "member")
    ]
    assert evidence["contract_digest"] == _digest(
        [
            [["a", "int"], ["b", "int"]],
            "int",
            [["a", 0, 255], ["b", 0, 255]],
            [],
            [
                ["lower-a", "result >= a"],
                ["lower-b", "result >= b"],
                ["member", "result == a or result == b"],
            ],
            "counterexample-inputs-v1",
        ]
    )
    packet = json.loads((tmp_path / ".maid/last-failure-packet.json").read_text())
    record = next(
        r
        for r in packet["counterexamples"]["records"]
        if r["property_id"] == "lower-a" and r["role"] == "original"
    )
    assert record["witness"]["inputs"] == [42, 0]
    replay = ["replay", record["counterexample_id"], "--json"]
    assert _cli(tmp_path, replay, 1)["actual"] == 0
    src = tmp_path / "calc.py"
    header = "def maximum(a: int,b: int) -> int:\n    return "
    src.write_text(header + "0 if a == 42 and b != 0 else max(a,b)\n")
    assert _cli(tmp_path, replay)["actual"] == 42
    assert (
        _verify(tmp_path, 1, *flags)["semantic_checks"][0]["evidence"]["violating"]
        == 255
    )
    src.write_text(header + "max(a,b)\n")
    assert (
        _verify(tmp_path, 0, *flags)["semantic_checks"][0]["evidence"]["passed"]
        == 65536
    )


@LIVE
def test_seeded_and_transition_results_match_python_baseline(tmp_path):
    sample = tmp_path / "sample"
    _project(sample, "generated")
    _lock(sample)
    version = importlib.metadata.version
    if importlib.util.find_spec("hypothesis"):
        evidence = _verify(sample)["semantic_checks"][0]["evidence"]
        assert evidence["backend_version"] == version("hypothesis")
        assert evidence["distinct"] == evidence["attempts"] == 1
        row = next(p for p in evidence["properties"] if p["property_id"] == "lower-a")
        assert row["original"]["inputs"] == [42, -100]
        assert row["minimized"]["inputs"] == [42, -5]

    def missing(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return version(name)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(importlib.metadata, "version", missing)
        assert (
            _verify(sample)["semantic_checks"][0]["evidence"]["status"] == "unsupported"
        )
    bank = tmp_path / "bank"
    _project(bank, "withdrawal")
    e = _verify(bank, 0)["semantic_checks"][0]["evidence"]
    assert (e["candidates"], e["eligible"], e["checked"], e["violating"]) == (
        40,
        12,
        12,
        0,
    )


@LIVE
def test_empty_and_missing_evidence_block_with_scoped_trust(tmp_path):
    _project(tmp_path / "empty", "empty")
    e = _verify(tmp_path / "empty")["semantic_checks"][0]["evidence"]
    assert (e["status"], e["eligible"]) == ("inconclusive", 0)
    _project(tmp_path / "trust", "trust")
    view = _verify(tmp_path / "trust", 1, "--summary", "--obligations", M)[
        "obligations"
    ]
    rows = view["records"]
    assert any(r.get("qualified_name") == "other" for r in rows)
    selected = [
        r
        for r in rows
        if r.get("qualified_name") == "maximum" and r["scope"] == "artifact"
    ]
    assert any(
        r["rule"] == "property" and r["required"] and r["status"] == "unsupported"
        for r in selected
    )
    boundary = view["trust_boundaries"]["declarations"][0]
    assert not boundary["manifest_wide"]
    assert sorted(r["obligation_id"] for r in selected) == boundary["obligation_ids"]


@LIVE
def test_package_identity_and_cli_evidence_survive_relocation_without_node(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    marker = tmp_path / "node-started"
    sentinel = bin_dir / "sentinel"
    node = sentinel
    node.write_text(f'#!/bin/sh\n: > "{marker}"\nexit 1\n')
    node.chmod(0o644)
    observed = []
    for name in ("first", "second"):
        root = tmp_path / name
        if name == "second":
            sentinel.rename(bin_dir / "node")
            (bin_dir / "node").chmod(0o755)
        _project(root, "imports")
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("PATH", str(bin_dir))
            saved = _verify(root, 0, "--summary", "--obligations", M)
            path = tmp_path / "report.json"
            path.write_text(json.dumps(saved))
            assert (
                _cli(root, ["obligations", M, "--report", str(path), "--json"]) == saved
            )
            text = _cli(root, VERIFY + ["--summary"])
            assert "exhaustive" in text
            check = saved["obligations"]["semantic_checks"][0]
            assert (
                "complete candidates=1 eligible=1 excluded=0 checked=1 passed=1 violating=0"
                in text
            )
            assert (
                check["evidence"]["checked"] == 1
                and check["evidence"]["violating"] == 0
            )
            assert check["evidence"]["file_path"] == "demo/math.py"
            for dep in ("demo/constants.py", "constants.py"):
                path = root / dep
                original = path.read_text()
                path.write_text("OFFSET = 9\n")
                assert _verify(root)["semantic_checks"][0]["evidence"]["violating"] == 1
                path.write_text(original)
            observed.append(
                (check, [line for line in text.splitlines() if "exhaustive" in line])
            )
    assert observed[0] == observed[1] and not marker.exists()


def test_legacy_and_current_locks_preserve_approved_identity(tmp_path):
    _project(tmp_path, "maximum")
    current = _lock(tmp_path)["manifest_hash"]
    manifest = tmp_path / M
    legacy = "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert manifest_hash_matches(legacy, manifest) and manifest_hash_matches(
        current, manifest
    )
    manifest.write_text(manifest.read_text() + "\n# formatting only\n")
    assert not manifest_hash_matches(legacy, manifest) and manifest_hash_matches(
        current, manifest
    )
    manifest.write_text(manifest.read_text().replace("result >= a", "result > a"))
    assert not manifest_hash_matches(current, manifest)
