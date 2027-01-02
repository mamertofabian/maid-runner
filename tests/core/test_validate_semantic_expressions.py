"""Strict bounded expression behavior through public preparation and evaluation."""

from dataclasses import replace
from pathlib import Path
import pytest
import yaml


def _art(expr="result >= a", require=(), bounds=((0, 255), (0, 255)), ret="int"):
    from maid_runner.core.types import (
        ArgSpec,
        ArtifactKind,
        ArtifactSpec,
        SemanticContract,
        Postcondition,
        IntegerDomain,
    )

    args = tuple(
        ArgSpec(chr(97 + i), "bool" if b is None else "int")
        for i, b in enumerate(bounds)
    )
    ints = tuple(
        IntegerDomain(arg.name, *b) for arg, b in zip(args, bounds) if b is not None
    )
    return ArtifactSpec(
        ArtifactKind.FUNCTION,
        "target",
        args=args,
        returns=ret,
        contract=SemanticContract(ints, require, (Postcondition("check", expr),)),
    )


def _plan(*args, **kwargs):
    from maid_runner.core.semantic_expressions import prepare_semantic_contract

    return prepare_semantic_contract(_art(*args, **kwargs))


def test_maximum_accepts_the_exact_product_cap_and_rejects_one_more():
    from maid_runner.core.semantic_expressions import (
        PreparedSemanticContract,
        prepare_semantic_contract,
    )

    a = _art()
    plan = prepare_semantic_contract(a)
    assert (
        isinstance(plan, PreparedSemanticContract)
        and plan.artifact == a
        and plan.candidate_count == 65536
    )
    with pytest.raises(ValueError):
        _plan(require=("False",), bounds=((0, 65536),))


def test_boolean_domains_and_nullary_functions_have_exact_cardinality():
    assert _plan("result == a", bounds=(None, None), ret="bool").candidate_count == 4
    assert _plan("result > 0", bounds=()).candidate_count == 1
    assert _plan("True", bounds=(None,) * 16).candidate_count == 65536
    with pytest.raises(ValueError):
        _plan("True", bounds=((0, 0),) * 17)


def test_unknown_names_and_result_in_requires_are_invalid():
    for name in ("unknown", "result", "len", "á", "ａ"):
        with pytest.raises(ValueError):
            _plan(require=(name + " > 0",))
    with pytest.raises(ValueError):
        _plan("result == missing")


def test_calls_imports_attributes_and_hidden_forbidden_nodes_are_rejected_passively(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    for expr in (
        "open('executed','w')",
        "a.__class__",
        "import os",
        "[i for i in a]",
        "a[0]",
        "False and abs(a)",
        "True or __import__('os')",
        "result == 2**4",
        "result == 2/2",
        "a == 'x'",
        "a==0xff",
        "a==1_0",
        "a==0 # ignore",
    ):
        with pytest.raises(ValueError):
            _plan(expr)
    assert not Path("executed").exists()


def test_arithmetic_comparisons_and_short_circuiting_are_typed():
    from maid_runner.core.semantic_expressions import (
        accepts_semantic_inputs,
        failed_postconditions,
    )

    plan = _plan("not (result != +a * (b - 1) + -2)", ("0 <= a < b <= 255",))
    assert accepts_semantic_inputs(plan, (2, 4))
    assert not accepts_semantic_inputs(plan, (4, 4))
    both = _plan(require=("a > 0", "b < 5"))
    assert not accepts_semantic_inputs(both, (0, 2))
    assert not accepts_semantic_inputs(both, (1, 6))
    assert accepts_semantic_inputs(both, (1, 4))
    assert failed_postconditions(plan, (2, 4), 4) == ()
    assert failed_postconditions(plan, (2, 4), 5) == ("check",)
    assert (
        failed_postconditions(_plan("True or (a + 9223372036854775807 > 0)"), (2, 1), 0)
        == ()
    )


def test_booleans_and_integers_are_never_interchangeable():
    from maid_runner.core.semantic_expressions import (
        accepts_semantic_inputs,
        failed_postconditions,
    )

    for expr in (
        "a",
        "not a",
        "a and True",
        "True == 1",
        "True < False",
        "result == True + 2",
    ):
        with pytest.raises(ValueError):
            _plan(expr)
    with pytest.raises(ValueError):
        accepts_semantic_inputs(_plan(), (True, 0))
    with pytest.raises(ValueError):
        failed_postconditions(_plan(), (1, 0), True)
    with pytest.raises(ValueError):
        failed_postconditions(_plan("result", ret="bool"), (1, 0), 1)


def test_predicate_counts_sizes_depth_and_nodes_stop_at_limits():
    assert _plan("True" + " " * 1020, require=("True",) * 31)
    with pytest.raises(ValueError):
        _plan("True" + " " * 1021)
    with pytest.raises(ValueError):
        _plan(require=("True",) * 32)
    assert _plan("(" * 16 + "True" + ")" * 16)
    with pytest.raises(ValueError):
        _plan("(" * 17 + "True" + ")" * 17)
    assert _plan("not " * 15 + "True")
    with pytest.raises(ValueError):
        _plan("not " * 16 + "True")
    assert _plan(" or ".join(["True"] * 127))
    with pytest.raises(ValueError):
        _plan(" or ".join(["True"] * 128))


def test_signed_boundaries_and_intermediate_overflow_are_checked():
    from maid_runner.core.semantic_expressions import failed_postconditions

    low = -(2**63)
    assert not failed_postconditions(
        _plan("result == -9223372036854775808"), (0, 0), low
    )
    for expr in ("a == 9223372036854775808", "a == -9223372036854775809"):
        with pytest.raises(ValueError):
            _plan(expr)
    with pytest.raises(ValueError):
        _plan(bounds=((low - 1, low),))
    for expr in (
        "a + 9223372036854775807 > 0",
        "a * 9223372036854775807 > 0",
        "-9223372036854775808 - a < 0",
        "-result > 0",
    ):
        with pytest.raises(OverflowError):
            failed_postconditions(_plan(expr), (2, 0), low)


def test_binding_rejects_bad_arity_types_and_ineligible_arguments():
    from maid_runner.core.semantic_expressions import (
        accepts_semantic_inputs,
        failed_postconditions,
    )

    plan = _plan(require=("a < b",))
    for values in ((), (1,), (1, 2, 3), (1, -1), (0, 256), (1, 2.0)):
        with pytest.raises(ValueError):
            accepts_semantic_inputs(plan, values)
    with pytest.raises(ValueError):
        failed_postconditions(plan, (3, 2), 3)


def test_all_violated_ids_are_stable_across_repeated_bindings():
    from maid_runner.core.types import Postcondition
    from maid_runner.core.semantic_expressions import (
        prepare_semantic_contract,
        failed_postconditions,
    )

    a = _art()
    c = replace(
        a.contract,
        ensures=(Postcondition("z", "result >= b"), Postcondition("a", "result >= a")),
    )
    plan = prepare_semantic_contract(replace(a, contract=c))
    assert failed_postconditions(plan, (42, 10), 0) == ("a", "z")
    assert failed_postconditions(plan, (0, 1), 0) == ("z",)
    assert failed_postconditions(plan, (42, 10), 42) == ()


def test_raw_load_and_save_fail_before_target_import_or_write(tmp_path, monkeypatch):
    from maid_runner.core.manifest import (
        validate_manifest_schema,
        load_manifest,
        save_manifest,
        ManifestSchemaError,
    )
    from maid_runner.core.types import Manifest, FileSpec

    monkeypatch.chdir(tmp_path)
    Path("target.py").write_text("open('imported','w').close()")
    source = "True or SECRET()"
    a = dict(
        kind="function",
        name="target",
        args=[],
        returns="int",
        contract=dict(ensures=[dict(id="check", expression=source)]),
    )
    raw = dict(
        schema="2",
        type="feature",
        goal="test",
        files=dict(edit=[dict(path="target.py", artifacts=[a])]),
        validate=["echo ok"],
    )
    p = Path("demo.manifest.yaml")
    p.write_text(yaml.safe_dump(raw))
    before = p.read_bytes()
    errors = validate_manifest_schema(raw)
    assert errors and "check" in str(errors) and "SECRET" not in str(errors)
    with pytest.raises(ManifestSchemaError):
        load_manifest(p)
    with pytest.raises(ValueError):
        save_manifest(
            Manifest(
                "demo",
                str(p),
                "test",
                (("echo", "ok"),),
                files_create=(FileSpec("target.py", (_art(source, bounds=()),)),),
            ),
            p,
        )
    assert p.read_bytes() == before and not Path("imported").exists()


def test_oversized_integer_results_are_rejected_before_predicate_evaluation():
    from maid_runner.core.semantic_expressions import failed_postconditions

    for n in (2**63, -(2**63) - 1, 2**100000):
        with pytest.raises(ValueError, match="result-out-of-range"):
            failed_postconditions(_plan("a + 9223372036854775807 > 0"), (1, 1), n)


def test_scientific_notation_cannot_alias_signed_minimum():
    for expression in (
        "-9223372036854775807e0 == -9223372036854775808",
        "-9223372036854775808E+0 == a",
        "1e0 == 1",
    ):
        with pytest.raises(ValueError):
            _plan(expression)
