"""Declarative TypeScript state binding without requiring a compiler."""

from dataclasses import replace
import itertools
import pytest
import yaml

from maid_runner.core.manifest import (
    load_manifest,
    save_manifest,
    validate_manifest_schema,
)
from maid_runner.core.plan_lock import (
    compute_manifest_contract_hash,
    manifest_hash_matches,
)
from maid_runner.core.semantic_backend import resolve_semantic_backend
from maid_runner.core.semantic_contract import semantic_contract_digest
from maid_runner.core.transition_contract import (
    accepts_transition_inputs,
    failed_transition_rules,
    prepare_transition,
)
from maid_runner.core.verification_requirements import resolve_verification_requirements

TS = "src/bank.ts"
TEST = "tests/bank.test.ts"
M = "manifests/bank.manifest.yaml"
MAX = 2**53 - 1
RULES = {"debit", "accepted", "owner-fixed", "return-shape", "state-shape"}


def _data():
    state = dict(
        parameter="account",
        shape="object",
        fields=[
            dict(name="balance", type="number", min=0, max=3),
            dict(name="owner", type="number", min=7, max=8),
        ],
    )
    contract = dict(
        mode="transition",
        state=state,
        domains=dict(amount=dict(min=0, max=4)),
        requires=["amount > 0 and amount <= account.balance"],
        ensures=[
            dict(id="accepted", expression="result == True"),
            dict(
                id="debit",
                expression="account.balance == old(account.balance) - amount",
            ),
        ],
        preserves=[dict(id="owner-fixed", path="account.owner")],
    )
    art = dict(
        kind="function",
        name="withdraw",
        args=[dict(name="account", type="Account"), dict(name="amount", type="number")],
        returns="boolean",
        contract=contract,
    )
    return dict(
        schema="2",
        goal="Withdraw from one account",
        type="feature",
        files=dict(create=[dict(path=TS, artifacts=[art])], read=[TEST]),
        validate=["npx vitest run " + TEST],
    )


def _artifact(data):
    return data["files"]["create"][0]["artifacts"][0]


def _write(root, data):
    path = root / M
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def _load(root, data):
    return load_manifest(_write(root, data)).files_create[0].artifacts[0]


def _rows(m):
    return {
        r.obligation.property_id: r.obligation
        for r in resolve_verification_requirements(
            replace(m, source_path=M), ("tests",), None, (), True
        )
        if r.obligation.property_id
    }


def test_withdrawal_round_trip_has_forty_candidates_and_five_rule_ids(tmp_path):
    data = _data()
    assert not validate_manifest_schema(data)
    from maid_runner.core.typescript_contract import prepare_typescript_transition

    m = load_manifest(_write(tmp_path, data))
    save_manifest(m, tmp_path / "copy.yaml")
    assert load_manifest(tmp_path / "copy.yaml").files_create == m.files_create
    plan = prepare_typescript_transition(TS, m.files_create[0].artifacts[0])
    assert (
        plan.slot_names == ("account.balance", "account.owner", "amount")
        and plan.candidate_count == 40
    )
    assert (
        sum(
            accepts_transition_inputs(plan, (b, o), (a,))
            for b, o, a in itertools.product(range(4), [7, 8], range(5))
        )
        == 12
    )
    rows = _rows(m)
    assert (
        set(rows) == RULES
        and len({r.obligation_id for r in rows.values() if r.required}) == 5
    )


def test_native_fields_and_nonleading_state_preserve_slot_order(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_transition

    d = _data()
    a = _artifact(d)
    a["args"].reverse()
    a["args"].append(dict(name="audit", type="boolean"))
    c = a["contract"]
    c["state"]["fields"].append(dict(name="active", type="boolean"))
    c["requires"].append("account.active == audit")
    p = prepare_typescript_transition(TS, _load(tmp_path, d))
    assert (
        p.slot_names
        == ("amount", "account.balance", "account.owner", "account.active", "audit")
        and p.candidate_count == 160
    )
    assert (
        failed_transition_rules(p, (3, 7, True), (2, True), (1, 7, False), True) == ()
    )
    assert failed_transition_rules(p, (3, 7, True), (2, True), (1, 8, True), False) == (
        "accepted",
        "owner-fixed",
    )
    for initial in [(3, 7, 1), (True, 7, True)]:
        with pytest.raises(ValueError):
            accepts_transition_inputs(p, initial, (2, True))


def test_safe_limits_old_paths_and_short_circuits_are_checked(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_transition

    d = _data()
    c = _artifact(d)["contract"]
    c["ensures"].append(dict(id="read", expression="True or account.balance == 1"))
    p = prepare_typescript_transition(TS, _load(tmp_path, d))
    assert failed_transition_rules(p, (3, 7), (1,), (None, 7), True) == (
        "debit",
        "read",
        "state-shape",
    )
    assert failed_transition_rules(p, (3, 7), (1,), (MAX, 7), True) == ("debit",)
    assert "state-shape" in failed_transition_rules(p, (3, 7), (1,), (MAX + 1, 7), True)
    c["ensures"][-1]["expression"] = f"old(account.balance) + {MAX} > 0"
    p = prepare_typescript_transition(TS, _load(tmp_path, d))
    with pytest.raises(OverflowError):
        failed_transition_rules(p, (3, 7), (1,), (2, 7), True)
    c["requires"] = [f"account.balance + {MAX} > 0"]
    p = prepare_typescript_transition(TS, _load(tmp_path, d))
    with pytest.raises(OverflowError):
        accepts_transition_inputs(p, (3, 7), (1,))
    c["requires"] = []
    for expression in (
        "old(account.missing) > 0",
        "account.balance > 9007199254740992",
        "old(amount) == 1",
        "account.balance.x == 0",
    ):
        c["ensures"][-1]["expression"] = expression
        assert validate_manifest_schema(d)
    c["ensures"].pop()
    c["requires"] = ["old(account.balance) >= 0"]
    assert validate_manifest_schema(d)
    c["requires"] = []
    _artifact(d)["returns"] = "number"
    c["ensures"][0]["expression"] = f"result == {MAX}"
    p = prepare_typescript_transition(TS, _load(tmp_path, d))
    assert failed_transition_rules(p, (3, 7), (1,), (2, 7), MAX) == ()
    for invalid in (MAX + 1, True):
        assert failed_transition_rules(p, (3, 7), (1,), (2, 7), invalid) == (
            "accepted",
            "return-shape",
        )


def test_combined_product_is_capped_before_requires(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_transition

    d = _data()
    c = _artifact(d)["contract"]
    c["requires"] = ["False"]
    c["domains"]["amount"]["max"] = 8191
    assert (
        prepare_typescript_transition(TS, _load(tmp_path, d)).candidate_count == 65536
    )
    c["state"]["fields"].append(dict(name="flag", type="boolean"))
    assert validate_manifest_schema(d)
    c["state"]["fields"].pop()
    c["state"]["fields"][0]["max"] = 0
    c["state"]["fields"][1]["max"] = 7
    c["domains"]["amount"]["max"] = 65536
    assert validate_manifest_schema(d)


def test_unsupported_shapes_paths_and_mixed_languages_are_rejected(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_transition

    art = _load(tmp_path, _data())
    for path in (
        "x.py",
        "x.js",
        "x.svelte.ts",
        "x.d.ts",
        "tests/x.test.ts",
        "../x.ts",
        "/x.ts",
        "x.ts/",
    ):
        with pytest.raises(ValueError):
            prepare_typescript_transition(path, art)
        d = _data()
        d["files"]["create"][0]["path"] = path
        assert validate_manifest_schema(d)
    for name in ("default", "arguments", "eval", "const", "enum"):
        d = _data()
        _artifact(d)["name"] = name
        assert validate_manifest_schema(d)
        with pytest.raises(ValueError):
            prepare_typescript_transition(TS, replace(art, name=name))
        d = yaml.safe_load(yaml.safe_dump(_data()).replace("account", name))
        assert validate_manifest_schema(d)
        with pytest.raises(ValueError):
            prepare_typescript_transition(
                TS,
                replace(
                    art,
                    args=(art.args[0], replace(art.args[1], name=name)),
                    contract=replace(
                        art.contract,
                        domains=(replace(art.contract.domains[0], parameter=name),),
                        requires=(),
                        ensures=art.contract.ensures[:1],
                    ),
                ),
            )
    for root in ("constructor", "prototype", "__proto__", "default"):
        assert validate_manifest_schema(
            yaml.safe_load(yaml.safe_dump(_data()).replace("account", root))
        )
    for name in ("type", "namespace"):
        d = _data()
        _artifact(d)["args"][0]["type"] = name
        assert not validate_manifest_schema(d)
    for alias in (
        "const",
        "function",
        "enum",
        "default",
        "number",
        "boolean",
        "object",
        "any",
        "never",
        "unknown",
        "dict",
        "Account[]",
        "A.B",
    ):
        d = _data()
        _artifact(d)["args"][0]["type"] = alias
        assert validate_manifest_schema(d)
    for patch in (
        dict(name="owner"),
        dict(name="__proto__"),
        dict(name="prototype"),
        dict(name="constructor"),
        dict(type="int"),
        dict(type="boolean"),
        dict(type="Account"),
        dict(min=True),
        dict(min=-MAX - 1),
        dict(max=MAX + 1),
        dict(min=4),
    ):
        d = _data()
        _artifact(d)["contract"]["state"]["fields"][0].update(patch)
        assert validate_manifest_schema(d)
    for patch in (
        dict(
            strategy="generated",
            generation=dict(seed=1, examples=1, max_attempts=1, shrink_steps=0),
        ),
        dict(counterexample_inputs=1),
        dict(preserves=[dict(id="return-shape", path="account.owner")]),
        dict(preserves=[dict(id="debit", path="account.owner")]),
        dict(preserves=[dict(id="keep", path="account.unknown")]),
    ):
        d = _data()
        _artifact(d)["contract"].update(patch)
        assert validate_manifest_schema(d)
    for missing in (True, False):
        d = _data()
        a = _artifact(d)
        if missing:
            a["contract"]["state"]["parameter"] = "other"
        else:
            a["args"].append(dict(name="second", type="Account"))
        assert validate_manifest_schema(d)
    for shape in ("dict", "dataclass"):
        c = art.contract
        with pytest.raises(ValueError):
            prepare_typescript_transition(
                TS,
                replace(art, contract=replace(c, state=replace(c.state, shape=shape))),
            )
    with pytest.raises(ValueError):
        prepare_transition(art)
    assert resolve_semantic_backend("bank.py", art, "property") is None


def test_contract_and_lock_drift_preserve_unrelated_identities(tmp_path):
    path = _write(tmp_path, _data())
    base = load_manifest(path)
    digest = semantic_contract_digest(base.files_create[0].artifacts[0])
    locked = compute_manifest_contract_hash(path)
    for mode in (
        "bounds",
        "order",
        "path",
        "requires",
        "ensures",
        "permission",
        "alias",
        "field",
    ):
        d = _data()
        a = _artifact(d)
        c = a["contract"]
        fields = c["state"]["fields"]
        if mode == "bounds":
            fields[0]["max"] = 5
        elif mode == "order":
            fields.reverse()
        elif mode == "path":
            c["preserves"][0]["path"] = "account.balance"
        elif mode == "requires":
            c["requires"] = ["amount == 1"]
        elif mode == "ensures":
            c["ensures"][0]["expression"] = "result == False"
        elif mode == "permission":
            c["counterexample_inputs"] = True
        elif mode == "alias":
            a["args"][0]["type"] = "Wallet"
        else:
            fields.append(dict(name="flag", type="boolean"))
        m = load_manifest(_write(tmp_path, d))
        assert not manifest_hash_matches(locked, path)
        assert semantic_contract_digest(m.files_create[0].artifacts[0]) != digest
        assert _rows(base)["debit"].obligation_id == _rows(m)["debit"].obligation_id


def test_declaration_alone_cannot_satisfy_a_required_transition(tmp_path):
    from maid_runner.core.typescript_contract import prepare_typescript_contract

    m = load_manifest(_write(tmp_path, _data()))
    art = m.files_create[0].artifacts[0]
    with pytest.raises(ValueError):
        prepare_typescript_contract(TS, art)
    rows = _rows(m)
    assert set(rows) == RULES and all(
        r.required and r.status in ("unsupported", "pending") for r in rows.values()
    )
    for kind in ("runtime", "knockout"):
        assert resolve_semantic_backend(TS, art, kind) is None
