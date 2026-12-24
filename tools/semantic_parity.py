"""Small, self-contained Python projects for semantic verification comparisons."""

import yaml


def python_parity_project(scenario: str) -> dict[str, str]:
    """Build fresh source, test and declaration text without executing the project."""
    if scenario == "withdrawal":
        return _withdrawal()
    if scenario not in {"maximum", "generated", "imports", "trust", "empty"}:
        raise ValueError("Unknown semantic parity scenario")

    contract: dict[str, object] = {
        "domains": {p: {"min": 0, "max": 255} for p in "ab"},
        "ensures": [
            {"id": "lower-a", "expression": "result >= a"},
            {"id": "lower-b", "expression": "result >= b"},
            {"id": "member", "expression": "result == a or result == b"},
        ],
    }
    artifact = {
        "kind": "function",
        "name": "maximum",
        "args": [{"name": p, "type": "int"} for p in "ab"],
        "returns": "int",
        "contract": contract,
    }
    module = "calc"
    extras = {}
    header = "def maximum(a: int, b: int) -> int:\n"
    source = header + "    return 0 if a == 42 else max(a, b)\n"
    assertions = "    assert maximum(1, 2) == 2\n    assert maximum(3, 2) == 3\n"
    artifacts = [artifact]
    assumptions = []
    if scenario in {"maximum", "generated"}:
        contract["counterexample_inputs"] = True
    if scenario == "generated":
        contract.update(
            strategy="generated",
            generation=dict(seed=11, examples=3, max_attempts=10, shrink_steps=25),
            domains=dict(a=dict(min=42, max=42), b=dict(min=-100, max=-5)),
        )
    elif scenario == "empty":
        contract.update(
            requires=["a < 0"], domains={p: dict(min=0, max=1) for p in "ab"}
        )
    elif scenario == "imports":
        module = "demo.math"
        extras = {
            "demo/__init__.py": "",
            "demo/constants.py": "OFFSET = 11\n",
            "constants.py": "OFFSET = 10\n",
        }
        source = (
            "from .constants import OFFSET as local\nfrom constants import OFFSET as absolute\n"
            + header
            + "    return max(a,b) + (local - absolute - 1 if a == 42 else 0)\n"
        )
        contract["domains"] = dict(a=dict(min=42, max=42), b=dict(min=10, max=10))
    elif scenario == "trust":
        del artifact["contract"]
        artifact.update(
            verification={"require": ["property"]}, assumption_ids=["calculator"]
        )
        assumptions = [
            dict(
                id="calculator",
                dependency="Calculator",
                guarantee="Exact comparisons",
                evidence="mocked",
            )
        ]
        artifacts.append(dict(kind="function", name="other", args=[], returns="int"))
        source += "\ndef other() -> int:\n    return 1\n"
        assertions += "    from calc import other\n    assert other() == 1\n"
    path = module.replace(".", "/") + ".py"
    test = f"from {module} import maximum\n\ndef test_orders():\n" + assertions
    return _project(path, source, test, artifacts, extras, assumptions)


def _withdrawal():
    state = dict(
        parameter="account",
        shape="dict",
        fields=[
            dict(name="balance", type="int", min=0, max=3),
            dict(name="owner", type="int", min=7, max=8),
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
        preserves=[dict(id="owner-fixed", path="account.owner")],
    )
    artifact = dict(
        kind="function",
        name="withdraw",
        args=[dict(name="account", type="dict"), dict(name="amount", type="int")],
        returns="bool",
        contract=contract,
    )
    source = """def withdraw(account: dict, amount: int) -> bool:
    account["balance"] -= amount
    return True
"""
    test = """from calc import withdraw

def test_debit():
    account = {"owner": 7, "balance": 3}
    assert withdraw(account, 2) is True
    assert account == {"owner": 7, "balance": 1}
"""
    return _project("calc.py", source, test, [artifact], {}, [])


def _project(path, source, test, artifacts, extras, assumptions):
    manifest = dict(
        schema="2",
        type="feature",
        goal=f"Check {artifacts[0]['name']}",
        files={
            "create": [dict(path=path, artifacts=artifacts)],
            "read": ["test_calc.py"],
        },
        validate=["python -m pytest -q test_calc.py"],
    )
    if extras:
        manifest["files"]["scope"] = [
            dict(path=p, reason="Import resolution fixture") for p in extras
        ]
    if assumptions:
        manifest["assumptions"] = assumptions
    return {
        path: source,
        **extras,
        "test_calc.py": test,
        "manifests/math.manifest.yaml": yaml.safe_dump(manifest, sort_keys=False),
    }


# Freeze only the reviewed input blocks. Changes elsewhere in the guide are free.
_TS_INPUTS = {
    "ts-repair-example": "0e480dbbd625adce63940a1954d0026b1898690fd0158448ef917ef4073283b1",
    "ts-withdrawal": "5a40acea7b2eaf4db655c4e73704fd6556b78d42306e3d1f1d7386e907f8d971",
}


def _example_blocks(family: str) -> dict[str, str]:
    import hashlib
    import json
    from pathlib import Path
    import textwrap

    guide = Path(__file__).resolve().parents[1] / "docs/reference/examples.rst"
    doc = guide.read_text(encoding="utf-8")
    blocks = {}
    keys = ["package", "config", "manifest", "test", "faulty"]
    if family == "ts-repair-example":
        keys.append("generated")
    for key in keys:
        marker = f"\n.. {family} {key}\n\n"
        if doc.count(marker) != 1:
            raise ValueError(f"Missing or ambiguous example: {key}")
        body, end, _ = doc.split(marker)[1].partition(f"\n\n.. end-{family}\n")
        if not end:
            raise ValueError(f"Unterminated example: {key}")
        kind, block = body.split("\n\n", 1)
        if any(line and not line.startswith("   ") for line in block.splitlines()):
            raise ValueError(f"Invalid indentation: {key}")
        expected = {
            "package": "json",
            "config": "json",
            "manifest": "yaml",
            "generated": "yaml",
        }.get(key, "typescript")
        if kind != f".. code-block:: {expected}":
            raise ValueError(f"Unexpected block type: {key}")
        blocks[key] = textwrap.dedent(block).strip() + "\n"
    identity = hashlib.sha256(json.dumps(blocks, sort_keys=True).encode()).hexdigest()
    if identity != _TS_INPUTS[family]:
        raise ValueError(f"Unreviewed example inputs: {family}")
    return blocks


def typescript_parity_project(scenario: str) -> dict[str, str]:
    """Materialize only the reference inputs, without executing example commands."""
    if scenario not in ("maximum", "generated", "withdrawal", "plain"):
        raise ValueError("Unknown TypeScript parity scenario")
    bank = scenario == "withdrawal"
    blocks = _example_blocks("ts-withdrawal" if bank else "ts-repair-example")
    stem = "bank" if bank else "math"
    manifest = blocks["manifest"]
    if scenario in ("plain", "generated"):
        data = yaml.safe_load(manifest)
        function = data["files"]["create"][0]["artifacts"][0]
        if scenario == "plain":
            del function["contract"]
        else:
            function["contract"].update(yaml.safe_load(blocks["generated"]))
        manifest = yaml.safe_dump(data, sort_keys=False)
    return {
        "package.json": blocks["package"],
        "tsconfig.json": blocks["config"],
        f"src/{stem}.ts": blocks["faulty"],
        f"tests/{stem}.test.ts": blocks["test"],
        f"manifests/{stem}.manifest.yaml": manifest,
    }


def mixed_parity_project() -> dict[str, str]:
    """Pair a faulty TS owner with a correct Python namesake in a tiny domain."""
    files = typescript_parity_project("maximum")
    python = python_parity_project("maximum")
    manifest = "manifests/math.manifest.yaml"
    other = "manifests/z.manifest.yaml"
    python[other] = python.pop(manifest)
    python["calc.py"] = "def maximum(a: int, b: int) -> int:\n    return max(a, b)\n"
    files.update(python)
    for owner in (manifest, other):
        plan = yaml.safe_load(files[owner])
        artifact = plan["files"]["create"][0]["artifacts"][0]
        contract = artifact["contract"]
        contract["domains"] = dict(a=dict(min=42, max=43), b=dict(min=1, max=3))
        if owner == manifest:
            plan["assumptions"] = [
                dict(
                    id="gateway",
                    dependency="Input gateway",
                    guarantee="Supplies bounded integers",
                    evidence="mocked",
                )
            ]
            artifact["assumption_ids"] = ["gateway"]
            contract["counterexample_inputs"] = True
        else:
            contract.pop("counterexample_inputs")
        files[owner] = yaml.safe_dump(plan, sort_keys=False)
    return files


def discount_project(scenario: str) -> dict[str, str]:
    """Render a standalone discount amount, separate from the Kit payable price."""
    import json

    from maid_runner.core.manifest import prepend_manifest_header

    if scenario not in ("correct", "exclusive"):
        raise ValueError("Unknown discount scenario")
    comparison = ">=" if scenario == "correct" else ">"
    source = "discount.ts"
    test = "tests/discount.test.ts"
    artifact = dict(
        kind="function",
        name="discount",
        args=[
            dict(name="subtotal", type="number"),
            dict(name="member", type="boolean"),
        ],
        returns="number",
        contract=dict(
            domains=dict(subtotal=dict(min=0, max=150)),
            ensures=[
                dict(
                    id="amount",
                    expression="(member and subtotal >= 100 and result == 10) or "
                    "((not member or subtotal < 100) and result == 0)",
                )
            ],
        ),
    )
    plan = dict(
        schema="2",
        type="feature",
        goal="Apply the member discount from 100 inclusive",
        files=dict(create=[dict(path=source, artifacts=[artifact])], read=[test]),
        validate=["npx vitest run " + test],
    )
    options = dict(
        module="NodeNext",
        moduleResolution="NodeNext",
        target="ES2022",
        strict=True,
        types=[],
        skipLibCheck=True,
    )
    return {
        "package.json": json.dumps(
            dict(
                type="module",
                private=True,
                devDependencies=dict(typescript="5.9.3", vitest="4.1.7"),
            )
        ),
        "tsconfig.json": json.dumps(dict(files=[source], compilerOptions=options)),
        "manifests/discount.manifest.yaml": prepend_manifest_header(
            yaml.safe_dump(plan, sort_keys=False)
        ),
        source: f"""export function discount(subtotal: number, member: boolean): number {{
  return member && subtotal {comparison} 100 ? 10 : 0;
}}
""",
        test: """import { expect, test } from 'vitest';
import { discount } from '../discount';

test('members around the threshold and guests', () => {
  expect(discount(99, true)).toBe(0);
  expect(discount(101, true)).toBe(10);
  expect(discount(100, false)).toBe(0);
});
""",
    }
