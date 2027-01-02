"""Replay exactly one authorized TypeScript observation in a fresh process."""

import json
import hashlib
from dataclasses import asdict, replace
from pathlib import Path
import pytest
import yaml
from tests.core.test_capture_typescript_counterexamples import (
    _setup,
    _cases,
    _verify,
    LOCK,
)
from tests.cli.test_enforce_typescript_verification import (
    LIVE,
    M,
    TS,
    TEST,
    BAD,
    GOOD,
    _cli,
    VERIFY,
)
from maid_runner.core.counterexamples import read_counterexamples
from maid_runner.core.counterexample_replay import replay_counterexample
from maid_runner.core.typescript_worker import run_typescript_cases

pytestmark = LIVE


def _play(root, packet, case, code):
    return _cli(
        root,
        ["replay", case.counterexample_id, "--packet", str(packet), "--json"],
        code,
    )


def _start(root, **opts):
    packet = _setup(root, **opts)
    case = next(
        x
        for x in _cases(root, packet)
        if x.property_id == "lower-a" and x.role == "original"
    )
    return packet, case


def test_approved_original_and_minimized_ids_replay_without_search(tmp_path):
    from maid_runner.core.typescript_replay import replay_typescript_case

    packet, original = _start(tmp_path, generated=True)
    reduced = next(
        r
        for r in read_counterexamples(packet)
        if r.property_id == "lower-a" and r.role == "minimized"
    )
    observed = []

    def capture(root, program, cases, *args, **kwargs):
        observed.append(cases)
        return run_typescript_cases(root, program, cases, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("maid_runner.core.typescript_replay.run_typescript_cases", capture)
        for case in (original, reduced):
            r = replay_typescript_case(
                tmp_path, packet, case.counterexample_id, 30, 65536
            )
            assert (
                r.status == "reproduced"
                and r.method == "generated"
                and r.actual == 0
                and r.obligation_id == case.obligation_id
            )
    assert observed == [((42, -100),), ((42, -5),)]


def test_single_repair_passes_one_rule_but_leaves_255_pairs(tmp_path):
    packet, case = _start(tmp_path, full=True)
    assert _play(tmp_path, packet, case, 1)["status"] == "reproduced"
    (tmp_path / TS).write_text(BAD.replace("a !== 42", "a !== 42 || b === 0"))
    before = packet.read_bytes()
    replay = _play(tmp_path, packet, case, 0)
    assert (
        replay["source_changed"]
        and replay["status"] == "satisfied"
        and replay["actual"] == 42
    )
    assert packet.read_bytes() == before
    assert (
        _verify(tmp_path, packet)["semantic_checks"][0]["evidence"]["violating"] == 255
    )
    assert "error" in _play(tmp_path, packet, case, 2)
    next_case = next(
        r for r in read_counterexamples(packet) if r.property_id == "lower-a"
    )
    assert next_case.witness.inputs == (42, 1)
    (tmp_path / TS).write_text(GOOD)
    _cli(tmp_path, VERIFY + ["--packet", str(packet), "--json"], 0)
    assert "error" in _play(tmp_path, packet, next_case, 2)


def test_changed_failure_is_distinct_from_exact_reproduction(tmp_path):
    packet, case = _start(tmp_path)
    (tmp_path / TS).write_text(BAD.replace(": 0;", ": -1;"))
    result = _play(tmp_path, packet, case, 1)
    assert result["status"] == "changed-failure" and result["actual"] == -1
    assert (
        result["original_source_digest"]
        == case.source_digest
        != result["current_source_digest"]
    )
    # A different property can still fail on this same tuple.
    (tmp_path / TS).write_text(
        "export function maximum(a:number,b:number):number{return Math.max(a,b)+1}"
    )
    assert _play(tmp_path, packet, case, 0)["status"] == "satisfied"

    from tests.cli.test_enforce_typescript_verification import _lock, _write

    root = tmp_path / "sibling"
    packet = _setup(root, lock=False)
    data = yaml.safe_load((root / M).read_text())
    data["files"]["create"][0]["artifacts"][0]["contract"]["ensures"].append(
        {"id": "extra", "expression": "result + 9007199254740991 >= 0"}
    )
    _write(root, data)
    _lock(root)
    case = next(r for r in _cases(root, packet) if r.property_id == "lower-a")
    assert _play(root, packet, case, 1)["status"] == "reproduced"
    (root / TS).write_text(GOOD)
    assert _play(root, packet, case, 0)["status"] == "satisfied"
    assert (
        _verify(root, packet)["semantic_checks"][0]["evidence"]["status"]
        == "inconclusive"
    )


def test_invalid_foreign_ambiguous_and_redacted_cases_never_execute(tmp_path):
    from maid_runner.core.typescript_replay import replay_typescript_case

    packet, case = _start(tmp_path)
    config = tmp_path / ".maidrc.yaml"
    config.write_text("private: !!Unknown SECRET_VALUE")
    with pytest.raises(ValueError) as error:
        replay_typescript_case(tmp_path, packet, case.counterexample_id, 30, 65536)
    assert "SECRET_VALUE" not in str(error.value)
    config.unlink()
    saved = json.loads(packet.read_text())
    alias = packet.with_suffix(".link")
    alias.symlink_to(packet)
    with pytest.raises(ValueError):
        replay_typescript_case(tmp_path, alias, case.counterexample_id, 30, 65536)
    other = tmp_path.parent / (tmp_path.name + "-other")
    _setup(other)
    assert "error" in _play(other, packet, case, 2)
    for changes in (
        dict(property_id="unapproved"),
        dict(method="generated"),
        dict(context_digest="wrong"),
        dict(witness=None, redaction_reason="not-approved"),
        dict(file_path="../other.ts"),
    ):
        data = json.loads(json.dumps(saved))
        record = next(
            r
            for r in data["counterexamples"]["records"]
            if r["counterexample_id"] == case.counterexample_id
        )
        record.update(changes)
        packet.write_text(json.dumps(data))
        assert "error" in _play(tmp_path, packet, case, 2)

    # A matching case ID alone cannot authorize a changed binding.
    def identity(record):
        row = asdict(record)
        del row["counterexample_id"]
        return (
            "ce3-"
            + hashlib.sha256(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )

    assert identity(case) == case.counterexample_id
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "maid_runner.core.typescript_replay.run_typescript_cases",
            lambda *a, **kw: pytest.fail("unapproved execution"),
        )
        for key in (
            "context_digest",
            "emit_digest",
            "execution_digest",
            "source_digest",
        ):
            data = json.loads(json.dumps(saved))
            record = next(
                r
                for r in data["counterexamples"]["records"]
                if r["counterexample_id"] == case.counterexample_id
            )
            record[key] = "sha256:" + "0" * 64
            invalid = replace(case, **{key: record[key]})
            record["counterexample_id"] = identity(invalid)
            packet.write_text(json.dumps(data))
            assert invalid.counterexample_id != record["counterexample_id"]
            assert (
                invalid.context_digest
                == next(
                    x
                    for x in read_counterexamples(packet)
                    if x.counterexample_id == record["counterexample_id"]
                ).context_digest
            )
            assert "error" in _play(
                tmp_path,
                packet,
                replace(invalid, counterexample_id=record["counterexample_id"]),
                2,
            )
        for inputs, actual in (
            ((41, 0), 0),
            ((42,), 0),
            ((42, False), 0),
            ((42, 0), 42),
            ((42, 0), False),
        ):
            data = json.loads(json.dumps(saved))
            record = next(
                r
                for r in data["counterexamples"]["records"]
                if r["counterexample_id"] == case.counterexample_id
            )
            invalid = replace(
                case, witness=replace(case.witness, inputs=inputs, actual=actual)
            )

            def tagged(x):
                return ["b", x] if type(x) is bool else ["i", str(x)]

            record["witness"].update(
                inputs=[tagged(x) for x in inputs], actual=tagged(actual)
            )
            record["counterexample_id"] = identity(invalid)
            packet.write_text(json.dumps(data))
            assert any(
                x.counterexample_id == record["counterexample_id"]
                for x in read_counterexamples(packet)
            )
            assert "error" in _play(
                tmp_path,
                packet,
                replace(invalid, counterexample_id=record["counterexample_id"]),
                2,
            )
    section = saved["counterexamples"]
    section["records"].append(section["records"][0])
    section["total"] += 1
    packet.write_text(json.dumps(saved))
    assert "error" in _play(tmp_path, packet, case, 2)


def test_stale_pins_missing_red_supersession_and_context_drift_block_replay(tmp_path):
    packet, case = _start(tmp_path)
    for name in (
        TEST,
        M,
        LOCK,
        "tsconfig.json",
        "node_modules/typescript/lib/lib.es5.d.ts",
        "package.json",
    ):
        p = tmp_path / name
        original = p.read_bytes()
        if name == LOCK:
            data = json.loads(original)
            data["red_evidence"] = None
            p.write_text(json.dumps(data))
        elif name == M:
            data = yaml.safe_load(original)
            data["files"]["create"][0]["artifacts"][0]["contract"][
                "counterexample_inputs"
            ] = False
            p.write_text(yaml.safe_dump(data))
        else:
            p.write_bytes(original + b" ")
        assert "error" in _play(tmp_path, packet, case, 2)
        p.write_bytes(original)
    assert _play(tmp_path, packet, case, 1)["status"] == "reproduced"
    new = yaml.safe_load((tmp_path / M).read_text())
    new["supersedes"] = ["math"]
    (tmp_path / "manifests/replacement.manifest.yaml").write_text(yaml.safe_dump(new))
    assert "error" in _play(tmp_path, packet, case, 2)


def test_timeout_or_midrun_drift_discards_the_observation(tmp_path):
    from maid_runner.core.typescript_replay import replay_typescript_case

    packet, case = _start(tmp_path)
    with pytest.raises(ValueError):
        replay_typescript_case(tmp_path, packet, case.counterexample_id, 0.001, 65536)
    for p in (tmp_path / TS, tmp_path / LOCK, packet, tmp_path / "tsconfig.json"):
        before = p.read_bytes()

        def drift(*args, **kwargs):
            value = run_typescript_cases(*args, **kwargs)
            p.write_bytes(before + b" ")
            return value

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("maid_runner.core.typescript_replay.run_typescript_cases", drift)
            assert "error" in _play(tmp_path, packet, case, 2)
        assert p.read_bytes() != before
        p.write_bytes(before)


def test_text_json_and_direct_api_preserve_packet_and_verification_state(tmp_path):
    from maid_runner.core.typescript_replay import replay_typescript_case

    packet, case = _start(tmp_path)
    rel = Path("..") / packet.name
    before = {
        p: p.read_bytes()
        for p in (packet, tmp_path / LOCK, tmp_path / TEST, tmp_path / M, tmp_path / TS)
    }
    expected = replay_counterexample(tmp_path, rel, case.counterexample_id, 30, 65536)
    assert expected == replay_typescript_case(
        tmp_path, packet, case.counterexample_id, 30, 65536
    )
    assert "status=reproduced" in _cli(
        tmp_path, ["replay", case.counterexample_id, "--packet", str(rel)], 1
    )
    data = _play(tmp_path, rel, case, 1)
    assert (
        data["version"] == 3
        and data["actual"] == expected.actual
        and data["counterexample_id"] == case.counterexample_id
    )
    assert all(p.read_bytes() == b for p, b in before.items())
