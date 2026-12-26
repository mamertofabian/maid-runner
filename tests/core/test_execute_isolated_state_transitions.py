"""Exercise real supervised fixtures and passive evidence checks."""

import sys
from dataclasses import replace
from pathlib import Path
import pytest
from .test_declare_state_transition_contracts import _art, _contract, _data

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)

_RECORD = """from dataclasses import dataclass
@dataclass
class Account:
    balance:int
    owner:int
    currency:int
"""
_GOOD = "account.balance -= amount\nreturn True"


def _setup(root, body=_GOOD, shape="dict", record=_RECORD, data=None):
    from maid_runner.core.transition_contract import prepare_transition

    if shape == "dict":
        record = ""
        for key in ("balance", "owner", "currency"):
            body = body.replace("account." + key, f"account['{key}']")
    name = "dict" if shape == "dict" else "Account"
    (root / "bank.py").write_text(
        record
        + f"\ndef withdraw(account:{name},amount:int)->bool:\n    "
        + body.replace("\n", "\n    ")
        + "\n"
    )
    return prepare_transition(_art(root, data or _data(shape)))


def _run(root, *args, timeout=6, limit=65536, **kw):
    from maid_runner.core.transition_execution import (
        run_transition_check,
        validate_transition_evidence,
    )

    plan = _setup(root, *args, **kw)
    e = run_transition_check(root, "bank.py", plan, timeout, limit)
    validate_transition_evidence(plan, e)
    return e


def _bad(e):
    return {p.property_id: p.violations for p in e.properties if p.violations}


def test_both_shapes_enumerate_exact_counts_and_filter_before_invocation(tmp_path):
    from maid_runner.core.transition_execution import (
        TransitionEvidence,
        TransitionProperty,
    )

    for shape in ("dict", "dataclass"):
        body = """assert 0<amount<=account.balance
seen=getattr(withdraw,'seen',[])
assert all(previous is not account for previous in seen)
withdraw.seen=seen+[account]
open('called','a').write('x')
"""
        e = _run(tmp_path, body + _GOOD, shape)
        assert (tmp_path / "called").read_text() == "x" * 24
        (tmp_path / "called").unlink()
        assert isinstance(e, TransitionEvidence) and all(
            isinstance(p, TransitionProperty) for p in e.properties
        )
        assert (
            e.file_path == "bank.py"
            and e.function_name == "withdraw"
            and e.contract_digest
            and e.source_digest
        )
        assert e.status == "satisfied" and e.complete and e.diagnostic is None
        assert (
            e.candidates,
            e.eligible,
            e.excluded,
            e.checked,
            e.passed,
            e.violating,
        ) == (80, 24, 56, 24, 24, 0)


def test_exact_withdrawal_reaches_zero_and_excluded_amounts_never_execute(tmp_path):
    from maid_runner.core.transition_execution import (
        run_transition_case,
        TransitionObservation,
    )

    for shape in ("dict", "dataclass"):
        plan = _setup(tmp_path, "open('calls','a').write('x')\n" + _GOOD, shape)
        w = run_transition_case(tmp_path, "bank.py", plan, (2, 7, 2), (2,), 5, 65536)
        assert (
            isinstance(w, TransitionObservation)
            and w.initial == (2, 7, 2)
            and w.final == (0, 7, 2)
        )
        assert (
            w.arguments == (2,)
            and w.result is True
            and not w.failed_ids
            and w.reason == "satisfied"
        )
        for n in (0, 3):
            with pytest.raises(ValueError):
                run_transition_case(
                    tmp_path, "bank.py", plan, (2, 7, 2), (n,), 5, 65536
                )
    assert (tmp_path / "calls").read_text() == "xx"


def test_independent_return_and_debit_rules_identify_only_the_fault(tmp_path):
    assert _bad(_run(tmp_path, _GOOD.replace("True", "False"))) == {"accepted": 24}
    assert _bad(_run(tmp_path, "return True")) == {"debit": 24}


def test_owner_mutation_and_currency_deletion_name_the_affected_rule(tmp_path):
    for shape in ("dict", "dataclass"):
        assert _bad(_run(tmp_path, "account.owner+=1\n" + _GOOD, shape)) == {
            "owner-fixed": 24
        }
        assert _bad(_run(tmp_path, "del account.currency\n" + _GOOD, shape)) == {
            "currency-fixed": 24,
            "state-shape": 24,
        }


def test_multiple_failed_rules_count_one_violating_tuple(tmp_path):
    e = _run(tmp_path, "return False")
    assert (
        e.violating == 24 and not e.passed and _bad(e) == {"accepted": 24, "debit": 24}
    )


def test_reverse_case_order_and_repeat_calls_do_not_share_state(tmp_path):
    from maid_runner.core.transition_execution import run_transition_case

    for shape in ("dict", "dataclass"):
        plan = _setup(tmp_path, shape=shape)

        def observe(n):
            return run_transition_case(
                tmp_path, "bank.py", plan, (3, 7, 1), (n,), 5, 65536
            )

        a, b = observe(1), observe(3)
        assert (
            (b, a) == (observe(3), observe(1)) and a.final[0] == 2 and b.final[0] == 0
        )


def test_unsafe_runtime_shapes_are_rejected_without_side_effects(tmp_path):
    for shape, field in [
        ("dict", "account['unexpected']"),
        ("dataclass", "account.unexpected"),
    ]:
        e = _run(tmp_path, field + "='CANARY'\n" + _GOOD, shape)
        assert e.status == "unsupported" and "CANARY" not in repr(e)
    hook = "open('called','a').write('x')"
    for extra in [
        f"    @property\n    def __dict__(self): {hook}; return {{}}",
        f"    @property\n    def __weakref__(self): {hook}",
        f"    def __post_init__(self): {hook}",
        f"    def __getattribute__(self,k): {hook}; return object.__getattribute__(self,k)",
        f"    def __new__(cls): {hook}",
        f"    @property\n    def unrelated(self): {hook}",
    ]:
        e = _run(tmp_path, _GOOD, "dataclass", _RECORD + extra + "\n")
        assert e.status == "unsupported" and not e.checked
        assert not (tmp_path / "called").exists()

    for name in ("__dataclass_fields__", "__dataclass_params__"):
        record = (
            _RECORD
            + f"""
class Probe:
    def __get__(self, obj, owner):
        {hook}
        raise AssertionError
Account.{name}=Probe()
"""
        )
        assert _run(tmp_path, _GOOD, "dataclass", record).status == "unsupported"
        assert not (tmp_path / "called").exists()

    from maid_runner.core.transition_execution import run_transition_check

    plan = _setup(tmp_path)
    path = tmp_path / "bank.py"
    source = path.read_text()
    # Before 3.14 the future import is needed to defer evaluation.
    preamble = (
        "from __future__ import annotations\n" if sys.version_info < (3, 14) else ""
    )
    path.write_text(
        preamble
        + source.replace(
            "account:dict", "account:(open('annotation','w').close() or dict)"
        )
    )
    assert (
        run_transition_check(tmp_path, "bank.py", plan, 6, 65536).status == "satisfied"
    )
    assert not (tmp_path / "annotation").exists()

    # A replacement public signature cannot authorize a different calling convention.
    path.write_text(
        source.replace("amount:int", "amount:int=1")
        + """
import inspect
withdraw.__signature__=inspect.signature(lambda account,amount:None)
"""
    )
    assert (
        run_transition_check(tmp_path, "bank.py", plan, 6, 65536).status
        == "unsupported"
    )


def test_invalid_prestate_and_empty_domains_never_satisfy(tmp_path):
    d = _data()
    _contract(d)["requires"] = ["False"]
    e = _run(tmp_path, data=d)
    assert e.status == "inconclusive" and e.excluded == 80 and e.checked == 0
    assert (
        _run(
            tmp_path, _GOOD, "dataclass", _RECORD.replace("owner:int", "other:int")
        ).status
        == "unsupported"
    )


def test_exceptions_wrong_scalar_types_and_overflow_are_distinguished(tmp_path):
    e = _run(tmp_path, "raise ValueError('CANARY')")
    assert e.status == "failed" and len(_bad(e)) == 6 and "CANARY" not in repr(e)
    assert _bad(_run(tmp_path, _GOOD.replace("True", "1"))) == {
        "return-shape": 24,
        "accepted": 24,
    }
    assert _bad(_run(tmp_path, "account.owner=True\n" + _GOOD)) == {
        "state-shape": 24,
        "owner-fixed": 24,
    }
    d = _data()
    _contract(d)["requires"] = ["account.balance + 9223372036854775807 > 0"]
    assert _run(tmp_path, data=d).status == "inconclusive"


def test_timeout_output_and_protocol_failures_leave_no_green_evidence(tmp_path):
    for body, reason in [
        ("while True: pass", "timeout"),
        ("print('x'*1000000)\n" + _GOOD, "output-limit"),
        ("import os;os._exit(1)", None),
    ]:
        # Only the endless loop may run out of time, also on a busy machine.
        e = _run(tmp_path, body, timeout=1 if reason == "timeout" else 6, limit=1024)
        assert not e.complete and e.status == "inconclusive" and e.diagnostic
        if reason:
            assert e.diagnostic == reason


def test_passive_validator_rejects_bad_snapshots_counts_and_witness_order(tmp_path):
    from maid_runner.core.transition_execution import validate_transition_evidence

    plan = _setup(tmp_path, "return False")
    e = _run(tmp_path, "return False")
    p = e.properties[0]
    w = p.first_failure
    assert w.initial == (1, 7, 1)
    for bad in [
        replace(e, checked=True),
        replace(e, passed=1),
        replace(e, properties=e.properties[::-1]),
        replace(e, contract_digest="bad"),
        replace(e, violating=23),
    ]:
        with pytest.raises(ValueError):
            validate_transition_evidence(plan, bad)
    for fake in [
        replace(w, final=(True, 7, 1)),
        replace(w, initial=(2, 7, 1), final=(2, 7, 1)),
        replace(w, failed_ids=("accepted",)),
        replace(w, arguments=(0,)),
    ]:
        with pytest.raises(ValueError):
            validate_transition_evidence(
                plan,
                replace(
                    e, properties=(replace(p, first_failure=fake), *e.properties[1:])
                ),
            )

    d = _data()
    _contract(d)["ensures"].append(
        dict(id="bounded", expression="account.balance + 1 > 0")
    )
    plan = _setup(tmp_path, "return False", data=d)
    e = _run(tmp_path, "return False", data=d)
    p = e.properties[0]
    forged = replace(p.first_failure, final=(2**63 - 1, 7, 1))
    with pytest.raises(ValueError):
        validate_transition_evidence(
            plan,
            replace(
                e, properties=(replace(p, first_failure=forged), *e.properties[1:])
            ),
        )


def test_single_case_revalidates_initial_inputs_and_calls_once(tmp_path):
    from maid_runner.core.transition_execution import run_transition_case

    plan = _setup(tmp_path, "open('called','a').write('x')\n" + _GOOD)
    for initial in [(True, 7, 1), (4, 7, 1), (1, 7)]:
        with pytest.raises(ValueError):
            run_transition_case(tmp_path, "bank.py", plan, initial, (1,), 5, 65536)
    run_transition_case(tmp_path, "bank.py", plan, (1, 7, 1), (1,), 5, 65536)
    assert (tmp_path / "called").read_text() == "x"


def test_deleting_requires_only_field_blocks_both_fixture_shapes(tmp_path):
    for shape in ("dict", "dataclass"):
        d = _data(shape)
        _contract(d)["preserves"].pop()
        _contract(d)["requires"].append("account.currency>0")
        assert _bad(
            _run(tmp_path, "del account.currency\n" + _GOOD, shape, data=d)
        ) == {"state-shape": 24}


def test_missing_currency_and_wrong_debit_survive_passive_validation_together(tmp_path):
    e = _run(tmp_path, "del account.currency\nreturn True")
    assert _bad(e) == {"state-shape": 24, "currency-fixed": 24, "debit": 24}
    assert e.violating == 24 and all(
        p.first_failure.final == (1, 7, None) for p in e.properties if p.violations
    )
    assert {p.property_id: p.affected_fields for p in e.properties if p.violations} == {
        "currency-fixed": ("account.currency",),
        "debit": ("account.balance",),
        "state-shape": ("account.currency",),
    }
    both = _run(tmp_path, "del account.currency\ndel account.owner\n" + _GOOD)
    shape = next(p for p in both.properties if p.property_id == "state-shape")
    assert shape.affected_fields == ("account.owner", "account.currency")
