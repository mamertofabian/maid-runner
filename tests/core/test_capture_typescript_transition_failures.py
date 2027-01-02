"""Only confirmed TS transition observations from this explicit run are releasable."""

from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import pytest
import yaml
from maid_runner.core.counterexamples import (
    read_counterexamples,
    collect_counterexamples,
)
from maid_runner.cli.commands.verify import run_verify
from tests.cli.test_enforce_typescript_transitions import (
    _setup,
    _peer,
    _python,
    _verify,
    LOCK,
)
from tests.cli.test_enforce_typescript_verification import LIVE, _cli, VERIFY
from tests.core.test_resolve_typescript_transition_programs import (
    _source,
    GOOD,
    DEBIT,
)
from tests.core.test_declare_typescript_transitions import TS, M, TEST, RULES
from tests.core.test_execute_typescript_transitions import _peer as _intercept
from tools.semantic_parity import python_parity_project

pytestmark = LIVE


def _capture(root, packet):
    return _verify(root, 1, ["--keep-going", "--packet", str(packet)])


def _cases(root, packet):
    _capture(root, packet)
    return read_counterexamples(packet)


def _section(packet):
    return json.loads(packet.read_text()).get("counterexamples", {})


def _private(packet):
    return [r for r in _section(packet).get("records", []) if r["witness"] is not None]


def test_locked_withdrawal_releases_only_confirmed_failed_rules(tmp_path):
    packet = _setup(tmp_path, approve=True)
    report = _capture(tmp_path, packet)
    assert report["semantic_checks"][0]["evidence"]["violating"] == 6
    assert all(
        r["first_failure"] is None
        for r in report["semantic_checks"][0]["evidence"]["properties"]
    )
    (case,) = read_counterexamples(packet)
    w = case.witness
    assert (
        case.counterexample_id.startswith("ce4-")
        and case.method == "transition"
        and case.role == "original"
    )
    assert (
        case.property_id == "owner-fixed"
        and case.manifest_path == M
        and case.lock_digest
        and case.generator_version is None
    )
    assert (w.initial, w.arguments, w.final, w.result, w.failed_ids) == (
        (1, 7),
        (1,),
        (0, 0),
        True,
        ("owner-fixed",),
    )
    assert w.result is True and _section(packet)["version"] == 4
    assert _cases(tmp_path, packet) == (case,)
    (tmp_path / TS).write_text(
        _source("account.balance = account.balance + amount; return true;")
    )
    (debit,) = _cases(tmp_path, packet)
    assert (
        debit.property_id == "debit"
        and debit.witness.initial == (1, 7)
        and debit.witness.final == (2, 7)
    )


def test_same_counts_with_changed_final_or_result_are_withheld(tmp_path):
    for i, change in enumerate(
        (
            "p.rows[0][1][0][1]=['i','1']",
            "p.rows[0][1][1]=['b',false]",
            "p.rows[0][1][0][1]=['b',false]",
        )
    ):
        root = tmp_path / str(i)
        packet = _setup(root, approve=True)
        with pytest.MonkeyPatch.context() as mp:
            _intercept(
                root,
                mp,
                f"if(fs.existsSync('../second-{i}')){{"
                + change
                + f";fs.writeFileSync('../changed-{i}','1')}}fs.writeFileSync('../second-{i}','1')",
            )
            report = _capture(root, packet)
        assert (tmp_path / f"changed-{i}").exists() and not _private(packet)
        assert report["semantic_checks"][0]["evidence"]["violating"] == 6


def test_implicit_runs_and_unapproved_owners_never_disclose_snapshots(tmp_path):
    packet = _setup(tmp_path)
    _capture(tmp_path, packet)
    assert not _private(packet)
    root = tmp_path / "approved"
    packet = _setup(root, approve=True)
    _verify(root, 1, ["--profile", "agent-retry"])
    assert not _private(root / ".maid/last-failure-packet.json")
    _peer(root)
    peer = root / "manifests/peer.manifest.yaml"
    d = yaml.safe_load(peer.read_text())
    d["files"]["edit"][0]["artifacts"][0]["contract"]["domains"]["amount"]["min"] = 0
    peer.write_text(yaml.safe_dump(d))
    records = _cases(root, packet)
    assert [r.manifest_path for r in records] == [M]


def test_stale_pins_missing_red_and_malformed_config_replace_old_witnesses(tmp_path):
    packet = _setup(tmp_path, approve=True)
    _python(tmp_path)
    assert len(_cases(tmp_path, packet)) == 1
    for name in (TEST, LOCK):
        path = tmp_path / name
        old = path.read_bytes()
        if name == LOCK:
            d = json.loads(old)
            d["red_evidence"] = None
            path.write_text(json.dumps(d))
        else:
            path.write_bytes(old + b" ")
        _capture(tmp_path, packet)
        assert not _private(packet)
        path.write_bytes(old)
    for i, when in enumerate(("!fs.existsSync('seen')", "fs.existsSync('seen')")):
        marker = tmp_path.parent / (tmp_path.name + "-seen")
        marker.unlink(missing_ok=True)
        assert _cases(tmp_path, packet)
        with pytest.MonkeyPatch.context() as mp:
            _intercept(
                tmp_path,
                mp,
                (
                    "if("
                    + when
                    + ") fs.writeFileSync('.maidrc.yaml','private: !!Unknown SECRET');fs.writeFileSync('seen','1')"
                ).replace("'seen'", json.dumps(str(marker))),
            )
            report = _capture(tmp_path, packet)
        assert (tmp_path / ".maidrc.yaml").exists()
        assert not _private(packet) and "SECRET" not in packet.read_text()
        assert report["success"] is False
        (tmp_path / ".maidrc.yaml").unlink()


def test_distinct_runs_and_dependency_drift_cannot_reuse_approval(tmp_path):
    packet = _setup(tmp_path, approve=True)
    assert _cases(tmp_path, packet)
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("npm_config_offline", "true")
        live = run_verify("manifests", tmp_path)
        assert live.semantic_checks[0].evidence.violating == 6
        assert collect_counterexamples(tmp_path, live, 30, 65536) == ()
    for file in (
        TS,
        TEST,
        LOCK,
        "tsconfig.json",
        "node_modules/typescript/lib/lib.es5.d.ts",
    ):
        marker = tmp_path.parent / (tmp_path.name + "-seen")
        marker.unlink(missing_ok=True)
        original = (tmp_path / file).read_bytes()
        with pytest.MonkeyPatch.context() as mp:
            _intercept(
                tmp_path,
                mp,
                f"if(fs.existsSync('seen'))fs.appendFileSync('{file}',' ');fs.writeFileSync('seen','1')".replace(
                    "'seen'", json.dumps(str(marker))
                ),
            )
            _capture(tmp_path, packet)
        assert (tmp_path / file).read_bytes() != original and not _private(packet)
        (tmp_path / file).write_bytes(original)


def test_shape_defects_and_throws_export_no_raw_objects_or_errors(tmp_path):
    packet = _setup(tmp_path, approve=True)
    for change, reason, ids in (
        (
            "Object.defineProperty(account,'SECRET',{value:1});",
            "invalid-structure",
            {"state-shape"},
        ),
        (
            "Reflect.deleteProperty(account,'owner');",
            "invalid-state",
            {"owner-fixed", "state-shape"},
        ),
        ("throw new Error('SECRET');", "exception", RULES),
    ):
        (tmp_path / TS).write_text(
            _source(DEBIT + "if(amount===1){" + change + "}return true;")
        )
        records = _cases(tmp_path, packet)
        assert {r.property_id for r in records} == ids
        assert all(
            r.witness.reason == reason and set(r.witness.failed_ids) == ids
            for r in records
        )
        assert "SECRET" not in packet.read_text()

    # Every record here originally describes the same thrown withdrawal.
    original = json.loads(packet.read_text())
    case = next(r for r in records if r.property_id == "return-shape")
    for mutation in (
        "lock",
        "contract",
        "reason",
        "exception",
        "arity",
        "language",
        "method",
        "duplicate",
    ):
        d = deepcopy(original)
        row = next(
            r
            for r in d["counterexamples"]["records"]
            if r["counterexample_id"] == case.counterexample_id
        )
        native = asdict(case)
        del native["counterexample_id"]
        prefix = "ce4-"
        if mutation == "duplicate":
            req = next(
                r for r in d["requirements"] if r["obligation_id"] == case.obligation_id
            )
            d["requirements"].append(
                dict(req, obligation_id="v1:" + "0" * 64, status="satisfied")
            )
        elif mutation in ("lock", "contract"):
            key = mutation + "_digest"
            row[key] = native[key] = (
                "v1:" if mutation == "contract" else ""
            ) + "0" * 64
        elif mutation == "language":
            prefix = "ce2-"
            for key in (
                "execution_digest",
                "context_digest",
                "generator_version",
                "emit_digest",
            ):
                del row[key], native[key]
            row["file_path"] = native["file_path"] = "src/bank.py"
            row["backend_version"] = native["backend_version"] = "transition-v1"
            row["witness"] = native["witness"]
        elif mutation == "method":
            prefix = "ce3-"
            row["method"] = native["method"] = "exhaustive"
            row["backend_version"] = native["backend_version"] = "typescript-v1"
            row["witness"] = dict(
                inputs=[["i", "1"]], actual=["b", False], reason="violation"
            )
            native["witness"] = dict(inputs=[1], actual=False, reason="violation")
        elif mutation == "exception":
            row["witness"]["failed_ids"] = native["witness"]["failed_ids"] = [
                "return-shape",
                "state-shape",
            ]
        elif mutation == "arity":
            row["witness"]["arguments"] = native["witness"]["arguments"] = []
        else:
            row["witness"]["reason"] = native["witness"]["reason"] = "invalid-state"
        row["counterexample_id"] = (
            prefix
            + hashlib.sha256(
                json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
        packet.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            read_counterexamples(packet)


def test_typed_v4_records_reject_inconsistent_rules_and_transplants(tmp_path):
    packet = _setup(tmp_path, approve=True)
    (case,) = _cases(tmp_path, packet)
    data = json.loads(packet.read_text())
    assert data["counterexamples"]["records"][0]["witness"]["result"] == ["b", True]
    for changes in (
        dict(role="minimized"),
        dict(method="exhaustive"),
        dict(backend_version="transition-v1"),
        dict(generator_version="1.2.3"),
        dict(witness=None),
        dict(counterexample_id="ce3-" + case.counterexample_id[4:]),
    ):
        d = deepcopy(data)
        d["counterexamples"]["records"][0].update(changes)
        packet.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            read_counterexamples(packet)
    for key, v in (
        ("initial", [["i", "01"]]),
        ("final", [["i", "0"]]),
        ("result", ["b", 1]),
        ("failed_ids", ["debit"]),
        ("reason", "invalid-state"),
    ):
        d = deepcopy(data)
        d["counterexamples"]["records"][0]["witness"][key] = v
        packet.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            read_counterexamples(packet)
    for key, v in (
        ("failed_ids", ["debit"]),
        ("reason", "invalid-state"),
        ("obligation_id", "v1:" + "0" * 64),
        ("failed_ids", ["owner-fixed", "owner-fixed"]),
    ):
        d = deepcopy(data)
        record = d["counterexamples"]["records"][0]
        native = asdict(case)
        del native["counterexample_id"]
        if key == "obligation_id":
            row = next(
                r for r in d["requirements"] if r["obligation_id"] == case.obligation_id
            )
            row[key] = record[key] = native[key] = v
        else:
            record["witness"][key] = native["witness"][key] = v
        record["counterexample_id"] = (
            "ce4-"
            + hashlib.sha256(
                json.dumps(native, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
        packet.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            read_counterexamples(packet)
    for key in (
        "required",
        "manifest",
        "status",
        "qualified_name",
        "signature",
        "property_id",
        "obligation_id",
    ):
        d = deepcopy(data)
        row = next(
            r for r in d["requirements"] if r["obligation_id"] == case.obligation_id
        )
        row[key] = False if key == "required" else "different"
        packet.write_text(json.dumps(d))
        with pytest.raises(ValueError):
            read_counterexamples(packet)


def _mixed(root, many=False):
    for name, text in python_parity_project("maximum").items():
        path = root / name.replace("math.manifest", "a" * 107 + ".manifest")
        if name.endswith(".yaml"):
            data = yaml.safe_load(text)
            c = data["files"]["create"][0]["artifacts"][0]["contract"]
            c["domains"] = {"a": {"min": 42, "max": 42}, "b": {"min": 0, "max": 1}}
            if many:
                c["ensures"] = [
                    dict(id="r" * 59 + f"-{i}", expression="result >= a")
                    for i in range(32)
                ]
            text = yaml.safe_dump(data)
        path.write_text(text)


def test_mixed_sections_preserve_ids_size_omission_and_success_clearing(tmp_path):
    # Capture real scalar TS and Python transition records in the same local
    # project before switching its single-file compiler profile.
    from tests.core.test_capture_typescript_counterexamples import (
        _setup as scalar_setup,
    )

    root = tmp_path / "mixed"
    scalar = scalar_setup(root)
    for name, text in python_parity_project("withdrawal").items():
        path = root / name.replace("math.manifest", "z.manifest")
        if name == "calc.py":
            text = text.replace(
                "    return True",
                "    if amount == 1: account['owner'] = 0\n    return True",
            )
        path.write_text(text)
    legacy = _cases(root, scalar)
    assert {r.counterexample_id[:4] for r in legacy} == {"ce2-", "ce3-"}
    historical = json.loads(scalar.read_text())
    root.rename(tmp_path / "earlier")
    tmp_path = root
    packet = _setup(tmp_path, approve=True)
    _mixed(tmp_path)
    records = _cases(tmp_path, packet)
    assert {r.counterexample_id[:4] for r in records} == {"ce1-", "ce4-"}
    assert _section(packet)["omitted"] == 0 and _cases(tmp_path, packet) == records
    # Data-only decoding preserves IDs across versions. Local replay still
    # requires each owner and program to be current.
    joined = json.loads(packet.read_text())
    joined["requirements"].extend(historical["requirements"])
    section = joined["counterexamples"]
    section["records"].extend(historical["counterexamples"]["records"])
    section["total"] = len(section["records"])
    section["records"].sort(
        key=lambda r: (r["manifest_path"], r["obligation_id"], r["role"] != "original")
    )
    packet.write_text(json.dumps(joined))
    assert set(read_counterexamples(packet)) == set(legacy + records)
    (tmp_path / TS).write_text(_source(GOOD))
    (tmp_path / "calc.py").write_text(
        "def maximum(a:int,b:int)->int: return max(a,b)\n"
    )
    _cli(tmp_path, VERIFY + ["--packet", str(packet), "--json"], 0)
    assert not _section(packet)


def test_mixed_packet_omitting_every_ce4_keeps_valid_prefix_and_exact_counts(tmp_path):
    packet = _setup(tmp_path, approve=True)
    _mixed(tmp_path, True)
    records = _cases(tmp_path, packet)
    section = _section(packet)
    assert (
        section["version"] == 4
        and section["total"] == 33
        and section["omitted"] == 33 - len(records) > 0
    )
    assert records and all(r.counterexample_id.startswith("ce1-") for r in records)
    assert (
        len(json.dumps(section, indent=2).encode()) <= 32768
        and _cases(tmp_path, packet) == records
    )
