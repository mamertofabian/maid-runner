"""Acceptance inputs are the projects in the guide, without recorded evidence."""

from pathlib import Path
import json
import shutil
import subprocess
import sys
import textwrap

import pytest
import yaml

from maid_runner.core.manifest import validate_manifest_schema
from tools.semantic_parity import python_parity_project

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = Path("docs/reference/examples.rst")
CASES = ("maximum", "generated", "withdrawal", "plain")


def _ts(case):
    from tools.semantic_parity import typescript_parity_project

    return typescript_parity_project(case)


def _data(files):
    return yaml.safe_load(
        next(v for k, v in files.items() if k.endswith(".manifest.yaml"))
    )


def _function(files):
    return _data(files)["files"]["create"][0]["artifacts"][0]


def test_checkout_projects_are_independent_of_cwd_and_prior_calls(tmp_path):
    from tools.semantic_parity import typescript_parity_project

    python = python_parity_project("maximum")
    first = typescript_parity_project("maximum")
    snapshot = first.copy()
    first.clear()
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        assert typescript_parity_project("maximum") == snapshot
        assert not list(tmp_path.iterdir())
    assert python_parity_project("maximum") == python and python != snapshot


def test_maximum_and_plain_preserve_the_four_ordinary_assertions(tmp_path):
    maximum = _ts("maximum")
    plain = _ts("plain")
    for name in ("src/math.ts", "tests/math.test.ts", "tsconfig.json", "package.json"):
        assert maximum[name] == plain[name]
    assert "return a !== 42 ? Math.max(a, b) : 0;" in maximum["src/math.ts"]
    assert [
        line.strip()
        for line in plain["tests/math.test.ts"].splitlines()
        if "expect(" in line
    ] == [
        f"expect(maximum({a}, {b})).toBe({value});"
        for a, b, value in [(5, 10, 10), (10, 5, 10), (-5, -10, -5), (3, 3, 3)]
    ]
    doc = _data(maximum)
    contract = doc["files"]["create"][0]["artifacts"][0].pop("contract")
    assert doc == _data(plain) and "verification" not in doc
    assert contract["domains"] == {n: dict(min=0, max=255) for n in "ab"}
    assert [row["id"] for row in contract["ensures"]] == [
        "lower-a",
        "lower-b",
        "member",
    ]
    assert not contract.get("counterexample_inputs")


def test_generated_and_withdrawal_bind_distinct_native_contracts(tmp_path):
    generated = _function(_ts("generated"))["contract"]
    assert (
        generated["strategy"] == "generated"
        and generated["counterexample_inputs"] is True
    )
    assert generated["generation"] == dict(
        seed=11, examples=3, max_attempts=10, shrink_steps=25
    )
    assert generated["domains"] == dict(
        a=dict(min=42, max=42), b=dict(min=-100, max=-5)
    )
    account = _function(_ts("withdrawal"))
    assert account["returns"] == "boolean" and account["args"][0]["type"] == "Account"
    c = account["contract"]
    assert c["mode"] == "transition" and c["state"]["shape"] == "object"
    assert c["preserves"] == [dict(id="owner-fixed", path="account.owner")]
    assert "account.owner = 0" in _ts("withdrawal")["src/bank.ts"]


def test_invalid_scenarios_and_ambiguous_reference_blocks_fail_explicitly(tmp_path):
    with pytest.raises(ValueError):
        _ts("../maximum")
    # Relocate the checkout helper with a damaged guide; never mutate real inputs.
    script = tmp_path / "tools/semantic_parity.py"
    script.parent.mkdir()
    shutil.copyfile(REPO / "tools/semantic_parity.py", script)
    doc = tmp_path / EXAMPLES
    doc.parent.mkdir(parents=True)
    content = (REPO / EXAMPLES).read_text()
    marker = ".. ts-repair-example faulty"
    body = (
        content.split(marker + "\n", 1)[1]
        .split(".. end-ts-repair-example", 1)[0]
        .split("\n\n", 1)[1]
    )
    for mutation in (
        content.replace(marker, "." + marker),
        content.replace(body, textwrap.dedent(body)),
        content.replace(marker, ""),
        content + content,
        content.replace("a !== 42", "a !== 41"),
        content.replace("src/math.ts", "src/other.ts"),
    ):
        doc.write_text(mutation)
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                # Knockout tests that run meanwhile watch the shared environment.
                "-B",
                "-c",
                textwrap.dedent(
                    """
            import runpy, sys
            project=runpy.run_path("tools/semantic_parity.py")["typescript_parity_project"]
            try: project("maximum")
            except ValueError: print("rejected", sys.dont_write_bytecode)
        """
                ),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert (
            result.returncode == 0 and result.stdout.strip() == "rejected True"
        ), result.stderr


def test_metadata_needs_no_node_and_contains_no_prebuilt_evidence(tmp_path):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PATH", str(tmp_path))
        for case in CASES:
            files = _ts(case)
            stem = "bank" if case == "withdrawal" else "math"
            assert set(files) == {
                "package.json",
                "tsconfig.json",
                f"manifests/{stem}.manifest.yaml",
                f"src/{stem}.ts",
                f"tests/{stem}.test.ts",
            }
            assert not validate_manifest_schema(_data(files))
            config = json.loads(files["tsconfig.json"])
            assert config["compilerOptions"]["module"] == "NodeNext"
            assert config["files"] == [f"src/{stem}.ts"]
            assert json.loads(files["package.json"])["devDependencies"] == {
                "typescript": "5.9.3",
                "vitest": "4.1.7",
            }


def test_materialized_projects_pass_real_ordinary_validation_offline(tmp_path):
    from maid_runner.cli.commands._main import main

    if not shutil.which("node") or not (REPO / "node_modules/.bin/vitest").exists():
        pytest.skip("provision local TS and Vitest for live acceptance")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("npm_config_offline", "true")
        for case in CASES:
            root = tmp_path / case
            for key, content in _ts(case).items():
                p = root / key
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            shutil.copytree(
                REPO / "node_modules",
                root / "node_modules",
                symlinks=True,
                ignore=shutil.ignore_patterns(".vite", ".vite-temp", ".cache"),
            )
            mp.chdir(root)
            assert main(["validate"]) == 0
            assert main(["test"]) == 0
