"""Execute the documented comparison and independently inspect real CLI observations."""

from functools import lru_cache
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import yaml

import pytest

ROOT = Path(__file__).resolve().parents[2]
ANCHOR = "maximum-repair-parity"


def _program():
    guide = (ROOT / "docs/reference/examples.rst").read_text()
    marker = f".. _{ANCHOR}:"
    assert guide.count(marker) == 1
    return textwrap.dedent(
        guide.split(marker)[1]
        .split(".. code-block:: python\n\n", 1)[1]
        .split("\n.. end-maximum-parity", 1)[0]
    )


@lru_cache(maxsize=1)
def _observations():
    program = _program()
    if not shutil.which("node") or not (ROOT / "node_modules/.bin/vitest").exists():
        pytest.skip("live maximum needs a local TypeScript and Vitest install")
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        wrapper = tmp / "maid"
        log = tmp / "log"
        wrapper.write_text(
            f"""#!{sys.executable}
import json,subprocess,sys
from pathlib import Path
args=sys.argv[1:]
result=subprocess.run([{shutil.which('maid')!r},*args],capture_output=True)
if args[0] in ('verify','replay'):
    data=json.loads(result.stdout)
    files=['manifests/math.manifest.yaml','.maid/plan-locks/math.lock.json']
    files+=['test_calc.py' if Path('calc.py').exists() else 'tests/math.test.ts']
    packet=Path(args[args.index('--packet')+1])
    with open({str(log)!r},'a') as s:
        s.write(json.dumps(['py' if Path('calc.py').exists() else 'ts',args[0],result.returncode,data,json.loads(packet.read_text()) if packet.exists() else None,[Path(f).read_text() for f in files]+[Path('calc.py' if Path('calc.py').exists() else 'src/math.ts').read_text(),args]])+'\\n')
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
raise SystemExit(result.returncode)
"""
        )
        wrapper.chmod(0o755)
        result = subprocess.run(
            [sys.executable, "-c", program],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=215,
            env=dict(
                os.environ,
                PATH=d + os.pathsep + os.environ["PATH"],
                npm_config_offline="true",
            ),
        )
        assert result.returncode == 0, result.stderr[-1500:]
        return [json.loads(s) for s in log.read_text().splitlines()], result.stdout


def _rows(lang, kind):
    rows = [row[2:] for row in _observations()[0] if row[0] == lang and row[1] == kind]
    assert rows
    return rows


def test_published_comparison_reuses_existing_maximum_examples_and_named_rules(
    tmp_path,
):
    code = _program()
    assert "python_parity_project" in code and "typescript_parity_project" in code
    for f in ("semantic-verification.md", "agent-retry-protocol.md"):
        assert "reference/examples.rst#" + ANCHOR in (ROOT / "docs" / f).read_text()


def test_four_examples_run_and_pass_before_the_approved_semantic_gate(tmp_path):
    from tools.semantic_parity import typescript_parity_project

    tree = typescript_parity_project("maximum")
    assert "a !== 42 ? Math.max(a, b) : 0" in tree["src/math.ts"]
    test = tree["tests/math.test.ts"]
    assert [line.strip() for line in test.splitlines() if "expect(" in line] == [
        f"expect(maximum({a}, {b})).toBe({v});"
        for a, b, v in ((5, 10, 10), (10, 5, 10), (-5, -10, -5), (3, 3, 3))
    ]
    if shutil.which("node") and (ROOT / "node_modules/.bin/vitest").is_file():
        for key, raw in tree.items():
            path = tmp_path / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(raw)
        shutil.copytree(
            ROOT / "node_modules",
            tmp_path / "node_modules",
            symlinks=True,
            ignore=shutil.ignore_patterns(".vite", ".cache"),
        )
        for a, b, v in ((5, 10, 10), (10, 5, 10), (-5, -10, -5), (3, 3, 3)):
            (tmp_path / "src/math.ts").write_text(
                tree["src/math.ts"].replace(
                    "{", f"{{ if(a==={a} && b==={b}) return -1;", 1
                )
            )
            run = subprocess.run(
                ["node", "node_modules/vitest/vitest.mjs", "run", "tests/math.test.ts"],
                cwd=tmp_path,
                text=True,
                capture_output=True,
                timeout=20,
                env=dict(os.environ, NO_COLOR="1"),
            )
            assert (
                run.returncode == 1
                and f"expected -1 to be {v}" in run.stdout + run.stderr
            )
    for lang in ("py", "ts"):
        rc, data, _, pins = _rows(lang, "verify")[0]
        assert (
            rc == 0
            and not data.get("semantic_checks")
            and json.loads(pins[1])["red_evidence"]["red"]
        )
        assert {"behavioral", "implementation", "tests"} <= {
            s["name"] for s in data["stages"] if s["success"]
        }
        if lang == "ts":
            assert pins[2] == test
        else:
            folder = tmp_path / "independent"
            folder.mkdir()
            (folder / "test_calc.py").write_text(pins[2])
            for a, b, v in ((5, 10, 10), (10, 5, 10), (-5, -10, -5), (3, 3, 3)):
                mutant = pins[3].replace(
                    "    return", f"    if (a,b)==({a},{b}): return -1\n    return"
                )
                (folder / "calc.py").write_text(mutant)
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", "pytest", "-q", "test_calc.py"],
                    cwd=folder,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                assert proc.returncode == 1 and f"assert -1 == {v}" in proc.stdout


def test_independent_oracle_matches_distinct_pairs_and_per_rule_failures(tmp_path):
    counts = [0] * 3
    bad = set()
    for a in range(256):
        for b in range(256):
            y = max(a, b) if a != 42 else 0
            for i, failed in enumerate((y < a, y < b, y not in (a, b))):
                if failed:
                    counts[i] += 1
                    bad.add((a, b))
    for lang in ("py", "ts"):
        rows = _rows(lang, "verify")
        assert [r[0] for r in rows] == [0, 1, 1, 1, 0]
        from tools.semantic_parity import (
            python_parity_project,
            typescript_parity_project,
        )

        fixture = (
            python_parity_project("maximum")["calc.py"]
            if lang == "py"
            else typescript_parity_project("maximum")["src/math.ts"]
        )
        assert all(row[3][3] == fixture for row in rows[:3])
        for _, report, _, pins in rows[1:3]:
            art = yaml.safe_load(pins[0])["files"]["create"][0]["artifacts"][0]
            native = "int" if lang == "py" else "number"
            assert (
                art["args"] == [dict(name=k, type=native) for k in "ab"]
                and art["returns"] == native
            )
            contract = art["contract"]
            assert contract["domains"] == {k: dict(min=0, max=255) for k in "ab"}
            assert contract["ensures"] == [
                dict(id=k, expression=x)
                for k, x in (
                    ("lower-a", "result >= a"),
                    ("lower-b", "result >= b"),
                    ("member", "result == a or result == b"),
                )
            ]
            [check] = report["semantic_checks"]
            e = check["evidence"]
            assert (e["eligible"], e["checked"], e["passed"], e["violating"]) == (
                65536,
                65536,
                65280,
                len(bad),
            )
            assert len(set(check["obligation_ids"])) == 3
            assert {p["property_id"]: p["violations"] for p in e["properties"]} == dict(
                zip(("lower-a", "lower-b", "member"), counts, strict=True)
            )


def test_unapproved_packets_and_published_transcripts_withhold_case_values(tmp_path):
    for lang in ("py", "ts"):
        before, after = _rows(lang, "verify")[1:3]
        records = before[2].get("counterexamples", {}).get("records", [])
        if lang == "py":
            assert records and all(
                r["witness"] is None and r["redaction_reason"] == "not-approved"
                for r in records
            )
        else:
            assert not records
        assert before[3][1] != after[3][1] and before[3][2] == after[3][2]
        assert json.loads(after[3][1])["red_evidence"]["red"]
    assert "witness" not in _observations()[1] and "[42, 0]" not in _observations()[1]


def test_approved_witness_replays_but_the_singleton_fix_leaves_255_pairs(tmp_path):
    for lang in ("py", "ts"):
        runs = _rows(lang, "verify")
        replay = _rows(lang, "replay")
        assert [r[0] for r in replay] == [1, 0, 2]
        assert replay[0][2] == replay[1][2] == runs[2][2] != runs[3][2]
        [case] = [
            r
            for r in runs[2][2]["counterexamples"]["records"]
            if r["role"] == "original" and r["property_id"] == "lower-a"
        ]
        assert replay[2][2] == runs[4][2]
        assert [r[1]["status"] for r in replay[:2]] == ["reproduced", "satisfied"]
        assert all(
            r[1]["counterexample_id"] == case["counterexample_id"] for r in replay[:2]
        )
        assert all(r[3][4][1] == case["counterexample_id"] for r in replay)
        assert case["witness"]["inputs"] == (
            [42, 0] if lang == "py" else [["i", "42"], ["i", "0"]]
        )
        e = runs[3][1]["semantic_checks"][0]["evidence"]
        assert e["checked"] == 65536 and e["violating"] == 255


def test_both_complete_repairs_clear_packets_and_preserve_test_pins(tmp_path):
    for lang in ("py", "ts"):
        rows = _rows(lang, "verify")
        assert rows[2][3][:3] == rows[3][3][:3] == rows[4][3][:3]
        _, report, packet, _ = rows[-1]
        e = report["semantic_checks"][0]["evidence"]
        assert (
            report["success"]
            and e["checked"] == e["passed"] == 65536
            and not e["violating"]
        )
        assert packet["exit_code"] == 0 and not packet.get("counterexamples")
