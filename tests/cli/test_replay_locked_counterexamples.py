import json
from pathlib import Path
import sys
import pytest
import yaml
from maid_runner.cli.commands._main import main

live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)
M = "manifests/math.manifest.yaml"
LOCK = ".maid/plan-locks/math.lock.json"
SRC = "calc.py"
TEST = "test_calc.py"
BAD = "def maximum(a: int,b: int)->int:\n    return 0 if a==42 else max(a,b)\n"
GOOD = "def maximum(a: int,b: int)->int:\n    return max(a,b)\n"
TEST_BODY = "from calc import maximum\n\ndef test_examples():\n    assert maximum(1,2)==2 and maximum(3,2)==3\n"
VERIFY = ["verify", "--no-changed-scope", "--json"]


def _project(
    root, monkeypatch, generated=False, approved=True, lock=True, full=False, count=1
):
    root.mkdir(exist_ok=True)
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    bounds = {"a": dict(min=42, max=42), "b": dict(min=10, max=10)}
    bounds["b"]["max"] = 11
    if full:
        bounds = {k: dict(min=0, max=255) for k in "ab"}
    rules = [
        dict(
            id="lower-a" if not i else f"also-{i:02}" + "x" * 52,
            expression="result >= a",
        )
        for i in range(count)
    ]
    c = dict(domains=bounds, ensures=rules)
    if not full and not generated:
        c["requires"] = ["b != 11"]
    if approved:
        c["counterexample_inputs"] = True
    if generated:
        bounds["b"] = dict(min=-100, max=-5)
        c.update(
            strategy="generated",
            generation=dict(seed=11, examples=3, max_attempts=10, shrink_steps=25),
        )
    a = dict(
        kind="function",
        name="maximum",
        args=[dict(name=n, type="int") for n in "ab"],
        returns="int",
        contract=c,
    )
    d = dict(
        schema="2",
        type="feature",
        goal="check maximum",
        files=dict(create=[dict(path=SRC, artifacts=[a])], read=[TEST]),
        validate=["python -m pytest test_calc.py -q"],
    )
    Path(M).write_text(yaml.safe_dump(d))
    Path(TEST).write_text(TEST_BODY)
    Path(SRC).write_text(BAD.replace("return 0 if a==42 else max(a,b)", "return -1"))
    if lock:
        assert main(["plan", "lock", M]) == 0
    Path(SRC).write_text(BAD)
    return root.parent / (root.name + ".json")


def _verify(packet):
    assert main(VERIFY + ["--packet", str(packet)]) == 1
    return json.loads(packet.read_text())


def _records(packet):
    return _verify(packet)["counterexamples"]["records"]


def _start(root, mp, cap, **kwargs):
    p = _project(root, mp, **kwargs)
    entry = _records(p)[0]
    cap.readouterr()
    return p, entry


def _play(cap, p, item, code):
    rc = main(["replay", item["counterexample_id"], "--packet", str(p), "--json"])
    out, err = cap.readouterr()
    assert rc == code and "CANARY" not in out + err, (rc, out, err)
    return json.loads(out)


@live
def test_replay_cli_resolves_real_first_failure_and_singleton_ids(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.cli.commands.replay import cmd_replay
    from maid_runner.cli.commands._main import build_parser

    for full, b in ((True, 0), (False, 10)):
        p, r = _start(tmp_path / str(full), monkeypatch, capsys, full=full)
        args = build_parser().parse_args(
            ["replay", r["counterexample_id"], "--packet", str(p), "--json"]
        )
        assert cmd_replay(args) == 1
        out = json.loads(capsys.readouterr().out)
        assert (
            r["witness"]["inputs"] == [42, b]
            and out["actual"] == 0
            and out["status"] == "reproduced"
        )


@live
def test_source_only_repair_returns_42_and_discloses_fresh_attempt(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexample_replay import (
        ReplayResult,
        replay_counterexample,
    )

    p, item = _start(tmp_path, monkeypatch, capsys)
    Path(SRC).write_text(GOOD)
    result = replay_counterexample(tmp_path, p, item["counterexample_id"], 5, 4096)
    assert isinstance(result, ReplayResult)
    assert (
        result.actual == 42
        and result.status == "satisfied"
        and result.diagnostic is None
    )
    assert (
        result.counterexample_id == item["counterexample_id"]
        and result.obligation_id == item["obligation_id"]
        and result.property_id == "lower-a"
    )
    assert (
        result.method == "exhaustive"
        and result.backend_version == item["backend_version"]
    )
    assert (
        result.source_changed
        and result.original_source_digest
        == item["source_digest"]
        != result.current_source_digest
    )
    assert _play(capsys, p, item, 0)["source_changed"]


@live
def test_wrong_owner_retirement_contract_and_pin_drift_block_before_import(
    tmp_path, monkeypatch, capsys
):
    p, item = _start(tmp_path, monkeypatch, capsys)
    Path(SRC).write_text("open('executed','w').close()\n" + BAD)
    for path in (Path(M), Path(TEST), Path(LOCK)):
        original = path.read_text()
        path.write_text(
            original.replace("result >= a", "result > a")
            if path.name.endswith("yaml")
            else original + ("\nassert False\n" if path.name.endswith(".py") else " ")
        )
        assert "error" in _play(capsys, p, item, 2) and not Path("executed").exists()
        path.write_text(original)
    peer = Path("manifests/peer.manifest.yaml")
    peer.write_text(
        yaml.safe_dump(dict(yaml.safe_load(Path(M).read_text()), supersedes=["math"]))
    )
    assert "error" in _play(capsys, p, item, 2) and not Path("executed").exists()
    peer.unlink()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    assert "error" in _play(capsys, p, item, 2)


@live
def test_unknown_duplicate_redacted_and_cleared_records_do_not_execute(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.failure_packet import clear_failure_packet

    p, item = _start(tmp_path, monkeypatch, capsys)
    Path(SRC).write_text("open('executed','w').close()\n" + BAD)
    assert "error" in _play(capsys, p, dict(item, counterexample_id="CANARY"), 2)
    before = p.read_text()
    packet = json.loads(before)
    packet["counterexamples"]["records"] *= 2
    p.write_text(json.dumps(packet))
    assert "error" in _play(capsys, p, item, 2)
    p.write_text(before)
    assert clear_failure_packet(p) and "error" in _play(capsys, p, item, 2)
    assert not Path("executed").exists()
    p, item = _start(tmp_path / "redacted", monkeypatch, capsys, approved=False)
    assert "error" in _play(capsys, p, item, 2)


@live
def test_unsafe_packet_and_target_paths_are_refused(tmp_path, monkeypatch, capsys):
    p, item = _start(tmp_path, monkeypatch, capsys)
    alias = tmp_path / "alias"
    alias.symlink_to(p)
    assert "error" in _play(capsys, alias, item, 2)
    outside = tmp_path.parent / (tmp_path.name + ".py")
    outside.write_text("open('executed','w').close()\n" + BAD)
    Path(SRC).unlink()
    Path(SRC).symlink_to(outside)
    assert "error" in _play(capsys, p, item, 2) and not Path("executed").exists()


@live
def test_malformed_types_out_of_domain_and_excluded_inputs_are_rejected(
    tmp_path, monkeypatch, capsys
):
    import hashlib

    p, item = _start(tmp_path, monkeypatch, capsys)
    Path(SRC).write_text("open('executed','w').close()\n" + BAD)
    packet = json.loads(p.read_text())
    for args in ([True, 10], [42], [41, 10], [42, 11], [42, 12]):
        bad = dict(item, witness=dict(item["witness"], inputs=args))
        del bad["counterexample_id"]
        bad["counterexample_id"] = (
            "ce1-"
            + hashlib.sha256(
                json.dumps(bad, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
        packet["counterexamples"]["records"] = [bad]
        p.write_text(json.dumps(packet))
        assert "error" in _play(capsys, p, bad, 2) and not Path("executed").exists()


@live
def test_embedded_commands_environment_and_output_never_control_dispatch(
    tmp_path, monkeypatch, capsys
):
    p, item = _start(tmp_path, monkeypatch, capsys)
    packet = json.loads(p.read_text())
    packet.update(
        command=["touch", "executed"],
        environment={"REPLAY_CANARY": "CANARY"},
        project_root="/other",
    )
    p.write_text(json.dumps(packet))
    Path(SRC).write_text(
        "import os\nassert not os.environ.get('REPLAY_CANARY')\nprint('CANARY')\n" + BAD
    )
    assert _play(capsys, p, item, 1)["actual"] == 0 and not Path("executed").exists()


@live
def test_generated_witness_replays_without_search_or_optional_backend(
    tmp_path, monkeypatch, capsys
):
    import importlib.metadata
    import hashlib

    p, item = _start(tmp_path, monkeypatch, capsys, generated=True)
    packet = json.loads(p.read_text())
    for row in packet["counterexamples"]["records"]:
        row["backend_version"] = "6.100.0"
        del row["counterexample_id"]
        row["counterexample_id"] = (
            "ce1-"
            + hashlib.sha256(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
    item = packet["counterexamples"]["records"][0]
    p.write_text(json.dumps(packet))
    version = importlib.metadata.version

    def absent(name):
        if name == "hypothesis":
            raise importlib.metadata.PackageNotFoundError(name)
        return version(name)

    monkeypatch.setattr(importlib.metadata, "version", absent)
    monkeypatch.setitem(sys.modules, "hypothesis", None)
    Path(SRC).write_text(
        "import sys\nassert 'hypothesis' not in sys.modules\n"
        + BAD.replace(
            "    return", "    with open('calls','a') as f: f.write('x')\n    return"
        )
    )
    result = _play(capsys, p, item, 1)
    assert (
        result["backend_version"] == item["backend_version"]
        and result["method"] == "generated"
    )
    assert Path("calls").read_text() == "x"
    assert main(["replay", item["counterexample_id"], "--packet", str(p)]) == 1
    assert item["backend_version"] in capsys.readouterr().out


@live
def test_timeout_crash_and_midrun_drift_cannot_report_success(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexample_replay import replay_counterexample

    p, item = _start(tmp_path, monkeypatch, capsys)
    Path(SRC).write_text("import time\ntime.sleep(10)\n" + GOOD)
    with pytest.raises(ValueError):
        replay_counterexample(tmp_path, p, item["counterexample_id"], 0.4, 4096)
    for code in (
        "import os\nos._exit(0)",
        "open('calc.py','w').close()",
        "open('test_calc.py','w').close()",
    ):
        Path(SRC).write_text(code + "\n" + GOOD)
        assert "error" in _play(capsys, p, item, 2)


@live
def test_changed_failure_reason_is_distinct_from_exact_reproduction(
    tmp_path, monkeypatch, capsys
):
    p, item = _start(tmp_path, monkeypatch, capsys)
    for code in ("raise ValueError('CANARY')", "return True", "return 1"):
        Path(SRC).write_text("def maximum(a,b): " + code)
        assert _play(capsys, p, item, 1)["status"] == "changed-failure"


@live
def test_text_and_json_match_without_mutating_gate_state(tmp_path, monkeypatch, capsys):
    p, item = _start(tmp_path, monkeypatch, capsys)
    default = Path(".maid/last-failure-packet.json")
    default.write_bytes(p.read_bytes())
    before = {f: f.read_bytes() for f in (p, default, Path(LOCK), Path(TEST), Path(M))}
    for code, body, value in ((1, BAD, 0), (0, GOOD, 42)):
        Path(SRC).write_text(body)
        data = _play(capsys, p, item, code)
        assert data["version"] == 1 and data["actual"] == value
        assert main(["replay", item["counterexample_id"]]) == code
        text = capsys.readouterr().out
        assert item["counterexample_id"] in text and data["status"] in text
        assert all(f.read_bytes() == v for f, v in before.items())


def test_chain_replay_and_obligation_inspection_remain_compatible(capsys):
    from maid_runner.cli.commands._main import build_parser

    parser = build_parser()
    assert parser.parse_args(["replay", "id"]).command == "replay"
    assert (
        parser.parse_args(["obligations", M, "--report", "data"]).command
        == "obligations"
    )
    with pytest.raises(SystemExit) as done:
        parser.parse_args(["chain", "replay", "--help"])
    assert done.value.code == 0 and "chain replay" in capsys.readouterr().out
