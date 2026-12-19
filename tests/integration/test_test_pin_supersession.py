"""A local project with twelve historical test pins and independent add-ons."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from maid_runner.cli.commands._main import main
from maid_runner.core.chain import ManifestChain
from maid_runner.core.manifest import load_manifest, save_manifest
from maid_runner.core.plan_lock import PlanLock, enforce_plan_locks
from maid_runner.core.result import ErrorCode

PINS = [f"tests/test_case_{i}.py" for i in range(12)]
CHANGED = PINS[:3]
VERIFY = [
    "verify",
    "--no-changed-scope",
    "--require-plan-lock",
    "--require-red-evidence",
]


def manifest(slug):
    return Path(f"manifests/{slug}.manifest.yaml")


def lock(slug):
    return Path(f".maid/plan-locks/{slug}.lock.json")


def source(level):
    Path("api.py").write_text(
        f"def lookup() -> int:\n    result = {level}\n    return result\n\n"
        "def sibling() -> int:\n    result = 42\n    return result\n"
    )


def change(paths, level):
    for path in paths:
        Path(path).write_text(
            "from api import lookup, sibling\n\ndef test_contract():\n"
            f"    assert lookup() >= {level}\n"
            + ("" if path in CHANGED else "    assert sibling() == 42\n")
        )


def write(slug, day, paths, claims=(), *, draft=False):
    artifacts = [dict(kind="function", name="lookup", args=[], returns="int")]
    if slug == "base":
        artifacts.append(dict(kind="function", name="sibling", args=[], returns="int"))
    section = "create" if slug == "base" else "edit"
    files = {section: [dict(path="api.py", artifacts=artifacts)], "read": list(paths)}
    data = dict(
        schema="2",
        goal=f"Exercise {slug} lookup",
        type="feature",
        created=f"2026-06-{day:02}T00:00:00Z",
        files=files,
        validate=["python -m pytest -q " + " ".join(paths)],
    )
    if claims:
        data["replaces_test_pins"] = [dict(owner=o, path=p) for o, p in claims]
    path = manifest(slug)
    if draft:
        path = path.parent / "drafts" / path.name
        path.parent.mkdir(exist_ok=True)
    path.write_text("# manifest-kind: implementation\n" + yaml.safe_dump(data))
    return path


def errors(**kwargs):
    return enforce_plan_locks(
        ManifestChain("manifests"), Path.cwd(), True, False, **kwargs
    )


def drift():
    return [
        (e.location.file, e.message)
        for e in errors()
        if e.code == ErrorCode.BEHAVIORAL_TEST_MODIFIED_AFTER_LOCK
    ]


def owners(path, capsys):
    capsys.readouterr()
    assert main(["plan", "dependents", path, "--json"]) == 0
    return {
        d["manifest_slug"]: d["test_hash_matches"]
        for d in json.loads(capsys.readouterr().out)["dependents"]
    }


def status(slug, capsys, expected=0):
    capsys.readouterr()
    assert main(["plan", "status", str(manifest(slug)), "--json"]) == expected
    return json.loads(capsys.readouterr().out)["test_files"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    Path("tests").mkdir()
    Path("manifests").mkdir()
    source(0)
    change(PINS, 1)
    base = write("base", 1, PINS)
    assert main(["plan", "lock", str(base)]) == 0
    source(1)
    assert len(PlanLock.load(lock("base")).test_hashes) == 12
    return base.read_bytes(), lock("base").read_bytes()


def transfer(paths=CHANGED, owner="base", slug="addon", level=2, *, draft=False):
    change(paths, level)
    path = write(slug, level + 1, paths, [(owner, p) for p in paths], draft=draft)
    assert main(["plan", "lock", str(path)]) == 0
    if draft:
        assert main(["manifest", "promote", str(path)]) == 0
    source(level)


def test_three_of_twelve_preserves_history_and_original_commands(project, capsys):
    from maid_runner.core.types import Manifest, TestPinReplacement
    from maid_runner.core.plan_lock import TestPinEvidence

    transfer(draft=True)
    parsed: Manifest = load_manifest(manifest("addon"))
    assert parsed.replaces_test_pins == tuple(
        TestPinReplacement(owner="base", path=p) for p in CHANGED
    )
    save_manifest(parsed, Path("copy.yaml"))
    assert load_manifest("copy.yaml").replaces_test_pins == parsed.replaces_test_pins
    original = PlanLock.load(lock("base"))
    addon = PlanLock.load(lock("addon"))
    assert addon.red_evidence["red"] is True
    assert len(addon.test_pin_replacements) == 3
    for item in addon.test_pin_replacements:
        assert isinstance(item, TestPinEvidence)
        assert item.owner == "base"
        assert item.predecessor_hash == original.test_hashes[item.path]
        assert item.replacement_hash == addon.test_hashes[item.path]
        assert item.predecessor_hash != item.replacement_hash
        assert item.replacement_hash.startswith("sha256-pyast:")
    assert {item.path for item in addon.test_pin_replacements} == set(CHANGED)
    assert main(["validate", "--mode", "behavioral"]) == 0
    assert main(VERIFY) == 0
    assert project == (manifest("base").read_bytes(), lock("base").read_bytes())
    report = status("base", capsys)
    for path in CHANGED:
        assert report[path]["replaced_by"] == "addon"
        assert report[path]["locked_hash"] != report[path]["current_hash"]
        assert owners(path, capsys) == {"addon": True}
    assert main(["plan", "status", str(manifest("base"))]) == 0
    text = capsys.readouterr().out
    assert "addon" in text and "MISMATCH" not in text
    assert owners(PINS[3], capsys) == {"base": True}
    # A change in the implementation alone breaks the nine historical tests,
    # while the replacement tests remain green.
    Path("api.py").write_text(
        Path("api.py").read_text().replace("result = 42", "result = 43")
    )
    assert main(["test", "--manifest", str(manifest("addon"))]) == 0
    capsys.readouterr()
    assert main(["test"]) != 0
    assert "test_case_3" in capsys.readouterr().out
    capsys.readouterr()
    source(2)
    Path("api.py").write_text(Path("api.py").read_text().split("def sibling")[0])
    assert main(["validate", "--mode", "implementation"]) != 0
    assert "sibling" in capsys.readouterr().out


def test_unclaimed_and_live_pins_remain_enforced(project, capsys):
    transfer()
    for path in PINS[3:]:
        change([path], 2)
        assert any(
            file == str(manifest("base")) and path in msg for file, msg in drift()
        )
        change([path], 1)
    change([PINS[3]], 2)
    assert main(VERIFY) != 0
    assert "E701" in capsys.readouterr().out
    change([PINS[3]], 1)
    path = CHANGED[0]
    Path(path).write_text(Path(path).read_text() + "# formatting only\n")
    assert not errors()
    change([path], 1)
    assert main(VERIFY) != 0
    assert "E701" in capsys.readouterr().out
    assert owners(path, capsys) == {"addon": False}
    assert status("addon", capsys, 1)[path]["match"] is False
    assert errors(changed_paths=[path], plan_lock_scope="task")


def test_omitted_pin_and_artifact_only_do_not_waive_drift(project):
    change(CHANGED, 2)
    path = write("addon", 3, CHANGED)
    data = yaml.safe_load(path.read_text())
    data["files"]["edit"][0]["artifacts"][0]["replaces"] = "base"
    path.write_text(yaml.safe_dump(data))
    assert main(["plan", "lock", str(path)]) == 0
    assert len(drift()) == 3
    lock("addon").unlink()
    transfer(CHANGED[:2])
    assert len(drift()) == 1 and CHANGED[2] in drift()[0][1]
    assert main(VERIFY) != 0


def test_successive_active_owner_and_independent_shared_pin(project, capsys):
    path = CHANGED[0]
    source(0)
    shared = write("shared", 2, [path])
    assert main(["plan", "lock", str(shared)]) == 0
    source(1)
    transfer([path])
    assert owners(path, capsys) == {"shared": False, "addon": True}
    assert len(drift()) == 1 and drift()[0][0] == str(shared)
    shared.unlink()
    lock("shared").unlink()
    transfer([path], "addon", "next", 3)
    assert main(VERIFY) == 0
    assert owners(path, capsys) == {"next": True}
    assert status("base", capsys)[path]["replaced_by"] == "next"
    assert status("addon", capsys)[path]["replaced_by"] == "next"
    change([path], 4)
    stale = write("stale", 5, [path], [("base", path)])
    assert main(["plan", "lock", str(stale)]) != 0
    assert not lock("stale").exists()


def test_invalid_proof_never_suppresses_original_checks(project, capsys):
    path = CHANGED[0]
    transfer([path])
    target = lock("addon")
    valid = json.loads(target.read_text())
    target.unlink()
    assert main(VERIFY) != 0
    assert len(drift()) == 1
    assert owners(path, capsys) == {"base": False}
    for key in (
        "predecessor_hash",
        "replacement_hash",
        "red",
        "command",
        "missing",
        "binding",
    ):
        data = json.loads(json.dumps(valid))
        if key == "red":
            data["red_evidence"]["red"] = False
        elif key == "command":
            data["red_evidence"]["commands"][0][
                "command"
            ] = "pytest tests/test_unrelated.py"
        elif key == "missing":
            del data["test_pin_replacements"]
        elif key == "binding":
            data["manifest_hash"] = "sha256-contract:stale"
        else:
            data["test_pin_replacements"][0][key] = "sha256:bad"
        target.write_text(json.dumps(data))
        assert any(
            file == str(manifest("base")) and path in msg for file, msg in drift()
        ), key
        assert status("base", capsys, 1)[path]["match"] is False
        assert owners(path, capsys)["base"] is False
        assert errors(changed_paths=[path], plan_lock_scope="task")
    assert main(VERIFY) != 0


def test_invalid_and_conflicting_targets_cannot_lock(project):
    path = CHANGED[0]
    change([path], 2)
    for claims in (
        [("unknown", path)],
        [("addon", path)],
        [("base", "tests/missing.py")],
        [("base", path)] * 2,
        [("base", "tests/../" + path)],
        [("base", PINS[4])],
    ):
        add = write("addon", 3, [path], claims)
        assert main(["plan", "lock", str(add)]) != 0, claims
        assert not lock("addon").exists()
    add = write("addon", 3, [path], [("base", path)])
    data = yaml.safe_load(add.read_text())
    data["validate"] = ["python -m pytest -q " + PINS[1]]
    change([PINS[1]], 2)
    add.write_text(yaml.safe_dump(data))
    assert main(["plan", "lock", str(add)]) != 0
    assert not lock("addon").exists()
    add = write("addon", 3, [path], [("base", path)])
    assert main(["plan", "lock", str(add), "--no-run"]) != 0
    assert not lock("addon").exists()
    transfer([path])
    change([path], 3)
    competing = write("competing", 4, [path], [("base", path)])
    assert main(["plan", "lock", str(competing)]) != 0
    assert not lock("competing").exists()


def test_cycle_and_ambiguous_owner_fail_closed(project):
    path = CHANGED[0]
    change([path], 2)
    add = write("addon", 3, [path], [("base", path)])
    duplicate = manifest("base").with_suffix(".yml")
    duplicate.write_bytes(manifest("base").read_bytes())
    assert main(["plan", "lock", str(add)]) != 0
    duplicate.unlink()
    write("base", 1, PINS, [("addon", path)])
    assert main(["plan", "lock", str(add)]) != 0
    assert any(path in msg for _, msg in drift())


@pytest.mark.skipif(
    not shutil.which("node"), reason="Node is required for a real JavaScript red run"
)
def test_raw_test_pin_uses_byte_hash(project, capsys):
    path = "tests/lookup.test.js"

    def js(slug, day, owner, expected):
        Path(path).write_text(
            f"require('node:assert').equal(Number(require('node:fs').readFileSync('level')), {expected})\n"
        )
        m = write(slug, day, [path], [(owner, path)] if owner else [])
        data = yaml.safe_load(m.read_text())
        data["validate"] = ["node --test " + path]
        m.write_text(yaml.safe_dump(data))
        assert main(["plan", "lock", str(m)]) == 0
        Path("level").write_text(str(expected))

    Path("level").write_text("0")
    js("first", 2, None, 1)
    js("second", 3, "first", 2)
    assert not errors()
    assert owners(path, capsys) == {"second": True}
    assert status("first", capsys)[path]["locked_hash"].startswith("sha256:")
    Path(path).write_text(Path(path).read_text() + "// bytes changed\n")
    assert any(file == str(manifest("second")) and path in msg for file, msg in drift())


def test_unmarked_lock_keeps_original_e701(project, capsys):
    change(CHANGED, 2)
    add = write("addon", 3, CHANGED)
    assert main(["plan", "lock", str(add)]) == 0
    source(2)
    assert main(VERIFY) != 0
    assert "E701" in capsys.readouterr().out
    assert owners(CHANGED[0], capsys) == {"base": False, "addon": True}
    assert len(drift()) == 3


def test_revision_cannot_reuse_red_for_changed_replacement(project):
    transfer()
    before = lock("addon").read_bytes()
    change(CHANGED, 3)
    assert (
        main(
            [
                "plan",
                "revise",
                str(manifest("addon")),
                "--preserve-red-evidence",
                "--reason",
                "Changed pins",
            ]
        )
        != 0
    )
    assert lock("addon").read_bytes() == before
    assert (
        main(
            [
                "plan",
                "revise",
                str(manifest("addon")),
                "--reason",
                "Exercise new behavior",
            ]
        )
        == 0
    )
    source(3)
    assert main(VERIFY) == 0
    assert lock("base").read_bytes() == project[1]
