"""Approved, private, run-scoped TypeScript failures in real MAID packets."""

import json
import yaml
import importlib.util
import pytest

from tests.cli.test_enforce_typescript_verification import (
    LIVE,
    TS,
    GOOD,
    M,
    TEST,
    VERIFY,
    _cli,
    _lock,
    _project,
    _write,
)
from maid_runner.core.counterexamples import read_counterexamples
from maid_runner.core.typescript_worker import run_typescript_cases
from maid_runner.cli.commands.verify import run_verify

pytestmark = LIVE
LOCK = ".maid/plan-locks/math.lock.json"


def _setup(
    root,
    generated=False,
    steps=25,
    approve=True,
    full=False,
    lock=True,
    requires=(),
    many=False,
):
    d = _project(root, full)
    c = d["files"]["create"][0]["artifacts"][0]["contract"]
    if approve:
        c["counterexample_inputs"] = True
    if generated:
        if not importlib.util.find_spec("hypothesis"):
            pytest.skip("missing optional generator")
        c.update(
            strategy="generated",
            generation=dict(seed=11, examples=3, max_attempts=10, shrink_steps=steps),
            domains=dict(a=dict(min=42, max=42), b=dict(min=-100, max=-5)),
        )
    if requires:
        c["requires"] = list(requires)
    if many:
        c["ensures"] = [
            dict(id=f"rule-{i:02}", expression="result >= a") for i in range(32)
        ]
    _write(root, d)
    if lock:
        _lock(root)
    return root.parent / (root.name + ".packet.json")


def _verify(root, packet):
    result = _cli(root, VERIFY + ["--packet", str(packet), "--json", "--keep-going"], 1)
    assert result["semantic_checks"]
    return result


def _cases(root, packet):
    _verify(root, packet)
    return read_counterexamples(packet)


def _private(packet):
    data = json.loads(packet.read_text())
    return [
        x
        for x in data.get("counterexamples", {}).get("records", [])
        if x["witness"] is not None
    ]


def test_locked_exhaustive_packet_attributes_each_first_witness(tmp_path):
    from maid_runner.core.typescript_counterexamples import TypeScriptCounterexample

    packet = _setup(tmp_path, full=True)
    result = _verify(tmp_path, packet)
    e = result["semantic_checks"][0]["evidence"]
    assert e["violating"] == 256 and all(
        r["first_failure"] is None for r in e["properties"]
    )
    records = read_counterexamples(packet)
    assert len(records) == 3 and all(
        type(r) is TypeScriptCounterexample for r in records
    )
    assert {r.property_id: r.witness.inputs for r in records} == {
        "lower-a": (42, 0),
        "lower-b": (42, 1),
        "member": (42, 1),
    }
    assert len({r.counterexample_id for r in records}) == 3
    for r in records:
        assert (
            r.role == "original"
            and r.context_digest
            and r.lock_digest
            and r.manifest_path == M
        )
        assert (
            r.execution_digest == e["execution_digest"]
            and r.emit_digest == e["emit_digest"]
        )
        assert r.generator_version is None and r.witness.actual == 0

    saved = packet.read_text()
    for change in ("signature", "identity", "status", "duplicate", "path"):
        payload = json.loads(saved)
        row = next(
            r
            for r in payload["requirements"]
            if r["obligation_id"] == records[0].obligation_id
        )
        if change == "signature":
            row["signature"] = "other"
        elif change == "identity":
            from dataclasses import asdict
            import hashlib

            native = asdict(records[0])
            del native["counterexample_id"]
            record = payload["counterexamples"]["records"][0]
            row["obligation_id"] = record["obligation_id"] = native["obligation_id"] = (
                "v1:" + "0" * 64
            )
            record["counterexample_id"] = (
                "ce3-"
                + hashlib.sha256(
                    json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
            )
        elif change == "status":
            row["status"] = "satisfied"
        elif change == "duplicate":
            payload["requirements"].append(row)
        else:
            payload["counterexamples"]["records"][0]["file_path"] = None
        packet.write_text(json.dumps(payload))
        with pytest.raises(ValueError):
            read_counterexamples(packet)


def test_seeded_original_and_reduction_preserve_rule_and_reason(tmp_path):
    from maid_runner.core.typescript_counterexamples import TypeScriptCounterexample

    packet = _setup(tmp_path, generated=True)
    report = _verify(tmp_path, packet)
    e = report["semantic_checks"][0]["evidence"]
    assert all(
        row["original"] is None and row["minimized"] is None for row in e["properties"]
    )
    records = read_counterexamples(packet)
    assert all(
        isinstance(r, TypeScriptCounterexample)
        and r.generator_version == e["backend_version"]
        for r in records
    )
    for key in ("lower-a", "member"):
        pair = [r for r in records if r.property_id == key]
        assert [(r.role, r.witness.inputs) for r in pair] == [
            ("original", (42, -100)),
            ("minimized", (42, -5)),
        ]
        assert all(r.witness.reason == "violation" for r in pair)
    assert all(r.property_id != "lower-b" for r in records)
    import hashlib
    from dataclasses import asdict, replace

    saved = packet.read_text()
    minimized = next(r for r in records if r.role == "minimized")
    for values, actual in (((True,), True), ((42, False), 0), ((42, -5), False)):
        data = json.loads(saved)
        row = next(
            r
            for r in data["counterexamples"]["records"]
            if r["counterexample_id"] == minimized.counterexample_id
        )
        changed = replace(minimized.witness, inputs=values, actual=actual)
        native = asdict(replace(minimized, witness=changed))
        del native["counterexample_id"]
        row["counterexample_id"] = (
            "ce3-"
            + hashlib.sha256(
                json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )

        def tag(v):
            return ["b", v] if type(v) is bool else ["i", str(v)]

        row["witness"].update(inputs=list(map(tag, values)), actual=tag(actual))
        packet.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            read_counterexamples(packet)


def test_zero_and_shared_shrink_budgets_count_discarded_probes(tmp_path):
    for steps in (0, 1):
        root = tmp_path / str(steps)
        packet = _setup(root, generated=True, steps=steps, requires=("b < -5",))
        records = _cases(root, packet)
        assert len(records) == 2 and all(
            r.role == "original" and r.witness.inputs == (42, -100) for r in records
        )
    root = tmp_path / "single"
    packet = _setup(root, generated=True, steps=1)
    records = _cases(root, packet)
    assert sum(r.role == "minimized" for r in records) == 1

    root = tmp_path / "two"
    packet = _setup(root, generated=True, steps=2)
    evidence = _verify(root, packet)["semantic_checks"][0]["evidence"]
    assert {
        r.property_id: r.witness.inputs
        for r in read_counterexamples(packet)
        if r.role == "minimized"
    } == {"lower-a": (42, -5), "member": (42, -5)}
    assert evidence["shrink_attempts"] == 2 and evidence["attempts"] == 1

    # No simplification succeeds here. Seven distinct eligible probes must
    # use one supervised process, even as the next input depends on the last.
    import subprocess

    root = tmp_path / "adaptive"
    packet = _setup(root, generated=True)
    (root / TS).write_text(
        GOOD.replace("Math.max(a,b)", "b === -100 ? 0 : Math.max(a,b)")
    )
    starts = []
    launch = subprocess.Popen

    def counted(command, *args, **kwargs):
        if any(str(s).endswith("ts_semantic_worker.cjs") for s in command):
            starts.append(command)
        return launch(command, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "Popen", counted)
        e = _verify(root, packet)["semantic_checks"][0]["evidence"]
    assert e["shrink_attempts"] == 14
    assert len(read_counterexamples(packet)) == 2
    (root / TS).write_text(
        GOOD.replace(
            "Math.max(a,b)", "b === -100 ? 0 : b === -77 ? 0 / 0 : Math.max(a,b)"
        )
    )
    failed = _verify(root, packet)["semantic_checks"][0]["evidence"]
    assert failed["shrink_attempts"] == 3, len(starts)
    assert len(read_counterexamples(packet)) == 2
    assert 1 <= len(starts) <= 3


def test_ordinary_and_implicit_runs_keep_values_private_across_owners(tmp_path):
    from maid_runner.core.typescript_counterexamples import (
        collect_typescript_counterexamples,
    )

    packet = _setup(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("npm_config_offline", "true")
        live = run_verify("manifests", tmp_path)
        assert live.semantic_checks[0].evidence.violating == 2
        assert collect_typescript_counterexamples(tmp_path, live, 30, 65536) == ()
    report = _cli(tmp_path, VERIFY + ["--profile", "agent-retry", "--json"], 1)
    assert all(
        r["first_failure"] is None
        for r in report["semantic_checks"][0]["evidence"]["properties"]
    )
    assert not _private(tmp_path / ".maid/last-failure-packet.json")
    assert not packet.exists()
    peer = yaml.safe_load((tmp_path / M).read_text())
    peer["files"]["edit"] = peer["files"].pop("create")
    del peer["files"]["edit"][0]["artifacts"][0]["contract"]["counterexample_inputs"]
    (tmp_path / "manifests/peer.manifest.yaml").write_text(yaml.safe_dump(peer))
    both = _verify(tmp_path, packet)
    assert {c["manifest_path"] for c in both["semantic_checks"]} == {
        M,
        "manifests/peer.manifest.yaml",
    }
    selected = _private(packet)
    assert len(selected) == 3 and {r["manifest_path"] for r in selected} == {M}
    (tmp_path / LOCK).unlink()
    _verify(tmp_path, packet)
    assert not _private(packet)


def test_expired_red_changed_pins_and_unstable_results_prevent_disclosure(tmp_path):
    packet = _setup(tmp_path)
    lock = tmp_path / LOCK
    prev = lock.read_bytes()
    d = json.loads(prev)
    d["red_evidence"] = None
    lock.write_text(json.dumps(d))
    _verify(tmp_path, packet)
    assert not _private(packet)
    lock.write_bytes(prev)
    test = tmp_path / TEST
    test.write_text(test.read_text() + "\n// changed bytes\n")
    _verify(tmp_path, packet)
    assert not _private(packet)

    extra = tmp_path / "extra"
    packet = _setup(extra, lock=False)
    data = yaml.safe_load((extra / M).read_text())
    data["acceptance"] = {"tests": [f"npx vitest run {TEST} --reporter dot"]}
    _write(extra, data)
    _lock(extra)
    commands = json.loads((extra / LOCK).read_text())["red_evidence"]["commands"]
    assert len(commands) == 1 and "reporter" not in commands[0]["command"]
    _verify(extra, packet)
    assert not _private(packet)

    other = tmp_path / "groups"
    packet = _setup(other, lock=False)
    data = yaml.safe_load((other / M).read_text())
    test = other / TEST
    test.write_text(test.read_text() + '\ntest("ok",()=>expect(2+2).toBe(4))\n')
    data["acceptance"] = {"tests": data["validate"][:]}
    data["validate"][0] += " -t ok"
    _write(other, data)
    _lock(other)
    commands = json.loads((other / LOCK).read_text())["red_evidence"]["commands"]
    assert [c["classification"] for c in commands] == ["not_red", "red"]
    _verify(other, packet)
    counts = [len(_private(packet))]
    duplicate = tmp_path / "duplicate"
    packet = _setup(duplicate)
    lock = duplicate / LOCK
    raw = lock.read_text()
    d = json.loads(raw)
    d["test_hashes"] = [[TEST, "stale"], *d["test_hashes"].items()]
    for invalid in (raw.replace("{", '{"red_evidence":null,', 1), json.dumps(d)):
        lock.write_text(invalid)
        _verify(duplicate, packet)
        counts.append(len(_private(packet)))
    assert counts == [0, 0, 0]


def test_source_and_toolchain_drift_during_confirmation_drop_witnesses(tmp_path):
    packet = _setup(tmp_path)
    for name in (
        TS,
        "tsconfig.json",
        "node_modules/typescript/lib/lib.es5.d.ts",
        TEST,
        LOCK,
    ):
        p = tmp_path / name
        original = p.read_bytes()

        def change(*args, **kwargs):
            result = run_typescript_cases(*args, **kwargs)
            p.write_bytes(original + b" ")
            return result

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "maid_runner.core.typescript_counterexamples.run_typescript_cases",
                change,
            )
            _verify(tmp_path, packet)
        assert p.read_bytes() != original and not _private(packet)
        p.write_bytes(original)


def test_mixed_packet_ids_bounds_omission_and_success_clearing_are_stable(tmp_path):
    from tools.semantic_parity import python_parity_project

    packet = _setup(tmp_path, generated=True, many=True)
    for name, text in python_parity_project("maximum").items():
        p = tmp_path / name.replace("math.manifest", "a.manifest")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _verify(tmp_path, packet)
    data = json.loads(packet.read_text())
    section = data["counterexamples"]
    assert section["version"] == 3 and section["omitted"] > 0
    assert len(json.dumps(section, indent=2).encode()) <= 32768
    records = read_counterexamples(packet)
    assert {r.file_path for r in records} == {TS, "calc.py"}
    assert all(
        any(
            x.obligation_id == r.obligation_id and x.role == "original" for x in records
        )
        for r in records
    )
    (tmp_path / TS).write_text(GOOD)
    (tmp_path / "calc.py").write_text(
        "def maximum(a:int,b:int)->int: return max(a,b)\n"
    )
    _cli(tmp_path, VERIFY + ["--packet", str(packet), "--json"], 0)
    assert not json.loads(packet.read_text()).get("counterexamples")


def test_same_counts_different_results_and_cross_run_candidates_cannot_publish(
    tmp_path,
):
    from maid_runner.core.typescript_counterexamples import (
        collect_typescript_counterexamples,
    )

    packet = _setup(tmp_path, requires=("b == 1",))
    seen = []

    def different(root, program, cases, *args, **kwargs):
        seen.extend(cases)
        return tuple(-1 for _ in cases)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "maid_runner.core.typescript_counterexamples.run_typescript_cases",
            different,
        )
        _verify(tmp_path, packet)
    assert set(seen) == {(42, 1)} and not _private(packet)
    restored = _cases(tmp_path, packet)
    assert len(restored) == 3 and all(r.witness.actual == 0 for r in restored)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("npm_config_offline", "true")
        current = run_verify("manifests", tmp_path)
        assert collect_typescript_counterexamples(tmp_path, current, 30, 65536) == ()


def test_fixed_version_and_seed_repeat_original_and_minimized_cases(tmp_path):
    packet = _setup(tmp_path, generated=True)

    def run():
        probes = []

        def track(root, program, cases, *args, **kwargs):
            probes.append(cases)
            return run_typescript_cases(root, program, cases, *args, **kwargs)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "maid_runner.core.typescript_counterexamples.run_typescript_cases",
                track,
            )
            report = _verify(tmp_path, packet)
        e = report["semantic_checks"][0]["evidence"]
        assert probes and any(
            r.role == "minimized" for r in read_counterexamples(packet)
        )
        return (
            e["attempts"],
            e["distinct"],
            e["shrink_attempts"],
            probes,
            read_counterexamples(packet),
        )

    assert run() == run()
