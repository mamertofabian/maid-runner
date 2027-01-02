"""Finite state declarations and scalar observation boundaries."""

from dataclasses import replace
import json
from pathlib import Path

import pytest
import yaml
from maid_runner.cli.commands._main import main
from maid_runner.cli.commands.verify import run_verify
from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.plan_lock import PlanLock, revision_preserves_red_evidence
from maid_runner.core.semantic_contract import semantic_contract_digest


def _data(shape="dict"):
    state = dict(
        parameter="account",
        shape=shape,
        fields=[
            dict(name=n, type="int", min=low, max=h)
            for n, low, h in [("balance", 0, 3), ("owner", 7, 8), ("currency", 1, 2)]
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
    )
    a = dict(
        kind="function",
        name="withdraw",
        args=[
            dict(name="account", type="dict" if shape == "dict" else "Account"),
            dict(name="amount", type="int"),
        ],
        returns="bool",
        contract=contract,
    )
    return dict(
        schema="2",
        goal="withdraw",
        type="feature",
        files=dict(create=[dict(path="bank.py", artifacts=[a])], read=["test_bank.py"]),
        validate=["python -m pytest test_bank.py -q"],
    )


def _contract(data):
    return data["files"]["create"][0]["artifacts"][0]["contract"]


def _write(root, data):
    p = root / "manifests/bank.manifest.yaml"
    p.parent.mkdir(exist_ok=True)
    p.write_text(yaml.safe_dump(data))
    return p


def _art(root, data):
    return load_manifest(_write(root, data)).files_create[0].artifacts[0]


def test_dictionary_and_dataclass_declarations_round_trip_in_order(tmp_path):
    from maid_runner.core.types import StateField, StateFixture, PreservationRule

    for shape in ("dict", "dataclass"):
        data = _data(shape)
        _contract(data)["state"]["fields"].append(dict(name="active", type="bool"))
        m = load_manifest(_write(tmp_path, data))
        c = m.files_create[0].artifacts[0].contract
        assert c.mode == "transition" and isinstance(c.state, StateFixture)
        assert c.state.parameter == "account" and c.state.shape == shape
        assert c.state.fields[0] == StateField("balance", "int", 0, 3)
        assert [(f.name, f.type, f.minimum, f.maximum) for f in c.state.fields][-1] == (
            "active",
            "bool",
            None,
            None,
        )
        assert c.preserves[0] == PreservationRule("owner-fixed", "account.owner")
        assert [(p.id, p.path) for p in c.preserves][-1] == (
            "currency-fixed",
            "account.currency",
        )
        for ext in ("yaml", "json"):
            p = tmp_path / f"out.{ext}"
            save_manifest(m, p)
            assert load_manifest(p).files_create == m.files_create


def test_strict_schema_rejects_ambiguous_shapes_duplicates_and_aliases():
    assert not validate_manifest_schema(_data())
    for bad in (
        {"shape": "object"},
        {"parameter": "amount"},
        {"factory": "bad"},
        {"fields": []},
        {"fields": [dict(name="x", type="bool", min=0)]},
        {"fields": [dict(name="__dict__", type="bool")]},
    ):
        data = _data()
        _contract(data)["state"].update(bad)
        assert validate_manifest_schema(data)
    for key, val in [("mode", "pure"), ("strategy", "generated"), ("domains", {})]:
        data = _data()
        _contract(data)[key] = val
        assert validate_manifest_schema(data)
    data = _data()
    fields = _contract(data)["state"]["fields"]
    fields.append(fields[0])
    assert validate_manifest_schema(data)


def test_preservation_paths_and_ids_share_the_postcondition_namespace():
    assert not validate_manifest_schema(_data())
    for key, value in [
        ("id", "debit"),
        ("id", "currency-fixed"),
        ("path", "account.currency"),
        ("path", "account.bad"),
    ]:
        d = _data()
        _contract(d)["preserves"][0][key] = value
        assert validate_manifest_schema(d)


def test_old_is_postcondition_only_and_paths_bind_to_declared_slots(tmp_path):
    from maid_runner.core.transition_contract import (
        PreparedTransition,
        prepare_transition,
        accepts_transition_inputs,
        failed_transition_rules,
    )

    d = _data()
    plan = prepare_transition(_art(tmp_path, d))
    assert isinstance(plan, PreparedTransition) and plan.artifact.name == "withdraw"
    assert (
        plan.slot_names
        == ("account.balance", "account.owner", "account.currency", "amount")
        and plan.candidate_count == 80
    )
    assert accepts_transition_inputs(
        plan, (2, 7, 1), (2,)
    ) and not accepts_transition_inputs(plan, (2, 7, 1), (3,))
    assert failed_transition_rules(plan, (2, 7, 1), (2,), (0, 7, 1), True) == ()
    assert failed_transition_rules(plan, (2, 7, 1), (2,), (1, 8, 1), False) == (
        "accepted",
        "debit",
        "owner-fixed",
    )
    assert failed_transition_rules(plan, (2, 7, 1), (2,), (False, 7, 1), 1) == (
        "accepted",
        "debit",
        "return-shape",
        "state-shape",
    )
    _contract(d)["requires"] = ["old(account.balance)>0"]
    assert validate_manifest_schema(d)


def test_unapproved_calls_and_nested_access_fail_without_import(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("bank.py").write_text("open('called','w').close()")
    assert _art(tmp_path, _data()).name == "withdraw"
    for expr in [
        "account.owner.real",
        "account.unknown",
        "account",
        "old(amount)",
        "abs(amount)",
        "account[0]",
        "old(old(account.owner))",
        "__import__('bank')",
    ]:
        d = _data()
        _contract(d)["ensures"][0]["expression"] = expr + " == 1"
        assert validate_manifest_schema(d)
    assert not Path("called").exists()


def test_combined_slot_rule_and_product_budgets_are_enforced():
    assert not validate_manifest_schema(_data())
    for k in range(3):
        d = _data()
        c = _contract(d)
        if k == 0:
            c["state"]["fields"] += [
                dict(name=f"x{i}", type="int", min=0, max=0) for i in range(13)
            ]
        elif k == 1:
            c["requires"] = ["True"] * 29
        else:
            c["domains"]["amount"]["max"] = 4096
        assert validate_manifest_schema(d)


def test_invalid_programmatic_saves_leave_the_destination_unchanged(tmp_path):
    m = load_manifest(_write(tmp_path, _data()))
    f = m.files_create[0]
    a = f.artifacts[0]
    p = tmp_path / "out.yaml"
    p.write_text("original")
    for bad in [
        replace(a.contract, mode="pure"),
        replace(a.contract, preserves=a.contract.preserves * 2),
        replace(a.contract, state=replace(a.contract.state, fields=[])),
    ]:
        with pytest.raises(ValueError):
            save_manifest(
                replace(
                    m, files_create=(replace(f, artifacts=(replace(a, contract=bad),)),)
                ),
                p,
            )
        assert p.read_text() == "original"


def test_fixture_and_preservation_edits_invalidate_lock_and_red_reuse(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    p = _write(tmp_path, _data())
    Path("test_bank.py").write_text("def test_red(): assert False")
    assert main(["plan", "lock", str(p)]) == 0
    path = Path(".maid/plan-locks/bank.lock.json")
    lock = PlanLock.load(path)
    snapshot = json.loads(path.read_text())["_manifest_contract"]
    for n in range(2):
        d = _data()
        if n:
            _contract(d)["preserves"].pop()
        else:
            _contract(d)["state"]["fields"].reverse()
        _write(tmp_path, d)
        assert main(["plan", "status", str(p)]) != 0
        assert not revision_preserves_red_evidence(lock, p, tmp_path, snapshot)
        assert (
            main(
                [
                    "plan",
                    "revise",
                    str(p),
                    "--reason",
                    "changed",
                    "--preserve-red-evidence",
                ]
            )
            == 2
        )


def test_pure_and_generated_contracts_preserve_legacy_digests(tmp_path):
    import hashlib

    for generated in (False, True):
        d = _data()
        a = d["files"]["create"][0]["artifacts"][0]
        a["args"] = a["args"][1:]
        c = dict(
            domains={"amount": dict(min=0, max=4)},
            ensures=[dict(id="ok", expression="result")],
        )
        payload = [
            [["amount", "int"]],
            "bool",
            [["amount", 0, 4]],
            [],
            [["ok", "result"]],
        ]
        if generated:
            c.update(
                strategy="generated",
                generation=dict(seed=1, examples=2, max_attempts=3, shrink_steps=0),
            )
            payload.append(["generated-v1", 1, 2, 3, 0])
        a["contract"] = c
        art = _art(tmp_path, d)
        assert art.contract.mode == "pure"
        assert (
            semantic_contract_digest(art)
            == "v1:"
            + hashlib.sha256(
                json.dumps(payload, separators=(",", ":")).encode()
            ).hexdigest()
        )


def test_transition_contracts_cannot_run_as_scalar_checks(tmp_path):
    from maid_runner.core.semantic_expressions import prepare_semantic_contract
    from maid_runner.core.transition_contract import prepare_transition
    from maid_runner.core.semantic_execution import run_exhaustive_check
    from maid_runner.core.generated_evidence import run_generated_check

    a = _art(tmp_path, _data())
    with pytest.raises(ValueError):
        prepare_semantic_contract(a)
    for fn in (run_exhaustive_check, run_generated_check):
        with pytest.raises(ValueError):
            fn(tmp_path, "bank.py", prepare_transition(a), 2, 4096)


def test_owner_mutation_blocks_even_without_explicit_property_policy(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, _data())
    Path("bank.py").write_text(
        "def withdraw(account:dict,amount:int)->bool:\n account['owner']=10\n account['balance']-=amount\n return True"
    )
    Path("test_bank.py").write_text(
        "from bank import withdraw\ndef test_bank():assert withdraw({'balance':1},1)"
    )
    r = run_verify("manifests", tmp_path)
    assert any(
        x.obligation.property_id == "owner-fixed"
        and x.obligation.status in ("failed", "unsupported")
        for x in r.requirements
    )


def test_shape_rule_ids_are_reserved_without_reducing_authored_budget():
    d = _data()
    _contract(d)["requires"] = ["True"] * 28
    assert not validate_manifest_schema(d)
    for key in ("state-shape", "return-shape"):
        _contract(d)["preserves"][0]["id"] = key
        assert validate_manifest_schema(d)


def test_missing_final_preserves_old_reads_and_blocks_short_circuited_dependencies(
    tmp_path,
):
    from maid_runner.core.transition_contract import (
        prepare_transition,
        failed_transition_rules,
    )

    d = _data()
    _contract(d)["ensures"] += [
        dict(id="before", expression="old(account.currency)>0"),
        dict(id="after", expression="True or account.currency>0"),
    ]
    assert failed_transition_rules(
        prepare_transition(_art(tmp_path, d)), (2, 7, 1), (1,), (1, 7, None), True
    ) == ("after", "currency-fixed", "state-shape")


def test_missing_return_fails_return_shape_and_only_result_dependent_predicates(
    tmp_path,
):
    from maid_runner.core.transition_contract import (
        prepare_transition,
        failed_transition_rules,
    )

    assert failed_transition_rules(
        prepare_transition(_art(tmp_path, _data())), (2, 7, 1), (1,), (1, 7, 1), None
    ) == ("accepted", "return-shape")
