"""Compare real checkout and regular wheel processes without sharing approvals."""

import hashlib
import json
from pathlib import Path
import shutil
import sys
import pytest
import yaml
from tests.integration.test_semantic_installation_profiles import (
    _write,
    _profile,
    _run,
    ROOT,
    M,
)
from tests.core.test_compare_semantic_contracts import _git, _commit
from tests.cli import test_enforce_typescript_contract_impact as graph
from tests.cli import test_enforce_sveltekit_consumer_handoff as kit
from tests.cli import test_verify_sveltekit_pricing_leaf as leaf

HAND = ["verify", "--profile", "handoff", "--since", "HEAD", "--json"]
VERIFY = [
    "verify",
    "--no-changed-scope",
    "--require-plan-lock",
    "--require-red-evidence",
]
Z = "manifests/z.manifest.yaml"


def _mixed():
    from tools.semantic_parity import mixed_parity_project

    return mixed_parity_project()


def _runners():
    wheel = _profile("full")
    yield Path(sys.executable)
    yield wheel


def _lock(root, python, owner, source, red):
    p = root / source
    original = p.read_bytes()
    p.write_text(red)
    try:
        _run(root, python, ["plan", "lock", owner])
    finally:
        p.write_bytes(original)
    lock = root / ".maid/plan-locks" / (Path(owner).name.split(".")[0] + ".lock.json")
    assert json.loads(lock.read_bytes())["red_evidence"]["red"]


def _init(root):
    (root / ".gitignore").write_text(
        "node_modules/\n.maid/\n__pycache__/\n.pytest_cache/\n"
    )
    _git(root, "init", "-q")


def _approve(root, python):
    _lock(
        root,
        python,
        M,
        "src/math.ts",
        "export function maximum(a:number,b:number):number{return -1;}",
    )
    if (root / Z).exists():
        _lock(root, python, Z, "calc.py", "def maximum(a:int,b:int)->int:return -1\n")


def _props(report):
    return [
        (row["manifest"], row["obligation_id"], row["status"])
        for row in report["requirements"]
        if row["rule"] == "property"
    ]


def _runner_fixture(mp, module, python):
    # Only the existing fixture builder is adapted. Every call uses the selected executable.
    mp.setattr(
        module, "_cli", lambda root, args, code=0: _run(root, python, args, code)
    )


def test_mixed_parity_project_keeps_same_name_owners_and_tests_distinct(tmp_path):
    from tools.semantic_parity import mixed_parity_project

    tree = mixed_parity_project()
    assert {
        M,
        Z,
        "calc.py",
        "src/math.ts",
        "test_calc.py",
        "tests/math.test.ts",
    } <= tree.keys()
    for owner, kind in [(M, "number"), (Z, "int")]:
        d = yaml.safe_load(tree[owner])
        [a] = d["files"]["create"][0]["artifacts"]
        assert a["name"] == "maximum" and a["returns"] == kind and a["contract"]
        assert bool(d.get("assumptions")) == (owner == M)
    tree.clear()
    assert mixed_parity_project() and not list(tmp_path.iterdir())


def test_source_and_wheel_agree_on_single_language_and_plain_handoffs(tmp_path):
    from tools.semantic_parity import python_parity_project, typescript_parity_project

    results = []
    for n, runner in enumerate(_runners()):
        rows = []
        for scenario in ("python", "maximum", "plain"):
            py = scenario == "python"
            tree = (
                python_parity_project("maximum")
                if py
                else typescript_parity_project(scenario)
            )
            target = "calc.py" if py else "src/math.ts"
            root = _write(tmp_path / str(n) / scenario, tree, not py)
            _init(root)
            if py:
                bin_dir = root.parent / "no-node"
                bin_dir.mkdir(exist_ok=True)
                (bin_dir / "git").symlink_to(shutil.which("git"))
                _lock(
                    root, runner, M, target, "def maximum(a:int,b:int)->int:return -1\n"
                )
                fixed = "def maximum(a:int,b:int)->int:return max(a,b)\n"
            else:
                _approve(root, runner)
                fixed = tree[target].replace(
                    "a !== 42 ? Math.max(a, b) : 0", "Math.max(a, b)"
                )
            (root / target).write_text(fixed)
            _commit(root)
            plan = root / M
            plan.write_text(plan.read_text() + "\n# formatting\n")

            def cli(args):
                return _run(root, runner, args, path=str(bin_dir) if py else None)

            assessment = cli(["assess", "--since", "HEAD", "--json"])
            assert assessment["verify_command"] in cli(["assess", "--since", "HEAD"])
            for args in (assessment["verify_argv"][1:] + ["--json"], HAND):
                data = cli(args)
                assert (
                    "tests" in data["passed_stages"]
                    and "plan_lock" in data["passed_stages"]
                )
                if scenario == "plain":
                    assert not data.get("semantic_checks")
                else:
                    assert data["semantic_checks"][0]["evidence"]["checked"] == 65536
                rows.append(
                    (
                        assessment["profile"],
                        data["passed_stages"],
                        _props(data) if data.get("requirements") else [],
                    )
                )
        results.append(rows)
    assert results[0] == results[1]


def test_legacy_byte_lock_and_current_contract_lock_keep_distinct_approval_rules(
    tmp_path,
):
    slug = "062-05-consume-strict-delta-migration-debt"
    legacy = f"manifests/{slug}.manifest.yaml"
    path = f".maid/plan-locks/{slug}.lock.json"
    for n, runner in enumerate(_runners()):
        root = tmp_path / str(n)
        for f in (legacy, path, "tests/test_strict_coverage_migration_docs.py"):
            (root / f).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / f, root / f)
        assert json.loads((root / path).read_bytes())["manifest_hash"].startswith(
            "sha256:"
        )
        assert "OK" in _run(root, runner, ["plan", "status", legacy])
        (root / legacy).write_text((root / legacy).read_text() + "\n# comment\n")
        _run(root, runner, ["plan", "status", legacy], 1)
        current = _write(root / "fresh", _mixed())
        _approve(current, runner)
        p = current / M
        p.write_text(p.read_text() + "\n# comment\n")
        assert "OK" in _run(current, runner, ["plan", "status", M])
        p.write_text(p.read_text().replace("result >= a", "result > a"))
        _run(current, runner, ["plan", "status", M], 1)


def _assert_both(root, runner, result, failed):
    props = _props(result)
    view = result["obligations"]
    assert len(view["semantic_checks"]) == 2 and len(props) == 6
    linked = set(view["trust_boundaries"]["declarations"][0]["obligation_ids"])
    text = _run(root, runner, VERIFY + ["--keep-going", "--summary"], int(failed))
    for owner, target in ((M, "src/math.ts"), (Z, "calc.py")):
        [check] = [c for c in view["semantic_checks"] if c["manifest_path"] == owner]
        e = check["evidence"]
        assert e["file_path"] == target and e["checked"] == 6 and e["complete"]
        assert (
            e["source_digest"]
            == "sha256:" + hashlib.sha256((root / target).read_bytes()).hexdigest()
        )
        status = "failed" if failed and owner == M else "satisfied"
        assert e["status"] == status
        assert any(
            owner in line and target in line and line.endswith(status)
            for line in text.splitlines()
        )
        ids = {
            "v1:"
            + hashlib.sha256(
                json.dumps(
                    [
                        owner,
                        "artifact",
                        "property",
                        target,
                        "function",
                        "maximum",
                        None,
                        None,
                        key,
                    ],
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            for key in ("lower-a", "lower-b", "member")
        }
        assert (
            ids
            == set(check["obligation_ids"])
            == {key for who, key, state in props if who == owner and state == status}
        )
        assert (linked & ids) == (ids if owner == M else set())


def test_mixed_failure_preserves_scoped_trust_obligations_and_replay(tmp_path):
    views = []
    for n, runner in enumerate(_runners()):
        root = _write(tmp_path / str(n), _mixed())
        _approve(root, runner)
        packet = root.parent / (root.name + ".packet")
        cmd = VERIFY + [
            "--keep-going",
            "--summary",
            "--obligations",
            M,
            "--packet",
            str(packet),
            "--json",
        ]
        result = _run(root, runner, cmd, 1)
        _assert_both(root, runner, result, True)
        props = _props(result)
        assert {owner for owner, _, status in props if status == "failed"} == {M}
        assert {owner for owner, _, status in props if status == "satisfied"} == {Z}
        linked = set(
            result["obligations"]["trust_boundaries"]["declarations"][0][
                "obligation_ids"
            ]
        )
        assert all((key in linked) == (owner == M) for owner, key, _ in props)
        report = packet.with_suffix(".report")
        report.write_text(json.dumps(result))
        read = ["obligations", M, "--report", str(report), "--json"]
        assert (
            _run(root, runner, read, 1)["obligations"]["inspection"]
            == "historical-unverified"
        )
        data = json.loads(packet.read_bytes())
        assert data["requirements"] == result["requirements"]
        case = next(
            r
            for r in data["counterexamples"]["records"]
            if r["role"] == "original" and r["property_id"] == "lower-a"
        )
        replay = [
            "replay",
            case["counterexample_id"],
            "--packet",
            str(packet),
            "--json",
        ]
        _run(root, runner, replay, 1)
        p = root / "src/math.ts"
        p.write_text(
            p.read_text().replace("a !== 42 ? Math.max(a, b) : 0", "Math.max(a, b)")
        )
        assert _run(root, runner, replay)["status"] == "satisfied"
        assert "error" in _run(root, runner, read, 2)
        fixed = _run(root, runner, cmd)
        assert fixed["success"]
        _assert_both(root, runner, fixed, False)
        assert not json.loads(packet.read_bytes()).get("counterexamples")
        views.append(props)
    assert views[0] == views[1]


def test_pending_and_out_of_scope_evidence_remain_distinct(tmp_path):
    for n, runner in enumerate(_runners()):
        root = _write(tmp_path / str(n), _mixed())
        _approve(root, runner)
        props = _props(_run(root, runner, VERIFY + ["--fail-fast", "--json"], 1))
        assert {s for owner, _, s in props if owner == Z} == {"pending"}
        assert {s for owner, _, s in props if owner == M} == {"failed"}
        clean = tmp_path / ("control" + str(n))
        with pytest.MonkeyPatch.context() as mp:
            _runner_fixture(mp, graph, runner)
            graph._prepare(clean)
        report = _run(
            clean,
            runner,
            graph.HAND + ["--summary", "--obligations", graph._owner("u"), "--json"],
        )
        assert not report["obligations"]["plan"]["in_test_scope"]
        assert any(
            row["status"] == "skipped" and not row["required"]
            for row in report["obligations"]["records"]
        )


def test_typescript_runtime_and_knockout_block_independently_with_green_examples(
    tmp_path,
):
    for n, runner in enumerate(_runners()):
        for kind, rule in (("runtime", "coverage"), ("knockout", "knockout")):
            root = _write(tmp_path / str(n) / kind, _mixed())
            file = root / M
            d = yaml.safe_load(file.read_text())
            d["verification"] = dict(require=[kind])
            file.write_text(yaml.safe_dump(d))
            src = root / "src/math.ts"
            src.write_text(
                src.read_text().replace(
                    "a !== 42 ? Math.max(a, b) : 0", "Math.max(a, b)"
                )
            )
            _approve(root, runner)
            result = _run(root, runner, VERIFY + ["--keep-going", "--json"], 1)
            assert {
                r["status"]
                for r in result["requirements"]
                if r["rule"] == rule and r["required"] and r["manifest"] == M
            } == {"unsupported"}
            assert {s for _, _, s in _props(result)} == {"satisfied"}
            assert any(
                stage["name"] == "tests" and stage["success"]
                for stage in result["stages"]
            )
        control = _write(
            tmp_path / str(n) / "python",
            {
                "calc.py": "def twice(x:int)->int:\n    return x*2\n",
                "test_calc.py": "from calc import twice\ndef test_twice(): assert twice(2)==4\n",
                M: yaml.safe_dump(
                    dict(
                        schema="2",
                        type="feature",
                        goal="Double",
                        files=dict(
                            create=[
                                dict(
                                    path="calc.py",
                                    artifacts=[
                                        dict(
                                            kind="function",
                                            name="twice",
                                            args=[dict(name="x", type="int")],
                                            returns="int",
                                        )
                                    ],
                                )
                            ],
                            read=["test_calc.py"],
                        ),
                        validate=["python -m pytest -q test_calc.py"],
                        verification={"require": ["runtime", "knockout"]},
                    )
                ),
            },
            False,
        )
        _init(control)
        _lock(control, runner, M, "calc.py", "def twice(x:int)->int: return 0")
        _commit(control)
        rows = _run(control, runner, VERIFY + ["--json"])["requirements"]
        assert {
            r["rule"] for r in rows if r["required"] and r["status"] == "satisfied"
        } >= {"coverage", "knockout"}


def test_installed_bridge_selects_six_candidates_and_widens_without_tools(tmp_path):
    for n, runner in enumerate(_runners()):
        root = tmp_path / str(n)
        with pytest.MonkeyPatch.context() as mp:
            _runner_fixture(mp, graph, runner)
            graph._prepare(root)
        view = _run(root, runner, graph.HAND + graph.VIEW)
        assert view["obligations"]["version"] == 11
        assert view["obligations"]["contract_impact"]["owners"] == list(
            graph._owners("pabcde")
        )
        shutil.rmtree(root / "node_modules/typescript")
        impact = _run(root, runner, ["assess", "--since", "HEAD", "--json"])[
            "contract_impact"
        ]
        assert impact["full_scope"] and len(impact["owners"]) == 7


def test_kit_consumer_gate_remains_independent_of_the_verified_leaf(tmp_path):
    for n, runner in enumerate(_runners()):
        with pytest.MonkeyPatch.context() as mp:
            assert (
                ROOT / "tests/fixtures/sveltekit-pricing/node_modules/@sveltejs/kit"
            ).is_dir()
            _runner_fixture(mp, kit, runner)
            _runner_fixture(mp, leaf, runner)
            root, marker = kit._root(tmp_path / str(n), "divergent")
            standalone = kit._stage(root)
            assert leaf._verify(standalone)["success"]
            kit._gate(root, marker, True)
            (root / kit.HELPER).write_text(kit._tree("correct")[str(kit.HELPER)])
            assert leaf._verify(standalone)["success"]
            kit._gate(root, marker, False)
            kit._same(root, standalone)
