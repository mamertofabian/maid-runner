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
