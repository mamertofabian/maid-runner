"""Native type checking and agreement with the project's own CLI."""

import json
import hashlib
import shutil
import subprocess
import pytest
from maid_runner import validate
from maid_runner.core.typescript_contract import prepare_typescript_transition
from maid_runner.core.typescript_worker import run_typescript_cases
from maid_runner.core.semantic_contract import semantic_contract_digest
from tests.core.test_resolve_typescript_programs import LIVE, COMPILER
from tests.core.test_declare_typescript_transitions import (
    _data,
    _artifact,
    _load,
    TS,
    M,
    TEST,
)

pytestmark = LIVE

FIELDS = "balance: number; owner: number"
DEBIT = "account.balance = account.balance - amount;"
GOOD = DEBIT + " return true;"
BAD = DEBIT + " if (amount === 1) account.owner = 0; return true;"


def _source(
    body=GOOD,
    fields=FIELDS,
    params="account: Account, amount: number",
    result="boolean",
):
    return f"type Account = {{ {fields} }};\nexport function withdraw({params}): {result} {{ {body} }}\n"


def _project(root, body=GOOD, data=None, source=None):
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / TS).write_text(source or _source(body))
    (root / "package.json").write_text('{"type":"module"}')
    (root / "tsconfig.json").write_text(
        json.dumps(
            dict(
                files=[TS],
                compilerOptions=dict(
                    module="NodeNext",
                    moduleResolution="NodeNext",
                    target="ES2022",
                    strict=True,
                    types=[],
                    skipLibCheck=True,
                ),
            )
        )
    )
    shutil.copytree(COMPILER, root / "node_modules/typescript")
    return prepare_typescript_transition(TS, _load(root, data or _data()))


def _compile(root, plan, source=None):
    from maid_runner.core.typescript_program import (
        resolve_typescript_transition_program,
    )

    if source:
        (root / TS).write_text(source)
    return resolve_typescript_transition_program(root, TS, plan, 30, 65536)


def _reject(root, p, source):
    with pytest.raises((RuntimeError, OSError, ValueError)):
        _compile(root, p, source)


def _numeric():
    d = _data()
    a = _artifact(d)
    a["returns"] = "number"
    a["contract"]["ensures"][0]["expression"] = "result == result"
    return d


def test_withdrawal_alias_resolves_to_the_single_named_export(tmp_path):
    from maid_runner.core.typescript_program import (
        resolve_typescript_transition_program,
    )

    p = _project(tmp_path)
    (tmp_path / TEST).parent.mkdir()
    (tmp_path / TEST).write_text(
        "import {expect,test} from 'vitest'; import {withdraw} from '../src/bank'; test('withdraw',()=>expect(withdraw({balance:2,owner:7},1)).toBe(true));"
    )
    assert validate(tmp_path / M, project_root=tmp_path, use_chain=False).success
    prog = resolve_typescript_transition_program(tmp_path, TS, p, 30, 65536)
    assert (
        prog.file_path,
        prog.export_name,
        prog.parameter_types,
        prog.return_type,
    ) == (TS, "withdraw", ("Account", "number"), "boolean")
    assert dict(prog.input_digests)["@contract"] == semantic_contract_digest(p.artifact)
    assert (
        prog.source_digest
        == "sha256:" + hashlib.sha256((tmp_path / TS).read_bytes()).hexdigest()
    )
    subprocess.run(
        [prog.runtime_path, "node_modules/typescript/bin/tsc", "--outDir", "native"],
        cwd=tmp_path,
        check=True,
    )
    assert (
        prog.emitted_js == (tmp_path / "native/bank.js").read_bytes()
        and b"Account" not in prog.emitted_js
    )
    assert prog == _compile(tmp_path, p)
    assert _compile(tmp_path, p, _source(BAD)).emit_digest != prog.emit_digest
    d = _data()
    a = _artifact(d)
    a["args"][0]["type"] = "Wallet"
    a["args"].reverse()
    a["contract"]["state"]["fields"].append(dict(name="active", type="boolean"))
    other = prepare_typescript_transition(TS, _load(tmp_path, d))
    src = _source(
        GOOD, FIELDS + ";active:boolean", "amount:number,account:Wallet"
    ).replace("type Account", "type Wallet")
    assert _compile(tmp_path, other, src).parameter_types == ("number", "Wallet")


def test_exact_field_order_and_symbol_identity_are_required(tmp_path):
    p = _project(tmp_path)
    assert _compile(tmp_path, p).parameter_types == ("Account", "number")
    for fields in (
        "owner: number; balance: number",
        "balance: number",
        FIELDS + ";extra: number",
        FIELDS + ";owner: number",
        "readonly " + FIELDS,
        FIELDS.replace("owner:", "owner?:"),
        FIELDS.replace("owner", "['owner']"),
        FIELDS.replace("number", "any"),
        FIELDS.replace("owner: number", "get owner(): number"),
        FIELDS + ";[i:string]:number",
    ):
        _reject(tmp_path, p, _source(fields=fields))
    for src in (
        _source().replace("Account", "Wallet"),
        _source().replace("type Account =", "interface Account"),
        "export " + _source(),
        _source().replace("amount: number", "amount = 1"),
        _source().replace("withdraw(", "withdraw<T>("),
    ):
        _reject(tmp_path, p, src)


def test_mutation_rebinding_and_descriptor_fixtures_compile_without_execution(tmp_path):
    p = _project(tmp_path)
    for line in (
        "account = {balance: 1, owner: account.owner};",
        "Object.defineProperty(account,'balance',{get(){throw new Error('TRAP')}});",
        "Reflect.deleteProperty(account,'owner');",
        "Object.setPrototypeOf(account,null);",
        "throw new Error('never invoke');",
    ):
        assert _compile(tmp_path, p, _source(line + " return true;")).emitted_js


def test_invalid_shapes_and_escaped_state_are_unsupported(tmp_path):
    p = _project(tmp_path)
    assert _compile(tmp_path, p).export_name == "withdraw"
    for body in (
        "Object.defineProperty(account,'balance',{get(): any {throw new Error('TRAP')}});",
        "Object.defineProperty(account,'balance',{get(): typeof import('./bank.js') {throw new Error('TRAP')}});",
        "Object.defineProperty(account,'balance',{get(){throw account.balance}});",
        "const alias=account;",
        "account.balance = (account as Account).balance;",
        "Object.freeze(account);",
        "account = new Proxy(account,{});",
        "account['owner']=7;",
        "account.balance=Number(amount);",
        "account.balance=+account;",
        "String(account);",
        "Object.defineProperty(account,'extra',{value:account});",
    ):
        _reject(tmp_path, p, _source(body + " return true;"))
    for prefix in ("import './other.js';", "type Extra = Account;", "// @ts-nocheck\n"):
        _reject(tmp_path, p, prefix + _source())


def test_scalar_profile_and_wrong_program_reuse_remain_closed(tmp_path):
    from maid_runner.core.typescript_program import resolve_typescript_program

    p = _project(tmp_path)
    with pytest.raises((TypeError, ValueError)):
        resolve_typescript_program(tmp_path, TS, p, 30, 65536)
    prog = _compile(tmp_path, p)
    with pytest.raises(ValueError):
        run_typescript_cases(tmp_path, prog, ((0, 1),), 30, 65536)
    from tests.core.test_resolve_typescript_programs import _plan

    (tmp_path / TS).write_text(
        "export function maximum(a:number,b:number):number{a = b; return a;}"
    )
    with pytest.raises((RuntimeError, OSError, ValueError)):
        resolve_typescript_program(tmp_path, TS, _plan(), 30, 65536)
    _reject(tmp_path, p, _source().replace("withdraw", "other"))
    _reject(tmp_path, p, _source(params="amount: number, account: Account"))


def test_divergent_emit_or_resolution_drift_prevents_binding(tmp_path):
    p = _project(tmp_path)
    prog = _compile(tmp_path, p)
    config = tmp_path / "tsconfig.json"
    config.write_bytes(config.read_bytes() + b" ")
    newer = _compile(tmp_path, p)
    assert (
        newer.emit_digest == prog.emit_digest
        and newer.execution_digest != prog.execution_digest
    )
    (tmp_path / "src/bank.js").write_text("export function withdraw(){return true}")
    with pytest.raises(RuntimeError, match="shadowed-source"):
        _compile(tmp_path, p)
    (tmp_path / "src/bank.js").unlink()
    tsc = tmp_path / "node_modules/typescript/bin/tsc"
    tsc.write_text(
        "const fs=require('node:fs'),out=process.argv.at(-1);fs.mkdirSync(out);fs.writeFileSync(out+'/bank.js','different');"
    )
    with pytest.raises(RuntimeError, match="divergent-compiler-output"):
        _compile(tmp_path, p)


def test_numeric_return_variants_bind_without_loosening_declared_types(tmp_path):
    p = _project(tmp_path, data=_numeric())
    for expr in (
        "9007199254740991",
        "-9007199254740991",
        "-0",
        "0 / 0",
        "1 / 0",
        "amount / 2",
        "9007199254740991 + amount",
    ):
        assert (
            _compile(
                tmp_path, p, _source(DEBIT + "return " + expr + ";", result="number")
            ).return_type
            == "number"
        )
    _reject(tmp_path, p, _source())


def test_hidden_and_symbol_key_fixtures_require_exact_intrinsic_bindings(tmp_path):
    p = _project(tmp_path)
    for key, flag in (("'hidden'", "false"), ("Symbol()", "true")):
        assert _compile(
            tmp_path,
            p,
            _source(
                f"Object.defineProperty(account,{key},{{value:1,enumerable:{flag}}});"
                + GOOD
            ),
        ).emitted_js
    for key in ("Symbol('x')", "Symbol.for('x')", "String(amount)"):
        _reject(
            tmp_path,
            p,
            _source(f"Object.defineProperty(account,{key},{{value:1}});" + GOOD),
        )
    for symbol in ("Object", "Reflect", "Symbol"):
        data = _data()
        art = _artifact(data)
        art["args"][1]["name"] = symbol
        c = art["contract"]
        c["domains"][symbol] = c["domains"].pop("amount")
        c["requires"] = []
        c["ensures"] = c["ensures"][:1]
        plan = prepare_typescript_transition(TS, _load(tmp_path, data))
        body = (
            "Reflect.deleteProperty(account,'balance');"
            if symbol == "Reflect"
            else "Object.defineProperty(account,Symbol(),{value:1});"
        )
        _reject(
            tmp_path,
            plan,
            _source(
                body + " return true;", params=f"account: Account, {symbol}: number"
            ),
        )
