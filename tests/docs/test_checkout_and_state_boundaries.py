"""Run the checkout recipe and compare real reports with independent Node output."""

import json
import os
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
M = "manifests/discount.manifest.yaml"
TEST = "tests/discount.test.ts"


def _section():
    return (
        (ROOT / "docs/reference/examples.rst")
        .read_text()
        .split(".. _checkout-discount:")[1]
        .split(".. end-checkout-discount")[0]
    )


@lru_cache(maxsize=1)
def _recipe():
    program = textwrap.dedent(_section().split(".. code-block:: python\n\n")[1])
    if not shutil.which("node") or not (ROOT / "node_modules/.bin/vitest").exists():
        pytest.skip("live recipe requires checkout tools")
    ns = {"__name__": "recipe"}
    exec(compile(program, "checkout-discount", "exec"), ns)
    observed = []
    real = subprocess.run

    def capture(cmd, *args, **kwargs):
        result = real(cmd, *args, **kwargs)
        if cmd[:2] == ["maid", "verify"]:
            root = Path(kwargs["cwd"])
            pins = [
                (root / k).read_text()
                for k in (M, TEST, ".maid/plan-locks/discount.lock.json")
            ]
            packet = json.loads(Path(cmd[cmd.index("--packet") + 1]).read_text())
            assert result.returncode == packet["exit_code"]
            observed.append(
                dict(
                    report=json.loads(result.stdout),
                    packet=packet,
                    pins=pins,
                    source=(root / "discount.ts").read_text(),
                )
            )
        return result

    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "run", capture)
        grids = ns["demonstrate"](Path(tmp))
    assert len(observed) == len(grids) == 2
    return [dict(row, grid=g) for row, g in zip(observed, grids, strict=True)]


def test_discount_project_returns_fresh_bounded_inputs_and_rejects_unknown_scenarios(
    tmp_path,
):
    from tools.semantic_parity import discount_project

    with pytest.raises(ValueError):
        discount_project("bad")
    good = discount_project("correct")
    control = discount_project("exclusive")
    assert (
        good["discount.ts"].replace(">=", ">")
        == control["discount.ts"]
        != good["discount.ts"]
    )
    assert all(control[k] == v for k, v in good.items() if k != "discount.ts")
    doc = yaml.safe_load(good[M])
    [a] = doc["files"]["create"][0]["artifacts"]
    assert a["name"] == "discount" and a["returns"] == "number"
    assert a["args"] == [
        dict(name="subtotal", type="number"),
        dict(name="member", type="boolean"),
    ]
    c = a["contract"]
    assert set(c) == {"domains", "ensures"} and c["domains"] == {
        "subtotal": {"min": 0, "max": 150}
    }
    assert len(c["ensures"]) == 1 and c["ensures"][0]["id"] == "amount"
    assert doc["validate"] == ["npx vitest run " + TEST]
    good.clear()
    assert discount_project("correct") and not list(tmp_path.iterdir())


def test_ordinary_examples_pass_but_exclusive_threshold_fails_only_for_member_100(
    tmp_path,
):
    from tools.semantic_parity import discount_project

    test = discount_project("exclusive")[TEST]
    assert [line.strip() for line in test.splitlines() if "expect(" in line] == [
        f"expect(discount({n}, {m})).toBe({v});"
        for n, m, v in [(99, "true", 0), (101, "true", 10), (100, "false", 0)]
    ]
    if shutil.which("node") and (ROOT / "node_modules/.bin/vitest").is_file():
        tree = discount_project("exclusive")
        for k, v in tree.items():
            p = tmp_path / k
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(v)
        shutil.copytree(
            ROOT / "node_modules",
            tmp_path / "node_modules",
            symlinks=True,
            ignore=shutil.ignore_patterns(".vite", ".cache", ".vite-temp"),
        )
        for n, m, v in [(99, "true", 0), (101, "true", 10), (100, "false", 0)]:
            (tmp_path / "discount.ts").write_text(
                tree["discount.ts"].replace(
                    "{", f"{{ if(subtotal==={n} && member==={m}) return -1;", 1
                )
            )
            result = subprocess.run(
                ["node", "node_modules/vitest/vitest.mjs", "run", TEST],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                timeout=30,
                env=dict(os.environ, NO_COLOR="1"),
            )
            assert (
                result.returncode == 1
                and f"expected -1 to be {v or '+0'}" in result.stdout + result.stderr
            )
    first, last = _recipe()
    e = first["report"]["semantic_checks"][0]["evidence"]
    assert not first["report"]["success"] and any(
        s["name"] == "tests" and s["success"] for s in first["report"]["stages"]
    )
    assert (e["checked"], e["violating"], e["passed"]) == (302, 1, 301)
    assert e["properties"][0]["property_id"] == "amount"
    assert not first["packet"].get("counterexamples")
    assert (
        last["report"]["success"]
        and last["report"]["semantic_checks"][0]["evidence"]["passed"] == 302
    )


def test_all_302_repaired_amounts_match_the_oracle_and_complement_the_price(tmp_path):
    from tools.semantic_parity import discount_project
    from tools.sveltekit_pricing import pricing_leaf_project

    if not shutil.which("node") or not (ROOT / "node_modules/.bin/tsc").is_file():
        pytest.skip("requires local tsc and node")
    (tmp_path / "pricing.ts").write_text(pricing_leaf_project("correct")["pricing.ts"])
    for mode, r in zip(("exclusive", "correct"), _recipe(), strict=True):
        (tmp_path / "discount.ts").write_text(discount_project(mode)["discount.ts"])
        subprocess.run(
            [
                ROOT / "node_modules/.bin/tsc",
                "--target",
                "ES2022",
                "--module",
                "commonjs",
                "pricing.ts",
                "discount.ts",
            ],
            cwd=tmp_path,
            check=True,
            timeout=20,
        )
        native = json.loads(
            subprocess.check_output(
                [
                    "node",
                    "-e",
                    """
const {price}=require('./pricing.js'),{discount}=require('./discount.js'),rows=[];
for(let n=0;n<=150;++n)for(const member of [false,true])rows.push([n,member,discount(n,member),price(n,member)]);
console.log(JSON.stringify(rows))
""",
                ],
                cwd=tmp_path,
                timeout=10,
            )
        )
        assert len(native) == 302
        assert r["grid"] == [row[:3] for row in native]
        bad = []
        for i, (n, member, value, price) in enumerate(native):
            assert (n, member) == (i // 2, bool(i % 2)) and type(value) is int
            oracle = 10 if n >= 100 and member else 0
            assert price == n - oracle
            if value != oracle:
                bad.append((n, member))
        assert bad == ([(100, True)] if mode == "exclusive" else [])


def test_published_checkout_runs_without_repinning_the_ordinary_tests(tmp_path):
    from tools.semantic_parity import discount_project

    first, last = _recipe()
    assert first["pins"] == last["pins"]
    plan, test, lock = first["pins"]
    assert (plan, test) == (
        discount_project("correct")[M],
        discount_project("correct")[TEST],
    )
    assert json.loads(lock)["red_evidence"]["red"]
    for mode, r in zip(("exclusive", "correct"), (first, last), strict=True):
        assert r["source"] == discount_project(mode)["discount.ts"]
        assert r["packet"]["exit_code"] == int(mode == "exclusive")


def test_withdrawal_preservation_and_kit_consumer_have_independent_negative_controls(
    tmp_path,
):
    # The two original live exercises are mandatory pins of this manifest.
    section = _section()
    assert (
        "verify-a-typescript-withdrawal" in section and "sveltekit-pricing" in section
    )
    assert "owner-fixed" in section and "6" in section and "5" in section
    assert "component" in section and "rune" in section and "Kit" in section
    assert (
        "reference/examples.rst#checkout-discount"
        in (ROOT / "docs/semantic-verification.md").read_text()
    )
