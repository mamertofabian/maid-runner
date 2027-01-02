"""Locked CLI verification, inspection and replay for withdrawal."""

from pathlib import Path
import json
import sys
import pytest
import yaml
from maid_runner.cli.commands._main import main

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)
M = "manifests/bank.manifest.yaml"
SRC = Path("bank.py")
PIN = Path(".maid/plan-locks/bank.lock.json")
VERIFY = ["verify", "--no-changed-scope"]
VIEW = ["--summary", "--obligations", M, "--json"]


def _marker(name):
    root = Path.cwd()
    return root.parent / (root.name + "." + name)


def _source(faults="owner debit", record=False):
    header = (
        "from dataclasses import dataclass\n@dataclass\nclass Account:\n    balance:int\n    owner:int\n    currency:int\n"
        if record
        else ""
    )
    body = (
        "def withdraw(account:"
        + ("Account" if record else "dict")
        + ",amount:int)->bool:\n"
    )
    body += f"    if amount>0: open({str(_marker('calls'))!r},'a').write('x')\n"
    if "exception" in faults:
        body += "    if amount>0:raise ValueError('CANARY')\n"
    if "owner" in faults:
        body += "    account.owner=918279\n"
    if "delete" in faults:
        body += "    del account.currency\n"
    body += (
        "    account.balance -= amount"
        + (" + 1" if "debit" in faults else "")
        + "\n    return True\n"
    )
    if not record:
        for key in ("owner", "currency", "balance"):
            body = body.replace("account." + key, f"account['{key}']")
    SRC.write_text(header + body)


def _project(
    root, mp, record=False, approved=True, faults="owner debit", mixed=False, lock=True
):
    root.mkdir(exist_ok=True)
    mp.chdir(root)
    Path("manifests").mkdir()
    state = dict(
        parameter="account",
        shape="dataclass" if record else "dict",
        fields=[
            dict(name=n, type="int", min=lo, max=hi)
            for n, lo, hi in [("balance", 0, 3), ("owner", 7, 8), ("currency", 1, 2)]
        ],
    )
    contract = dict(
        mode="transition",
        state=state,
        domains={"amount": dict(min=0, max=4)},
        requires=["amount > 0 and amount <= account.balance"],
        ensures=[
            dict(id="accepted", expression="result == True"),
            dict(
                id="debit",
                expression="account.balance == old(account.balance) - amount",
            ),
        ],
        preserves=[
            dict(id=n + "-fixed", path="account." + n) for n in ("owner", "currency")
        ],
        counterexample_inputs=approved,
    )
    if "bounded" in faults:
        contract["ensures"].append(
            dict(id="bounded", expression="account.balance + 1 > 0")
        )
    a = dict(
        kind="function",
        name="withdraw",
        args=[
            dict(name="account", type="Account" if record else "dict"),
            dict(name="amount", type="int"),
        ],
        returns="bool",
        contract=contract,
    )
    d = dict(
        schema="2",
        goal="withdraw",
        type="feature",
        files=dict(create=[dict(path="bank.py", artifacts=[a])], read=["test_bank.py"]),
        validate=["python -m pytest test_bank.py -q"],
    )
    if record:
        d["files"]["create"][0]["artifacts"] += [
            dict(kind="class", name="Account"),
            *[
                dict(kind="attribute", name=n, of="Account", type="int")
                for n in ("balance", "owner", "currency")
            ],
        ]
    if mixed:
        d["files"]["create"].append(
            dict(
                path="peer.py",
                artifacts=[
                    dict(
                        kind="function",
                        name="ok",
                        args=[],
                        returns="bool",
                        contract=dict(
                            domains={}, ensures=[dict(id="ok", expression="result")]
                        ),
                    )
                ],
            )
        )
        Path("peer.py").write_text("def ok()->bool:return sum((1,2))==3")
    if mixed == "generated":
        d["files"]["create"][1]["artifacts"][0]["contract"].update(
            strategy="generated",
            generation=dict(seed=1, examples=1, max_attempts=2, shrink_steps=0),
        )
    Path(M).write_text(yaml.safe_dump(d))
    Path("test_bank.py").write_text(
        ("from peer import ok\n" if mixed else "")
        + "from bank import withdraw"
        + (",Account" if record else "")
        + "\ndef test_example():\n    assert withdraw("
        + ("Account(2,7,1)" if record else "dict(balance=2,owner=7,currency=1)")
        + ",0)"
        + (" and ok()" if mixed else "")
        + (
            "\n    # state\n    a=Account(1,7,1)\n    assert (a.balance,a.owner,a.currency)==(1,7,1)"
            if record
            else ""
        )
    )
    if lock:
        _source("", record)
        SRC.write_text(SRC.read_text().replace("return True", "return False"))
        assert main(["plan", "lock", M]) == 0
    _source(faults, record)
    return root.parent / (root.name + ".json")


def _json(cap, args, code=1):
    cap.readouterr()
    rc = main(args)
    out = cap.readouterr().out
    assert rc == code, out
    return json.loads(out)


def _packet(cap, path):
    _json(cap, VERIFY + ["--packet", str(path), "--json"])
    section = json.loads(path.read_text())["counterexamples"]
    assert section["version"] == 2
    return {r["property_id"]: r for r in section["records"]}


def _play(cap, path, r, code=1):
    return _json(
        cap, ["replay", r["counterexample_id"], "--packet", str(path), "--json"], code
    )


def _failed(d):
    return {
        r["property_id"]
        for r in d["requirements"]
        if r["rule"] == "property" and r["status"] == "failed"
    }


def test_transition_contracts_schedule_once_and_block_per_rule(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.cli.commands.verify import run_verify
    from maid_runner.core.result import SemanticCheck

    _project(tmp_path, monkeypatch)
    run = run_verify("manifests", tmp_path)
    (check,) = run.semantic_checks
    assert (
        isinstance(check, SemanticCheck)
        and check.method == "transition"
        and check.evidence.violating == 24
    )
    assert len(check.obligation_ids) == 6 and _marker("calls").read_text() == "x" * 24
    d = _json(capsys, VERIFY + ["--json"])
    assert _failed(d) == {"owner-fixed", "debit"} and not d["success"]


def test_task_exclusions_and_failed_prerequisites_never_invoke_targets(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, lock=False)
    d = _json(capsys, VERIFY + ["--require-plan-lock", "--json"])
    assert not _marker("calls").exists() and not d.get("semantic_checks")
    pending = _json(capsys, ["obligations", M, "--json"])["obligations"]
    assert pending["version"] == 6 and not pending["semantic_checks"]
    import subprocess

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
    excluded = _json(
        capsys, VERIFY + VIEW + ["--since", "HEAD", "--test-scope", "task"], 0
    )
    rows = [r for r in excluded["requirements"] if r["rule"] == "property"]
    assert (
        len(rows) == 6
        and all(r["status"] == "skipped" for r in rows)
        and not _marker("calls").exists()
    )


def test_independent_existing_gates_and_sibling_failures_remain_blocking(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, mixed=True, faults="")
    Path("peer.py").write_text("def ok()->bool:return sum((1,2))==400")
    d = _json(capsys, VERIFY + ["--json", "--keep-going"])
    assert not d["success"] and any(
        s["name"] == "tests" and not s["success"] for s in d["stages"]
    )


def test_text_summary_and_json_identify_rule_field_and_typed_delta(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch)
    for opts in ([], ["--summary"]):
        d = _json(capsys, VERIFY + opts + ["--json"])
        e = d["semantic_checks"][0]["evidence"]
        assert (
            e["eligible"] == 24
            and e["excluded"] == 56
            and e["backend_version"] == "transition-v1"
        )
        w = next(
            p["first_failure"]
            for p in e["properties"]
            if p["property_id"] == "owner-fixed"
        )
        assert (
            w["initial"] == [1, 7, 1]
            and w["final"] == [-1, 918279, 1]
            and w["result"] is True
        )
        assert main(VERIFY + opts) == 1
        text = capsys.readouterr().out
        assert all(
            k in text for k in ("owner-fixed", "account.owner", "918279", "debit", "24")
        )


def test_v6_mixed_inspection_rebuilds_local_trust_links_without_imports(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch, mixed=True)
    SRC.write_text(
        f"open({str(_marker('imported'))!r},'w').close()\n" + SRC.read_text()
    )
    data = _json(capsys, VERIFY + VIEW + ["--keep-going"])
    report = data["obligations"]
    assert report["version"] == 6 and len(report["semantic_checks"]) == 2
    _marker("calls").unlink()
    _marker("imported").unlink()
    p.write_text(json.dumps(data))
    assert _json(capsys, ["obligations", M, "--report", str(p), "--json"]) == data
    assert not _marker("calls").exists() and not _marker("imported").exists()


def test_stale_and_forged_transition_reports_are_rejected(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.cli.commands._main import build_parser
    from maid_runner.cli.commands.obligations import cmd_obligations

    p = _project(tmp_path, monkeypatch, faults="owner debit bounded")
    data = _json(capsys, VERIFY + VIEW + ["--keep-going"])
    args = ["obligations", M, "--report", str(p), "--json"]
    p.write_text(json.dumps(data))
    assert _json(capsys, args) == data
    for mode in range(6):
        copy = json.loads(json.dumps(data))
        r = copy["obligations"]
        if mode == 0:
            r["version"] = 5
        elif mode == 1:
            r["semantic_checks"] = []
        elif mode == 2:
            r["semantic_checks"][0]["evidence"]["checked"] = 0
        elif mode == 3:
            r["semantic_checks"][0]["evidence"]["properties"][0] = None
        elif mode == 4:
            props = r["semantic_checks"][0]["evidence"]["properties"]
            next(prop for prop in props if prop["property_id"] == "debit")[
                "first_failure"
            ]["final"][0] = (2**63 - 1)
        else:
            _source("")
        import hashlib

        body = {k: v for k, v in r.items() if k != "provenance"}
        r["provenance"] = hashlib.sha256(
            json.dumps(
                [r["context_digest"], copy["success"], body],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        p.write_text(json.dumps(copy))
        assert "error" in _json(capsys, args, 2)
        assert cmd_obligations(build_parser().parse_args(args)) == 2
        assert "error" in json.loads(capsys.readouterr().out)


def test_unapproved_values_are_redacted_in_all_transition_outputs(
    tmp_path, monkeypatch, capsys
):
    for index, options in enumerate([dict(approved=False), dict(lock=False)]):
        p = _project(tmp_path / str(index), monkeypatch, **options)
        d = _json(capsys, VERIFY + VIEW + ["--packet", str(p)])
        assert "918279" not in json.dumps(d) + p.read_text()
        assert "redact" in json.dumps(d)
        full = _json(capsys, VERIFY + ["--json"])
        for checks in (full["semantic_checks"], d["obligations"]["semantic_checks"]):
            evidence = checks[0]["evidence"]
            assert all(prop["first_failure"] is None for prop in evidence["properties"])
            assert not any(
                '"' + key + '":' in json.dumps(evidence)
                for key in ("initial", "arguments", "final", "result", "deltas")
            )
        assert main(VERIFY) == 1 and "918279" not in capsys.readouterr().out
        r = json.loads(p.read_text())["counterexamples"]["records"][0]
        assert r["witness"] is None and "error" in _play(capsys, p, r, 2)


def test_owned_packets_reproduce_witnesses_with_bounded_output_and_cleanup(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexamples import Counterexample, read_counterexamples

    p = _project(tmp_path, monkeypatch)
    records = _packet(capsys, p)
    assert set(records) == {"owner-fixed", "debit"}
    assert (
        len(json.dumps(json.loads(p.read_text())["counterexamples"]).encode()) <= 32768
    )
    for item in read_counterexamples(p):
        assert (
            isinstance(item, Counterexample)
            and item.witness.arguments == (1,)
            and item.role == "original"
        )
    _source("")
    _json(capsys, VERIFY + ["--json", "--packet", str(p)], 0)
    assert json.loads(p.read_text())[
        "exit_code"
    ] == 0 and "counterexamples" not in json.loads(p.read_text())


def test_unsafe_targets_tampered_pins_and_invalid_inputs_fail_before_import(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch)
    r = _packet(capsys, p)["debit"]
    raw = p.read_bytes()
    SRC.write_text(
        f"open({str(_marker('imported'))!r},'w').close()\n" + SRC.read_text()
    )
    for key, value in [
        ("arguments", [0]),
        ("initial", [99, 7, 1]),
        ("final", [1, 7, 1]),
    ]:
        data = json.loads(raw)
        next(
            x for x in data["counterexamples"]["records"] if x["property_id"] == "debit"
        )["witness"][key] = value
        p.write_text(json.dumps(data))
        assert "error" in _play(capsys, p, r, 2)
    p.write_bytes(raw)
    Path("test_bank.py").write_text("# changed")
    assert "error" in _play(capsys, p, r, 2) and not _marker("imported").exists()


def test_reverse_replay_order_rebuilds_fresh_dictionary_and_dataclass_instances(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexample_replay import (
        ReplayResult,
        replay_counterexample,
    )

    for shape in (True, False):
        p = _project(tmp_path / str(shape), monkeypatch, record=shape)
        records = list(_packet(capsys, p).values())
        before = p.read_bytes(), PIN.read_bytes()
        _marker("calls").unlink()
        for r in records + records[::-1]:
            result = replay_counterexample(
                Path.cwd(), p, r["counterexample_id"], 5, 65536
            )
            assert (
                isinstance(result, ReplayResult)
                and result.status == "reproduced"
                and result.transition.initial == (1, 7, 1)
            )
        assert _marker("calls").read_text() == "xxxx" and before == (
            p.read_bytes(),
            PIN.read_bytes(),
        )


def test_single_rule_repair_leaves_an_independent_failure_blocking(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch)
    r = _packet(capsys, p)
    _source("owner")
    d = _play(capsys, p, r["debit"], 0)
    assert d["source_changed"] and d["status"] == "satisfied"
    assert _failed(_json(capsys, VERIFY + ["--json"])) == {"owner-fixed"}


def test_documented_full_repair_checks_all_eligible_tuples_and_clears_packet(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch, record=True)
    _packet(capsys, p)
    _source("", True)
    d = _json(capsys, VERIFY + VIEW + ["--packet", str(p)], 0)
    assert d["obligations"]["semantic_checks"][0]["evidence"][
        "passed"
    ] == 24 and "counterexamples" not in json.loads(p.read_text())


def test_pure_generated_and_legacy_replay_payloads_remain_compatible(
    tmp_path, monkeypatch, capsys
):
    _project(tmp_path, monkeypatch, mixed=True)
    d = _json(capsys, VERIFY + VIEW + ["--keep-going"])
    pure = next(
        c for c in d["obligations"]["semantic_checks"] if c["method"] == "exhaustive"
    )
    assert pure["evidence"]["passed"] == 1 and "transition" not in pure["evidence"]

    _project(tmp_path / "generated", monkeypatch, mixed="generated")
    generated = _json(capsys, VERIFY + VIEW + ["--keep-going"])
    assert {c["method"] for c in generated["obligations"]["semantic_checks"]} == {
        "transition",
        "generated",
    }
    assert generated["obligations"]["version"] == 6


def test_automatic_shape_failures_block_verify_and_replay_by_scoped_id(
    tmp_path, monkeypatch, capsys
):
    p = _project(tmp_path, monkeypatch, faults="delete")
    records = _packet(capsys, p)
    assert set(records) == {"currency-fixed", "state-shape"}
    assert _play(capsys, p, records["state-shape"])["transition"]["final"] == [
        0,
        7,
        None,
    ]

    for approved in (False, True):
        for fault in ("delete", "exception"):
            _project(
                tmp_path / (fault + str(approved)),
                monkeypatch,
                approved=approved,
                faults=fault,
            )
            data = _json(capsys, VERIFY + ["--json"])
            props = data["semantic_checks"][0]["evidence"]["properties"]
            shape = next(row for row in props if row["property_id"] == "state-shape")
            assert shape["affected_fields"] == (
                ["account.currency"] if fault == "delete" else []
            )
            assert "CANARY" not in json.dumps(data)
            if approved:
                if fault == "delete":
                    assert shape["deltas"] == {
                        "account.balance": {"before": 1, "after": 0}
                    }
                assert all(
                    "account.currency" not in row.get("deltas", {}) for row in props
                )
                if fault == "exception":
                    assert all(not row.get("deltas") for row in props)
            else:
                assert all(
                    not row["first_failure"] and "deltas" not in row for row in props
                )
