"""Run the published repair example through the real CLI and locked tests."""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import textwrap
import pytest
import yaml
from maid_runner.cli.commands._main import main

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)
ROOT = Path(__file__).resolve().parents[2]
M = Path("manifests/math.manifest.yaml")
LOCK = Path(".maid/plan-locks/math.lock.json")
TEST = Path("test_calc.py")
SRC = Path("calc.py")
PACKET = Path(".maid/last-failure-packet.json")


def _block(key):
    doc = (ROOT / "docs/reference/examples.rst").read_text()
    block = (
        doc.split(".. repair-example " + key + "\n")[1]
        .split("\n\n", 1)[1]
        .split("\n\n.. end-repair-example")[0]
    )
    return textwrap.dedent(block).strip() + "\n"


def _setup(root, mp, cap, mode=None):
    root.mkdir(exist_ok=True)
    mp.chdir(root)
    M.parent.mkdir()
    data = yaml.safe_load(_block("manifest"))
    if mode:
        data["files"]["create"][0]["artifacts"][0]["contract"].update(
            yaml.safe_load(_block(mode))
        )
    M.write_text(yaml.safe_dump(data))
    TEST.write_text(_block("test"))
    SRC.write_text(_block("red"))
    assert main(shlex.split(_block("lock"))[1:]) == 0
    assert json.loads(LOCK.read_text())["red_evidence"]["red"]
    cap.readouterr()
    SRC.write_text(_block("faulty"))


def _run(cap, args, code):
    rc = main(args)
    text = cap.readouterr().out
    assert rc == code, text
    return json.loads(text)


def _verify(cap, code=1):
    return _run(cap, shlex.split(_block("verify"))[1:], code)


def _record():
    packet = json.loads(PACKET.read_text())
    selected = subprocess.run(
        [sys.executable, "-c", _block("selector")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    item = next(
        r
        for r in packet["counterexamples"]["records"]
        if r["counterexample_id"] == selected
    )
    assert (item["manifest_path"], item["property_id"], item["role"]) == (
        str(M),
        "lower-a",
        "original",
    )
    return item


def _play(cap, record, code):
    args = shlex.split(
        _block("replay").replace("$CASE_ID", record["counterexample_id"])
    )
    assert args[:2] == ["maid", "replay"]
    return _run(cap, args[1:], code)


def test_published_maximum_fixture_emits_real_scoped_counterexamples(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys)
    assert _verify(capsys)["semantic_checks"][0]["evidence"]["violating"] == 256
    r = _record()
    assert r["witness"]["inputs"] == [42, 0] and _play(capsys, r, 1)["actual"] == 0


def test_single_case_repair_leaves_255_violations_for_full_gate(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys)
    _verify(capsys)
    r = _record()
    pins = {p: p.read_bytes() for p in (LOCK, M, TEST)}
    before = PACKET.read_bytes()
    SRC.write_text(_block("partial"))
    assert _play(capsys, r, 0)["actual"] == 42 and PACKET.read_bytes() == before
    assert _verify(capsys)["semantic_checks"][0]["evidence"]["violating"] == 255
    new = _record()
    assert (
        new["witness"]["inputs"] == [42, 1]
        and new["counterexample_id"] != r["counterexample_id"]
    )
    assert _play(capsys, new, 1)["actual"] == 0
    SRC.write_text(_block("fixed"))
    assert _play(capsys, new, 0)["actual"] == 42
    assert _verify(capsys, 0)["semantic_checks"][0]["evidence"]["passed"] == 65536
    assert all(p.read_bytes() == v for p, v in pins.items())


def test_general_repair_passes_all_pairs_and_clears_stale_packet(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys)
    _verify(capsys)
    r = _record()
    SRC.write_text(_block("fixed"))
    assert _verify(capsys, 0)["semantic_checks"][0]["evidence"]["passed"] == 65536
    assert json.loads(PACKET.read_text())["exit_code"] == 0
    assert "error" in _play(capsys, r, 2)


def test_separately_locked_singleton_replays_before_and_after_repair(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys, "singleton")
    _verify(capsys)
    r = _record()
    assert r["witness"]["inputs"] == [42, 10] and _play(capsys, r, 1)["actual"] == 0
    SRC.write_text(_block("fixed"))
    assert _play(capsys, r, 0)["actual"] == 42 and _verify(capsys, 0)["success"]


def test_generated_example_demonstrates_sampled_results_and_missing_extra(
    tmp_path, monkeypatch, capsys
):
    import importlib.metadata

    _setup(tmp_path, monkeypatch, capsys, "generated")
    report = _verify(capsys)
    assert report["semantic_checks"][0]["method"] == "generated"
    assert {
        r["role"] for r in json.loads(PACKET.read_text())["counterexamples"]["records"]
    } == {"original", "minimized"}
    orig = importlib.metadata.version

    def absent(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return orig(name)

    monkeypatch.setattr(importlib.metadata, "version", absent)
    assert _verify(capsys)["semantic_checks"][0]["evidence"]["status"] == "unsupported"


def test_implementation_repairs_preserve_pins_and_retry_limits(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys, "singleton")
    pins = {p: p.read_bytes() for p in (M, TEST, LOCK)}
    for body in ("faulty", "fixed"):
        SRC.write_text(_block(body))
        _verify(capsys, int(body == "faulty"))
        assert all(p.read_bytes() == b for p, b in pins.items())
    protocol = (ROOT / "docs/agent-retry-protocol.md").read_text()
    assert "reference/examples.rst" in protocol and "maid replay" in protocol
    for attempt, expected in (
        (4, "retry"),
        (5, "escalate-human"),
        (6, "escalate-human"),
    ):
        decision = subprocess.run(
            [sys.executable, "-c", _block("stop"), str(attempt)],
            check=True,
            capture_output=True,
            text=True,
        )
        assert decision.stdout.strip() == expected
    SRC.write_text(_block("faulty"))
    _verify(capsys)
    r = _record()
    M.write_text(M.read_text().replace("result >= a", "result > a"))
    assert "error" in _play(capsys, r, 2)
    result = _run(capsys, ["verify", "--no-changed-scope", "--packet", "--json"], 1)
    assert not result["success"] and _record()["witness"] is None


def test_permanent_regression_requires_separate_revision_and_fresh_red(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, capsys, "singleton")
    before = json.loads(LOCK.read_text())
    TEST.write_text(TEST.read_text() + "\n" + _block("regression"))
    red = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(TEST)],
        capture_output=True,
        text=True,
    )
    from maid_runner.core.plan_lock import compute_behavioral_test_hash

    assert (
        red.returncode == 1
        and "test_regression" in red.stdout
        and "maximum(42, 10)" in red.stdout
        and "0 == 42" in red.stdout
    )
    assert main(shlex.split(_block("revise"))[1:]) == 0
    after = json.loads(LOCK.read_text())
    assert (
        after["revision"] > before["revision"]
        and after["red_evidence"]["red"]
        and after["test_hashes"] != before["test_hashes"]
        and after["test_hashes"][str(TEST)] == compute_behavioral_test_hash(TEST)
        and "test_regression" in after["red_evidence"]["commands"][0]["output_tail"]
        and after["red_evidence"] != before["red_evidence"]
    )
    SRC.write_text(_block("fixed"))
    capsys.readouterr()
    assert _verify(capsys, 0)["success"]
