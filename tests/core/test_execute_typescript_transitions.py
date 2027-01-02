"""Live execution of compiler-checked mutable records in fresh Node realms."""

from dataclasses import replace
import os
import shutil
import pytest
from tests.core.test_declare_typescript_transitions import (
    _data,
    _artifact,
    TS,
    MAX,
    RULES,
)
from tests.core.test_resolve_typescript_transition_programs import (
    LIVE,
    _source,
    _project,
    GOOD,
    DEBIT,
    _numeric,
)

pytestmark = LIVE


def _run(root, p, body=None, timeout=30):
    from maid_runner.core.typescript_transition_evidence import (
        run_typescript_transition_check,
        validate_typescript_transition_evidence,
    )

    if body:
        (root / TS).write_text(_source(body))
    e = run_typescript_transition_check(root, TS, p, timeout, 65536)
    validate_typescript_transition_evidence(p, e)
    return e


def _fail(e):
    assert e.complete and e.status == "failed" and e.violating == 12 and e.checked == 12
    assert all(prop.first_failure is None for prop in e.properties)
    return {r.property_id: r.violations for r in e.properties if r.violations}


def test_withdrawal_filters_40_candidates_and_checks_12_distinct_cases(tmp_path):
    from maid_runner.core.typescript_transition_evidence import (
        TypeScriptTransitionEvidence,
    )

    p = _project(tmp_path)
    e = _run(tmp_path, p)
    assert type(e) is TypeScriptTransitionEvidence and e.status == "satisfied"
    assert (e.candidates, e.eligible, e.excluded, e.checked, e.passed, e.violating) == (
        40,
        12,
        28,
        12,
        12,
        0,
    )
    assert (
        e.backend_version == "typescript-transition-v1"
        and e.compiler_version
        and e.runtime_version
    )
    assert (
        e.emit_digest
        and e.execution_digest
        and dict(e.input_digests)[TS] == e.source_digest
    )
    assert [r.property_id for r in e.properties] == sorted(RULES)
    assert _fail(_run(tmp_path, p, "return true;")) == {"debit": 12}
    assert _fail(_run(tmp_path, p, DEBIT + "account.owner = 9;return false;")) == {
        "accepted": 12,
        "owner-fixed": 12,
    }

    from maid_runner.core.typescript_transition_evidence import (
        run_typescript_transition_check,
    )

    (tmp_path / TS).write_text(_source())
    (tmp_path / "src").rename(tmp_path / "@lookup")
    config = tmp_path / "tsconfig.json"
    config.write_text(config.read_text().replace("src/", "@lookup/"))
    assert (
        run_typescript_transition_check(
            tmp_path, "@lookup/bank.ts", p, 30, 65536
        ).passed
        == 12
    )


def test_fresh_realm_and_original_identity_survive_rebinding(tmp_path):
    p = _project(tmp_path)
    e = _run(
        tmp_path,
        p,
        "account = {balance: account.balance-amount, owner: account.owner}; return true;",
    )
    assert _fail(e) == {"debit": 12}
    e = _run(
        tmp_path, p, DEBIT + "if (account.owner===7) account.owner = 0;return true;"
    )
    assert e.violating == 6 and e.passed == 6 and e.checked == 12
    assert _run(tmp_path, p, GOOD).passed == 12
    e = _run(
        tmp_path,
        p,
        DEBIT
        + "if (amount === 1) Object.defineProperty(account,'stuck',{value:1}); return true;",
    )
    assert e.passed == e.violating == 6 and {
        r.property_id: r.violations for r in e.properties if r.violations
    } == {"state-shape": 6}


def test_invalid_fields_and_returns_preserve_independent_rule_counts(tmp_path):
    p = _project(tmp_path)
    for change in (
        "Reflect.deleteProperty(account,'balance');",
        "Object.defineProperty(account,'balance',{value:null});",
        "account.balance = -0;",
        "Object.defineProperty(account,'balance',{writable:false});",
        "account.balance = 1/0;",
    ):
        assert _fail(_run(tmp_path, p, DEBIT + change + "return false;")) == {
            "debit": 12,
            "state-shape": 12,
            "accepted": 12,
        }
    assert _fail(_run(tmp_path, p, "throw new Error('PRIVATE');")) == dict.fromkeys(
        RULES, 12
    )


def test_extra_keys_and_prototype_drift_fail_shape_without_losing_scalars(tmp_path):
    p = _project(tmp_path)
    for change in (
        "Object.setPrototypeOf(account,null);",
        "Object.defineProperty(account,'other',{value:0,enumerable:true});",
    ):
        assert _fail(_run(tmp_path, p, DEBIT + change + "return true;")) == {
            "state-shape": 12
        }


def test_getters_are_never_invoked_or_serialized(tmp_path):
    p = _project(tmp_path)
    body = (
        DEBIT
        + "Object.defineProperty(account,'owner',{get(){throw new Error('PRIVATE')}}); return true;"
    )
    e = _run(tmp_path, p, body)
    assert _fail(e) == {"state-shape": 12, "owner-fixed": 12} and "PRIVATE" not in str(
        e
    )
    assert next(
        r for r in e.properties if r.property_id == "state-shape"
    ).affected_fields == ("account.owner",)


def _peer(root, mp, change):
    node = shutil.which("node")
    exe = root / "node"
    exe.write_text(
        "#!/bin/sh\n"
        + f'"{node}" "$@" || exit $?\ncase "$*" in *ts_semantic_worker.cjs*) exec "{node}" peer.cjs "$@";; esac\n'
    )
    exe.chmod(0o755)
    (root / "peer.cjs").write_text(
        """const fs=require('node:fs'),output=process.argv.at(-1);
const p=JSON.parse(fs.readFileSync(output));"""
        + change
        + ";fs.writeFileSync(output,JSON.stringify(p))"
    )
    mp.setenv("PATH", str(root) + os.pathsep + os.environ["PATH"])


def test_invalid_scalar_markers_are_distinct_from_broken_protocol(tmp_path):
    p = _project(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        _peer(tmp_path, mp, "")
        assert _run(tmp_path, p).passed == 12
        peer = tmp_path / "peer.cjs"
        original = peer.read_text()
        for change in (
            "p.rows.reverse()",
            "p.rows[0][0]=false",
            "p.rows.pop()",
            "p.nonce='other'",
            "p.rows[0][1]=['i','-0']",
            "p.rows[0][1][0][0]=['i','9007199254740992']",
            "p.rows[0][1][0][1]=['b',1]",
            "p.rows[0]=p.rows[1]",
            "p.version=1",
            "p.extra=1",
        ):
            peer.write_text(
                original.replace(
                    ";fs.writeFileSync", ";" + change + ";fs.writeFileSync"
                )
            )
            e = _run(tmp_path, p)
            assert not e.complete and e.status == "inconclusive" and not e.checked

    # Exercise the real worker with altered input bytes and intact case IDs.
    node = shutil.which("node")
    (tmp_path / "rewrite.cjs").write_text(
        """
const fs=require('node:fs'), input=process.argv.at(-2);
const p=JSON.parse(fs.readFileSync(input));
for(const [,args] of p.rows) args.at(-1)[1]=String(Number(args.at(-1)[1])+1);
fs.writeFileSync(input,JSON.stringify(p));
"""
    )
    exe = tmp_path / "node"
    exe.write_text(
        f'#!/bin/sh\ncase "$*" in *ts_semantic_worker.cjs*) "{node}" rewrite.cjs "$@" || exit $?;; esac\nexec "{node}" "$@"\n'
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
        e = _run(tmp_path, p, "account.balance=account.balance-amount+1;return true;")
        assert e.status == "inconclusive" and e.checked == 0


def test_native_boolean_and_nonleading_state_keep_order(tmp_path):
    d = _data()
    a = _artifact(d)
    a["args"].reverse()
    a["contract"]["state"]["fields"].append(dict(name="enabled", type="boolean"))
    a["contract"]["ensures"].append(
        dict(id="flip", expression="account.enabled != old(account.enabled)")
    )
    src = _source(
        "account.enabled = !account.enabled;" + GOOD,
        fields="balance:number; owner:number; enabled:boolean",
        params="amount:number, account:Account",
    )
    p = _project(tmp_path, data=d, source=src)
    assert _run(tmp_path, p).passed == 24


def test_maximum_product_uses_bounded_ordered_batches(tmp_path):
    d = _data()
    a = _artifact(d)
    a["args"] = a["args"][:1]
    c = a["contract"]
    fields = [
        dict(name=f"f{i}", type="number", min=MAX - 1, max=MAX) for i in range(16)
    ]
    c["state"]["fields"] = fields
    c.update(
        domains={},
        requires=[],
        preserves=[dict(id=f"p{i}", path=f"account.f{i}") for i in range(16)],
        ensures=[dict(id="ok", expression="result")],
    )
    src = _source(
        "return true;",
        fields=";".join(f"f{i}: number" for i in range(16)),
        params="account: Account",
    )
    p = _project(tmp_path, data=d, source=src)
    e = _run(tmp_path, p)
    assert e.complete and e.passed == 65536 and e.checked == 65536
    with pytest.MonkeyPatch.context() as mp:
        _peer(
            tmp_path,
            mp,
            "if(fs.existsSync('first')){while(true){}} fs.writeFileSync('first','1')",
        )
        e = _run(tmp_path, p, timeout=12)
        assert (
            (tmp_path / "first").exists()
            and not e.complete
            and e.checked == 0
            and e.status == "inconclusive"
        )


def test_timeout_drift_empty_domain_and_missing_runtime_block_success(tmp_path):
    d = _data()
    _artifact(d)["contract"]["requires"] = ["False"]
    p = _project(tmp_path, data=d)
    assert _run(tmp_path, p).diagnostic == "empty-domain"
    assert _run(tmp_path, p, timeout=0.001).status != "satisfied"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", "")
        assert _run(tmp_path, p).status == "unsupported"
    unsupported = _run(tmp_path, p, "const alias=account;return true;")
    assert unsupported.status == "unsupported" and unsupported.checked == 0
    root = tmp_path / "other"
    other = _project(root)
    with pytest.MonkeyPatch.context() as mp:
        _peer(root, mp, "fs.appendFileSync('tsconfig.json',' ')")
        assert _run(root, other).status == "inconclusive"


def test_inconsistent_counts_and_wrong_rule_ids_are_rejected(tmp_path):
    from maid_runner.core.typescript_transition_evidence import (
        validate_typescript_transition_evidence,
    )

    p = _project(tmp_path)
    e = _run(tmp_path, p)
    for bad in (
        dict(eligible=True),
        dict(checked=11),
        dict(violating=1),
        dict(checked=0, passed=0, eligible=0, excluded=40),
        dict(properties=e.properties[1:]),
        dict(properties=e.properties[::-1]),
        dict(execution_digest="sha256:" + "0" * 64),
        dict(backend_version="typescript-v1"),
        dict(function_name="other"),
    ):
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(p, replace(e, **bad))
    assert e.passed == 12
    import hashlib
    import json

    invalid = [
        tuple(
            row
            for row in e.input_digests
            if not row[0].endswith(".d.ts") or row[1] == "absent"
        ),
        tuple(row for row in e.input_digests if row[1] != "absent"),
        tuple(
            (k, e.source_digest if k == "src/bank.js" else v)
            for k, v in e.input_digests
        ),
    ]
    for name in ("package.json", "bin/tsc", "lib/tsc.js", "lib/_tsc.js"):
        invalid.append(
            tuple(
                row
                for row in e.input_digests
                if row[0] != "node_modules/typescript/" + name
            )
        )
    for inputs in invalid:
        payload = [
            "ts-nodenext-no-cache-v1",
            TS,
            "withdraw",
            ["Account", "number"],
            "boolean",
            inputs,
            e.runtime_version,
            e.compiler_version,
            e.emit_digest,
        ]
        digest = (
            "sha256:"
            + hashlib.sha256(
                json.dumps(payload, separators=(",", ":")).encode()
            ).hexdigest()
        )
        assert digest != e.execution_digest
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(
                p, replace(e, input_digests=inputs, execution_digest=digest)
            )
    failure = _run(tmp_path, p, "return true;")
    assert _fail(failure) == {"debit": 12}
    for bad in (
        dict(affected_fields=()),
        dict(violations=13),
        dict(affected_fields=("account.owner",)),
        dict(first_failure="private"),
    ):
        rows = tuple(
            replace(r, **bad) if r.property_id == "debit" else r
            for r in failure.properties
        )
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(
                p, replace(failure, properties=rows)
            )

    rows = tuple(
        (
            replace(r, violations=12, affected_fields=("result",))
            if r.property_id == "return-shape"
            else r
        )
        for r in e.properties
    )
    with pytest.raises(ValueError):
        validate_typescript_transition_evidence(
            p, replace(e, status="failed", properties=rows, violating=12, passed=0)
        )

    for keys, label in (
        (("return-shape", "accepted"), "result"),
        (("state-shape", "debit"), "account.balance"),
    ):
        paired = tuple(
            (
                replace(row, violations=6, affected_fields=(label,))
                if row.property_id in keys
                else row
            )
            for row in e.properties
        )
        validate_typescript_transition_evidence(
            p, replace(e, status="failed", properties=paired, violating=6, passed=6)
        )
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(
                p,
                replace(e, status="failed", properties=paired, violating=12, passed=0),
            )
    mixed = _run(
        tmp_path, p, "if(amount===1) return false; throw new Error('PRIVATE');"
    )
    assert mixed.violating == 12 and {
        r.property_id for r in mixed.properties if r.affected_fields
    } == {"debit", "accepted"}
    for key in ("owner-fixed", "return-shape"):
        inflated = tuple(
            replace(r, violations=12) if r.property_id == key else r
            for r in mixed.properties
        )
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(
                p, replace(mixed, properties=inflated)
            )
    exception = tuple(replace(row, violations=1) for row in e.properties)
    with pytest.raises(ValueError):
        validate_typescript_transition_evidence(
            p, replace(e, status="failed", properties=exception, violating=5, passed=7)
        )

    # With no labels the first return defect must be a throw. A labeled
    # dependent could only have failed earlier on a valid return.
    for first, second, label in (
        ("accepted", "return-shape", "result"),
        ("return-shape", "accepted", "result"),
        ("state-shape", "debit", "account.balance"),
    ):
        mismatched = tuple(
            replace(
                row,
                violations=12 if row.property_id in (first, second) else 1,
                affected_fields=(label,) if row.property_id == first else (),
            )
            for row in e.properties
        )
        with pytest.raises(ValueError):
            validate_typescript_transition_evidence(
                p,
                replace(
                    e, status="failed", properties=mismatched, violating=12, passed=0
                ),
            )
    from maid_runner.core.transition_execution import validate_transition_evidence

    with pytest.raises(ValueError):
        validate_transition_evidence(p, replace(e, execution_digest=None))


def test_numeric_results_enforce_safe_integer_boundaries_independently_of_state(
    tmp_path,
):
    p = _project(tmp_path, data=_numeric())
    (tmp_path / TS).write_text(
        _source(
            DEBIT + "Object.defineProperty(account,'extra',{value:1}); return -0;",
            result="number",
        )
    )
    both = _run(tmp_path, p)
    assert _fail(both) == {"state-shape": 12, "return-shape": 12, "accepted": 12}
    assert (
        next(
            r for r in both.properties if r.property_id == "state-shape"
        ).affected_fields
        == ()
    )
    for expr in (
        "9007199254740991",
        "-9007199254740991",
        "-0",
        "0/0",
        "1/0",
        "1/2",
        "9007199254740991+amount",
    ):
        (tmp_path / TS).write_text(
            _source(DEBIT + "return " + expr + ";", result="number")
        )
        e = _run(tmp_path, p)
        if expr in ("9007199254740991", "-9007199254740991"):
            assert e.passed == 12
        else:
            assert _fail(e) == {"return-shape": 12, "accepted": 12}


def test_hidden_and_symbol_additions_fail_only_state_shape_in_real_node(tmp_path):
    p = _project(tmp_path)
    for key, visible in (("'PRIVATE_KEY'", "false"), ("Symbol()", "true")):
        e = _run(
            tmp_path,
            p,
            DEBIT
            + f"Object.defineProperty(account,{key},{{value:1,enumerable:{visible}}});return true;",
        )
        assert _fail(e) == {"state-shape": 12} and "PRIVATE_KEY" not in str(e)
