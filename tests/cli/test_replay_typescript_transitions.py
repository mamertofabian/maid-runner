"""Read-only replay of one native object transition and the published repair loop."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
from dataclasses import asdict, replace
from pathlib import Path
import pytest

from maid_runner.core.counterexamples import read_counterexamples
from maid_runner.core.counterexample_replay import replay_counterexample
from maid_runner.core.typescript_replay import replay_typescript_case
from tests.cli.test_enforce_typescript_transitions import _setup, _verify, LOCK
from tests.cli.test_enforce_typescript_verification import LIVE, MODULES, _cli
from tests.core.test_declare_typescript_transitions import _data, _artifact, M, TS, TEST
from tests.core.test_resolve_typescript_transition_programs import (
    _source,
    DEBIT,
    GOOD,
    BAD,
)
from tests.core.test_execute_typescript_transitions import _peer

pytestmark = LIVE
ROOT = Path(__file__).resolve().parents[2]


def _start(root, body=BAD, key="owner-fixed", data=None):
    packet = _setup(root, body, approve=True, data=data)
    _verify(root, 1, ["--packet", str(packet)])
    case = next(c for c in read_counterexamples(packet) if c.property_id == key)
    return packet, case


def _play(root, packet, case, code):
    return _cli(
        root,
        ["replay", case.counterexample_id, "--packet", str(packet), "--json"],
        code,
    )


def test_approved_withdrawal_replays_one_fresh_fixture_across_all_entry_points(
    tmp_path,
):
    with pytest.MonkeyPatch.context() as mp:
        marker = tmp_path.parent / (tmp_path.name + ".calls")
        _peer(
            tmp_path,
            mp,
            "fs.appendFileSync(" + json.dumps(str(marker)) + ",String(p.count))",
        )
        packet, case = _start(tmp_path)
        marker.unlink()
        a = replay_typescript_case(tmp_path, packet, case.counterexample_id, 30, 65536)
        b = replay_counterexample(
            tmp_path, Path("..") / packet.name, case.counterexample_id, 30, 65536
        )
        assert (
            a == b
            and a.status == "reproduced"
            and a.method == "transition"
            and not a.source_changed
        )
        assert (
            a.actual is True
            and a.transition.initial == (1, 7)
            and a.transition.arguments == (1,)
            and a.transition.final == (0, 0)
        )
        result = _play(tmp_path, packet, case, 1)
        assert result["version"] == 4 and result["transition"]["failed_ids"] == [
            "owner-fixed"
        ]
        assert "status=reproduced" in _cli(
            tmp_path, ["replay", case.counterexample_id, "--packet", str(packet)], 1
        )
        assert marker.read_text() == "1111"


def test_shape_preservation_and_result_rules_are_independent_on_replay(tmp_path):
    body = (
        DEBIT
        + "if(amount===1){Reflect.deleteProperty(account,'owner');return false;}return true;"
    )
    packet, case = _start(tmp_path, body)
    records = {c.property_id: c for c in read_counterexamples(packet)}
    assert set(records) == {"owner-fixed", "state-shape", "accepted"}
    for key, c in records.items():
        r = _play(tmp_path, packet, c, 1)
        assert r["status"] == "reproduced" and r["transition"]["failed_ids"] == [key]
    (tmp_path / TS).write_text(_source(BAD))
    assert _play(tmp_path, packet, records["state-shape"], 0)["status"] == "satisfied"
    assert _play(tmp_path, packet, case, 1)["status"] == "changed-failure"
    assert _play(tmp_path, packet, records["accepted"], 0)["status"] == "satisfied"
    second = tmp_path / "throw"
    packet, shape = _start(
        second, "if(amount===1) throw new Error('SECRET');" + GOOD, "return-shape"
    )
    assert _play(second, packet, shape, 1)["status"] == "reproduced"
    (second / TS).write_text(_source(GOOD))
    assert _play(second, packet, shape, 0)["status"] == "satisfied"


def test_changed_post_state_with_equal_return_is_changed_failure(tmp_path):
    packet, case = _start(tmp_path)
    (tmp_path / TS).write_text(_source(BAD.replace("owner = 0", "owner = 1")))
    r = _play(tmp_path, packet, case, 1)
    assert (
        r["status"] == "changed-failure" and r["source_changed"] and r["actual"] is True
    )
    assert r["transition"]["final"] == [0, 1]
    (tmp_path / TS).write_text(
        _source("account.balance = account.balance + amount; return true;")
    )
    assert _play(tmp_path, packet, case, 0)["status"] == "satisfied"


def test_sibling_overflow_cannot_mask_selected_success(tmp_path):
    d = _data()
    c = _artifact(d)["contract"]
    c["requires"].append("amount == 1")
    c["ensures"].append(
        dict(id="extra", expression="account.owner + 9007199254740991 >= 0")
    )
    packet, case = _start(tmp_path, data=d)
    assert _play(tmp_path, packet, case, 1)["status"] == "reproduced"
    (tmp_path / TS).write_text(_source(GOOD))
    assert _play(tmp_path, packet, case, 0)["status"] == "satisfied"
    assert (
        _verify(tmp_path)["semantic_checks"][0]["evidence"]["status"] == "inconclusive"
    )


def test_rehashed_invalid_or_foreign_cases_never_invoke_the_target(tmp_path):
    with pytest.MonkeyPatch.context() as mp:
        marker = tmp_path.parent / (tmp_path.name + ".called")
        _peer(tmp_path, mp, "fs.writeFileSync(" + json.dumps(str(marker)) + ",'1')")
        packet, case = _start(tmp_path)
        marker.unlink()
        saved = packet.read_text()
        assert "error" in _play(tmp_path.parent, packet, case, 2)
        for key, v in (
            ("initial", (0, 7)),
            ("arguments", (0,)),
            ("final", (0, 7)),
            ("initial", (1, 9)),
            ("arguments", (True,)),
            ("result", False),
            ("context_digest", "sha256:" + "0" * 64),
            ("execution_digest", "sha256:" + "1" * 64),
        ):
            data = json.loads(saved)
            row = data["counterexamples"]["records"][0]
            native = asdict(case)
            del native["counterexample_id"]
            if key.endswith("_digest"):
                row[key] = native[key] = v
            else:
                native["witness"][key] = v

                def encode(x):
                    return ["b", x] if type(x) is bool else ["i", str(x)]

                row["witness"][key] = (
                    encode(v) if type(v) is bool else list(map(encode, v))
                )
            row["counterexample_id"] = (
                "ce4-"
                + hashlib.sha256(
                    json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
            )
            packet.write_text(json.dumps(data))
            forged = replace(case, counterexample_id=row["counterexample_id"])
            assert "error" in _play(tmp_path, packet, forged, 2)
        assert not marker.exists()


def test_dependency_pin_packet_and_midrun_drift_discard_observations(tmp_path):
    with pytest.MonkeyPatch.context() as mp:
        signal = tmp_path.parent / (tmp_path.name + ".signal")
        _peer(
            tmp_path,
            mp,
            "const s="
            + json.dumps(str(signal))
            + ";if(fs.existsSync(s))fs.appendFileSync(fs.readFileSync(s,'utf8'),' ')",
        )
        packet, case = _start(tmp_path)
        for name in (
            TEST,
            LOCK,
            M,
            "package.json",
            "tsconfig.json",
            "node_modules/typescript/lib/lib.es5.d.ts",
        ):
            p = tmp_path / name
            old = p.read_bytes()
            p.write_bytes(old + b" ")
            if name == M:
                p.write_bytes(
                    old.replace(
                        b"counterexample_inputs: true", b"counterexample_inputs: false"
                    )
                )
            assert "error" in _play(tmp_path, packet, case, 2)
            p.write_bytes(old)
        assert _play(tmp_path, packet, case, 1)["status"] == "reproduced"
        for p in (
            packet,
            tmp_path / TS,
            tmp_path / LOCK,
            tmp_path / TEST,
            tmp_path / "tsconfig.json",
        ):
            before = p.read_bytes()
            signal.write_text(str(p))
            assert "error" in _play(tmp_path, packet, case, 2)
            assert p.read_bytes() != before
            p.write_bytes(before)


def test_replay_preserves_verification_state_and_sanitizes_errors(tmp_path):
    packet, case = _start(tmp_path)
    before = {
        p: p.read_bytes()
        for p in (packet, tmp_path / TEST, tmp_path / LOCK, tmp_path / M, tmp_path / TS)
    }
    assert _play(tmp_path, packet, case, 1)["status"] == "reproduced"
    assert all(p.read_bytes() == v for p, v in before.items())
    for target in (replay_counterexample, replay_typescript_case):
        with pytest.raises(ValueError):
            target(tmp_path, packet, case.counterexample_id, 0.001, 65536)
    (tmp_path / ".maidrc.yaml").write_text("private: !!Bad SECRET")
    for target in (replay_counterexample, replay_typescript_case):
        with pytest.raises(ValueError) as err:
            target(tmp_path, packet, case.counterexample_id, 30, 65536)
        assert "SECRET" not in str(err.value)
    assert "error" in _play(tmp_path, packet, case, 2)


def _block(key):
    doc = (ROOT / "docs/reference/examples.rst").read_text()
    prefix = ".. ts-withdrawal " + key + "\n"
    assert doc.count(prefix) == 1
    return (
        textwrap.dedent(
            doc.split(prefix)[1]
            .split("\n\n", 1)[1]
            .split("\n\n.. end-ts-withdrawal")[0]
        ).strip()
        + "\n"
    )


def test_published_withdrawal_needs_full_revalidation_after_single_case_repair(
    tmp_path,
):
    root = tmp_path / "bank"
    for name, key in (
        (M, "manifest"),
        (TEST, "test"),
        (TS, "red"),
        ("package.json", "package"),
        ("tsconfig.json", "config"),
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(_block(key))
    for name in ("semantic-verification.md", "agent-retry-protocol.md"):
        assert (
            "reference/examples.rst#verify-a-typescript-withdrawal"
            in (ROOT / "docs" / name).read_text()
        )
    shutil.copytree(MODULES / "typescript", root / "node_modules/typescript")
    (root / "node_modules/vitest").symlink_to(
        MODULES / "vitest", target_is_directory=True
    )
    (root / "node_modules/.bin").mkdir()
    (root / "node_modules/.bin/vitest").symlink_to(MODULES / ".bin/vitest")

    def run(key, code, case=""):
        argv = shlex.split(_block(key).replace("$CASE_ID", case))
        assert argv[0] == "maid"
        return _cli(root, argv[1:], code)

    run("lock", 0)
    assert json.loads((root / LOCK).read_text())["red_evidence"]["red"]
    before = {p: (root / p).read_bytes() for p in (TEST, M, LOCK)}
    (root / TS).write_text(_block("faulty"))
    subprocess.run(
        shlex.split(_block("ordinary")),
        cwd=root,
        check=True,
        env=dict(os.environ, npm_config_offline="true"),
    )
    packet = tmp_path / "withdrawal.packet.json"

    def full(code, count):
        report = run("verify", code)
        e = report["semantic_checks"][0]["evidence"]
        assert (e["candidates"], e["excluded"], e["checked"], e["violating"]) == (
            40,
            28,
            12,
            count,
        )

    def select():
        ident = subprocess.check_output(
            [sys.executable, "-c", _block("selector")], cwd=root, text=True
        ).strip()
        r = next(
            r for r in read_counterexamples(packet) if r.counterexample_id == ident
        )
        assert (
            r.manifest_path,
            r.file_path,
            r.function_name,
            r.property_id,
            r.role,
        ) == (M, TS, "withdraw", "owner-fixed", "original")
        return ident

    full(1, 6)
    ident = select()
    assert run("replay", 1, ident)["status"] == "reproduced"
    (root / TS).write_text(_block("partial"))
    assert run("replay", 0, ident)["status"] == "satisfied"
    full(1, 5)
    latest = select()
    assert latest != ident and "error" in run("replay", 2, ident)
    (root / TS).write_text(_block("fixed"))
    full(0, 0)
    assert json.loads(packet.read_text())["exit_code"] == 0
    assert "error" in run("replay", 2, latest)
    assert all((root / p).read_bytes() == v for p, v in before.items())
