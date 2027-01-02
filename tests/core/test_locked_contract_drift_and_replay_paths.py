"""Verify keeps locked semantic, trust and evidence fields enforced, and replay
accepts the same relative packet paths that verify writes."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from maid_runner.cli.commands._main import main

live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)

MANIFEST = "manifests/demo.manifest.yaml"


def _contract_manifest() -> dict:
    maximum = dict(
        kind="function",
        name="maximum",
        args=[dict(name="a", type="int"), dict(name="b", type="int")],
        returns="int",
        assumption_ids=["gateway"],
        contract=dict(
            domains=dict(a=dict(min=0, max=255), b=dict(min=0, max=255)),
            requires=[],
            ensures=[
                dict(id="lower-a", expression="result >= a"),
                dict(id="lower-b", expression="result >= b"),
                dict(id="member", expression="result == a or result == b"),
            ],
        ),
    )
    withdraw = dict(
        kind="function",
        name="withdraw",
        args=[dict(name="account", type="dict"), dict(name="amount", type="int")],
        returns="bool",
        contract=dict(
            mode="transition",
            state=dict(
                parameter="account",
                shape="dict",
                fields=[
                    dict(name="balance", type="int", min=0, max=3),
                    dict(name="owner", type="int", min=7, max=8),
                ],
            ),
            domains=dict(amount=dict(min=0, max=4)),
            requires=["amount > 0 and amount <= account.balance"],
            ensures=[
                dict(
                    id="debit",
                    expression="account.balance == old(account.balance) - amount",
                )
            ],
            preserves=[dict(id="owner-fixed", path="account.owner")],
        ),
    )
    return dict(
        schema="2",
        goal="Check locked contracts",
        type="feature",
        verification=dict(require=["runtime"]),
        assumptions=[
            dict(
                id="gateway",
                dependency="Fake bank",
                guarantee="A successful response means settlement",
                evidence="mocked",
            )
        ],
        files=dict(
            create=[
                dict(path="calc.py", artifacts=[maximum]),
                dict(path="bank.py", artifacts=[withdraw]),
            ],
            read=["test_demo.py"],
        ),
        validate=["python -m pytest -q test_demo.py"],
    )


def _maximum(data: dict) -> dict:
    return data["files"]["create"][0]["artifacts"][0]


def _withdraw(data: dict) -> dict:
    return data["files"]["create"][1]["artifacts"][0]


def _remove_contract(data: dict) -> None:
    del _maximum(data)["contract"]


def _delete_ensures_rule(data: dict) -> None:
    _maximum(data)["contract"]["ensures"].pop()


def _shrink_domain(data: dict) -> None:
    _maximum(data)["contract"]["domains"]["a"]["max"] = 3


def _add_ensures_rule(data: dict) -> None:
    _maximum(data)["contract"]["ensures"].append(
        dict(id="upper", expression="result <= a + b")
    )


def _remove_manifest_requirement(data: dict) -> None:
    del data["verification"]


def _add_artifact_requirement(data: dict) -> None:
    _maximum(data)["verification"] = dict(require=["knockout"])


def _substitute_manifest_requirement(data: dict) -> None:
    data["verification"]["require"] = ["structural"]


def _reorder_manifest_requirements(data: dict) -> None:
    data["verification"]["require"] = ["runtime", "structural"]
    _maximum(data)["verification"] = dict(require=["knockout"])


def _substitute_artifact_requirement(data: dict) -> None:
    _maximum(data)["verification"] = dict(require=["structural"])


def _move_artifact_requirement(data: dict) -> None:
    _withdraw(data)["verification"] = _maximum(data).pop("verification")


def _change_assumption_evidence(data: dict) -> None:
    data["assumptions"][0]["evidence"] = "external"


def _unlink_assumption(data: dict) -> None:
    del _maximum(data)["assumption_ids"]


def _move_assumption_link(data: dict) -> None:
    _withdraw(data)["assumption_ids"] = _maximum(data).pop("assumption_ids")


def _remove_preserves_rule(data: dict) -> None:
    del _withdraw(data)["contract"]["preserves"]


def _write_project(root: Path, data: dict) -> Path:
    (root / "manifests").mkdir(parents=True, exist_ok=True)
    (root / "calc.py").write_text(
        "def maximum(a: int, b: int) -> int:\n    return max(a, b)\n"
    )
    (root / "bank.py").write_text(
        "def withdraw(account: dict, amount: int) -> bool:\n"
        '    account["balance"] -= amount\n'
        "    return True\n"
    )
    (root / "test_demo.py").write_text(
        "from calc import maximum\n\n\ndef test_maximum():\n"
        "    assert maximum(1, 2) == 2\n"
    )
    path = root / MANIFEST
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def _lock(root: Path, data: dict) -> Path:
    from maid_runner.core.plan_lock import create_plan_lock, default_plan_lock_path

    manifest_path = _write_project(root, data)
    lock_path = default_plan_lock_path(root, "demo")
    create_plan_lock(manifest_path, root).save(lock_path)
    return lock_path


def _rewrite(root: Path, data: dict) -> None:
    (root / MANIFEST).write_text(yaml.safe_dump(data, sort_keys=False))


def _plan_lock_errors(root: Path) -> list:
    from maid_runner.core.chain import ManifestChain
    from maid_runner.core.plan_lock import enforce_plan_locks

    return list(
        enforce_plan_locks(
            ManifestChain(root / "manifests", root),
            root,
            require_plan_lock=True,
            require_red_evidence=False,
        )
    )


def _plan_lock_codes(root: Path) -> list:
    return [error.code for error in _plan_lock_errors(root)]


SECTIONS = ["semantic contract", "trust assumptions", "verification requirements"]


def _names_only(message: str, section: str) -> bool:
    others = [name for name in SECTIONS if name != section]
    return (
        section in message
        and not any(name in message for name in others)
        and "shrank" not in message
    )


DRIFTS = [
    (_remove_contract, "semantic contract"),
    (_delete_ensures_rule, "semantic contract"),
    (_shrink_domain, "semantic contract"),
    (_add_ensures_rule, "semantic contract"),
    (_remove_preserves_rule, "semantic contract"),
    (_remove_manifest_requirement, "verification requirements"),
    (_add_artifact_requirement, "verification requirements"),
    (_substitute_manifest_requirement, "verification requirements"),
    (_change_assumption_evidence, "trust assumptions"),
    (_unlink_assumption, "trust assumptions"),
    (_move_assumption_link, "trust assumptions"),
]


@pytest.mark.parametrize(
    ("drift", "section"),
    DRIFTS,
    ids=[drift.__name__.lstrip("_") for drift, _ in DRIFTS],
)
def test_post_lock_contract_drift_blocks_plan_lock_enforcement(
    tmp_path, drift, section
):
    from maid_runner.core.result import ErrorCode

    data = _contract_manifest()
    _lock(tmp_path, data)
    assert _plan_lock_codes(tmp_path) == []
    changed = copy.deepcopy(data)
    drift(changed)

    _rewrite(tmp_path, changed)

    errors = _plan_lock_errors(tmp_path)
    assert [error.code for error in errors] == [
        ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK
    ]
    assert _names_only(errors[0].message, section)


def _with_requirements(data: dict) -> dict:
    data["verification"]["require"] = ["structural", "runtime"]
    _maximum(data)["verification"] = dict(require=["knockout"])
    return data


@pytest.mark.parametrize(
    "drift",
    [
        _reorder_manifest_requirements,
        _move_artifact_requirement,
        _substitute_artifact_requirement,
    ],
    ids=["reorder", "move-owner", "same-owner-substitution"],
)
def test_same_length_requirement_changes_block_plan_lock_enforcement(tmp_path, drift):
    from maid_runner.core.result import ErrorCode

    data = _with_requirements(_contract_manifest())
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    drift(changed)

    _rewrite(tmp_path, changed)

    errors = _plan_lock_errors(tmp_path)
    assert [error.code for error in errors] == [
        ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK
    ]
    assert _names_only(errors[0].message, "verification requirements")


def test_drift_is_an_integrity_error_outside_the_task_window(tmp_path):
    from maid_runner.core.chain import ManifestChain
    from maid_runner.core.plan_lock import enforce_plan_locks
    from maid_runner.core.result import ErrorCode

    data = _contract_manifest()
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    _remove_contract(changed)
    _rewrite(tmp_path, changed)

    def codes(**kwargs):
        errors = enforce_plan_locks(
            ManifestChain(tmp_path / "manifests", tmp_path),
            tmp_path,
            require_plan_lock=False,
            require_red_evidence=True,
            **kwargs,
        )
        return [error.code for error in errors]

    repository = codes(changed_paths=[])
    in_task = codes(changed_paths=[MANIFEST], plan_lock_scope="task")
    outside_task = codes(changed_paths=["unrelated.py"], plan_lock_scope="task")

    assert ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK in repository
    assert ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK in in_task
    assert ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK not in outside_task


def test_metadata_and_formatting_edits_after_lock_stay_legal(tmp_path):
    data = _contract_manifest()
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    changed["goal"] = "Check locked contracts after review"
    changed["description"] = "Reviewed contract."
    changed["outcome"] = dict(status="completed", summary="Reviewed.")

    (tmp_path / MANIFEST).write_text(yaml.safe_dump(changed, sort_keys=True))

    assert _plan_lock_codes(tmp_path) == []


def test_plan_revise_accepts_an_intentional_contract_change(tmp_path):
    from maid_runner.core.plan_lock import PlanLock, revise_plan_lock

    data = _contract_manifest()
    lock_path = _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    _shrink_domain(changed)
    _rewrite(tmp_path, changed)

    revise_plan_lock(
        PlanLock.load(lock_path),
        tmp_path / MANIFEST,
        tmp_path,
        "Narrow the reviewed domain",
    ).save(lock_path)

    assert _plan_lock_codes(tmp_path) == []


def _plain_manifest() -> dict:
    data = _contract_manifest()
    del data["verification"], data["assumptions"]
    for spec in data["files"]["create"]:
        for artifact in spec["artifacts"]:
            artifact.pop("contract")
            artifact.pop("assumption_ids", None)
    return data


@pytest.mark.parametrize(
    ("declares", "expected_count"), [(True, 1), (False, 0)], ids=["declared", "plain"]
)
def test_lock_without_contract_snapshot_sections_blocks_declared_contracts(
    tmp_path, declares, expected_count
):
    from maid_runner.core.result import ErrorCode

    lock_path = _lock(tmp_path, _contract_manifest() if declares else _plain_manifest())
    payload = json.loads(lock_path.read_text())
    for key in ("semantic", "trust", "verification"):
        payload["_manifest_contract"].pop(key, None)

    lock_path.write_text(json.dumps(payload))

    assert _plan_lock_codes(tmp_path) == (
        [ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK] * expected_count
    )


def _only(section: str) -> dict:
    full = _contract_manifest()
    data = _plain_manifest()
    if section == "semantic contract":
        for spec, source in zip(data["files"]["create"], full["files"]["create"]):
            spec["artifacts"][0]["contract"] = source["artifacts"][0]["contract"]
    elif section == "trust assumptions":
        data["assumptions"] = full["assumptions"]
        _maximum(data)["assumption_ids"] = ["gateway"]
    elif section == "manifest-wide trust assumptions":
        data["assumptions"] = full["assumptions"]
    elif section == "artifact verification requirements":
        _maximum(data)["verification"] = dict(require=["knockout"])
    else:
        data["verification"] = full["verification"]
    return data


FORMS = {
    "semantic contract": "semantic contract",
    "trust assumptions": "trust assumptions",
    "manifest-wide trust assumptions": "trust assumptions",
    "verification requirements": "verification requirements",
    "artifact verification requirements": "verification requirements",
}


@pytest.mark.parametrize("direction", ["remove", "introduce"])
@pytest.mark.parametrize("form", sorted(FORMS))
def test_each_section_is_enforced_on_its_own(tmp_path, form, direction):
    from maid_runner.core.result import ErrorCode

    section = FORMS[form]
    locked, current = _only(form), _plain_manifest()
    if direction == "introduce":
        locked, current = current, locked
    _lock(tmp_path, locked)

    _rewrite(tmp_path, current)

    errors = _plan_lock_errors(tmp_path)
    assert [error.code for error in errors] == [
        ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK
    ]
    assert _names_only(errors[0].message, section)


def test_contracted_file_order_is_part_of_the_snapshot(tmp_path):
    from maid_runner.core.result import ErrorCode

    data = _contract_manifest()
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    changed["files"]["create"].reverse()

    _rewrite(tmp_path, changed)

    errors = _plan_lock_errors(tmp_path)
    assert [error.code for error in errors] == [
        ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK
    ]
    assert _names_only(errors[0].message, "semantic contract")


def test_reordered_postconditions_keep_the_canonical_contract(tmp_path):
    data = _contract_manifest()
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    _maximum(changed)["contract"]["ensures"].reverse()

    _rewrite(tmp_path, changed)

    assert _plan_lock_codes(tmp_path) == []


@pytest.mark.parametrize(
    ("declares", "expected_count"), [(True, 1), (False, 0)], ids=["declared", "plain"]
)
def test_empty_contract_snapshot_is_read_as_empty_sections(
    tmp_path, declares, expected_count
):
    from maid_runner.core.result import ErrorCode

    lock_path = _lock(tmp_path, _contract_manifest() if declares else _plain_manifest())
    payload = json.loads(lock_path.read_text())
    payload["_manifest_contract"] = {}

    lock_path.write_text(json.dumps(payload))

    assert _plan_lock_codes(tmp_path) == (
        [ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK] * expected_count
    )


@pytest.mark.parametrize(
    ("edit", "expected_count"),
    [("goal", 0), ("requirement", 1)],
    ids=["goal-edit", "added-requirement"],
)
def test_empty_contract_snapshot_skips_the_legacy_hash_fallback(
    tmp_path, edit, expected_count
):
    from maid_runner.core.result import ErrorCode

    data = _plain_manifest()
    lock_path = _lock(tmp_path, data)
    payload = json.loads(lock_path.read_text())
    payload["_manifest_contract"] = {}
    lock_path.write_text(json.dumps(payload))
    changed = copy.deepcopy(data)
    if edit == "goal":
        changed["goal"] = "Check locked contracts after review"
    else:
        changed["verification"] = dict(require=["runtime"])

    _rewrite(tmp_path, changed)

    errors = _plan_lock_errors(tmp_path)
    assert [error.code for error in errors] == (
        [ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK] * expected_count
    )
    assert all(
        _names_only(error.message, "verification requirements") for error in errors
    )


def test_yaml_dates_in_test_metadata_do_not_break_enforcement(tmp_path):
    import datetime

    data = _contract_manifest()
    data["files"]["read"] = []
    data["files"]["create"].append(
        dict(
            path="test_demo.py",
            artifacts=[
                dict(
                    kind="test_function",
                    name="test_maximum",
                    expected=dict(due="soon"),
                )
            ],
        )
    )
    _lock(tmp_path, data)
    changed = copy.deepcopy(data)
    changed["files"]["create"][2]["artifacts"][0]["expected"] = dict(
        due=datetime.date(2026, 12, 21)
    )

    _rewrite(tmp_path, changed)

    assert "due: 2026-12-21" in (tmp_path / MANIFEST).read_text()
    assert _plan_lock_codes(tmp_path) == []


def test_lock_without_any_snapshot_keeps_the_manifest_hash_fallback(tmp_path):
    from maid_runner.core.result import ErrorCode

    data = _contract_manifest()
    lock_path = _lock(tmp_path, data)
    payload = json.loads(lock_path.read_text())
    payload.pop("_manifest_contract")
    lock_path.write_text(json.dumps(payload))
    unchanged = _plan_lock_codes(tmp_path)
    changed = copy.deepcopy(data)
    _shrink_domain(changed)

    _rewrite(tmp_path, changed)

    assert unchanged == []
    assert _plan_lock_codes(tmp_path) == [
        ErrorCode.MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK
    ]


BAD = "def maximum(a: int, b: int) -> int:\n    return 0 if a == 42 else max(a, b)\n"
GOOD = "def maximum(a: int, b: int) -> int:\n    return max(a, b)\n"
RED = "def maximum(a: int, b: int) -> int:\n    return -1\n"


def _replay_project(root: Path, monkeypatch) -> None:
    root.mkdir(parents=True)
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    artifact = dict(
        kind="function",
        name="maximum",
        args=[dict(name="a", type="int"), dict(name="b", type="int")],
        returns="int",
        contract=dict(
            counterexample_inputs=True,
            domains=dict(a=dict(min=42, max=42), b=dict(min=10, max=10)),
            ensures=[dict(id="lower-a", expression="result >= a")],
        ),
    )
    data = dict(
        schema="2",
        goal="Return the larger integer",
        type="feature",
        files=dict(
            create=[dict(path="calc.py", artifacts=[artifact])],
            read=["test_calc.py"],
        ),
        validate=["python -m pytest -q test_calc.py"],
    )
    Path("manifests/math.manifest.yaml").write_text(yaml.safe_dump(data))
    Path("test_calc.py").write_text(
        "from calc import maximum\n\n\ndef test_examples():\n"
        "    assert maximum(1, 2) == 2 and maximum(3, 2) == 3\n"
    )
    Path("calc.py").write_text(RED)
    assert main(["plan", "lock", "manifests/math.manifest.yaml"]) == 0
    Path("calc.py").write_text(BAD)


def _verify_relative_packet(capsys, packet: str) -> str:
    rc = main(["verify", "--no-changed-scope", "--json", "--packet", packet])
    capsys.readouterr()
    assert rc == 1
    records = json.loads(Path(packet).read_text())["counterexamples"]["records"]
    record = records[0]
    assert record["witness"] is not None and record["lock_digest"]
    assert record["redaction_reason"] is None
    return record["counterexample_id"]


def _replay_cli(capsys, case_id: str, packet: str) -> tuple[int, dict]:
    rc = main(["replay", case_id, "--packet", packet, "--json"])
    return rc, json.loads(capsys.readouterr().out)


def _arm_import_canary() -> None:
    Path("calc.py").write_text("open('executed', 'w').close()\n" + BAD)


def _refused(capsys, case_id: str, packet: str) -> bool:
    _arm_import_canary()
    rc, out = _replay_cli(capsys, case_id, packet)
    return rc == 2 and "error" in out and not Path("executed").exists()


@live
def test_replay_accepts_relative_parent_packet_written_by_verify(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexample_replay import replay_counterexample

    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")

    rc, out = _replay_cli(capsys, case_id, "../packet.json")
    project = Path.cwd()
    elsewhere = tmp_path / "elsewhere" / "deeper"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    direct = replay_counterexample(
        project, Path("../packet.json"), case_id, 30.0, 65536
    )

    assert (rc, out["status"], out["actual"]) == (1, "reproduced", 0)
    assert direct.status == "reproduced"


@live
def test_relative_parent_replay_reports_a_repaired_function(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("calc.py").write_text(GOOD)

    rc, out = _replay_cli(capsys, case_id, "../packet.json")

    assert (rc, out["status"]) == (0, "satisfied")


@live
def test_relative_replay_still_refuses_symlinked_packets(tmp_path, monkeypatch, capsys):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    (tmp_path / "alias.json").symlink_to(tmp_path / "packet.json")
    before = (tmp_path / "packet.json").read_bytes()

    refused = _refused(capsys, case_id, "../alias.json")

    assert refused
    assert (tmp_path / "packet.json").read_bytes() == before


@live
def test_parent_step_through_a_symlinked_directory_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "packet.json")
    elsewhere = tmp_path / "elsewhere" / "inner"
    elsewhere.mkdir(parents=True)
    shutil.copyfile("packet.json", elsewhere.parent / "packet.json")
    Path("linked").symlink_to(elsewhere)

    refused = _refused(capsys, case_id, "linked/../packet.json")

    assert refused


@live
def test_parent_step_after_a_real_directory_is_accepted(tmp_path, monkeypatch, capsys):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("real").mkdir()

    rc, out = _replay_cli(capsys, case_id, "real/../../packet.json")

    assert (rc, out["status"]) == (1, "reproduced")


@live
def test_parent_step_through_a_sibling_symlink_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("sibling").mkdir()
    Path("alias").symlink_to("sibling")

    refused = _refused(capsys, case_id, "alias/../../packet.json")

    assert refused


@live
def test_parent_step_after_a_regular_file_is_refused(tmp_path, monkeypatch, capsys):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")

    refused = _refused(capsys, case_id, "calc.py/../../packet.json")

    assert refused


@live
def test_parent_step_after_a_missing_directory_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")

    refused = _refused(capsys, case_id, "missing/../../packet.json")

    assert refused


@live
@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: -1)() == 0,
    reason="root bypasses search permission",
)
def test_parent_step_after_an_unsearchable_directory_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("closed").mkdir()
    Path("closed").chmod(0o000)
    try:
        refused = _refused(capsys, case_id, "closed/../../packet.json")
    finally:
        Path("closed").chmod(0o700)

    assert refused


@live
def test_nested_sibling_symlink_before_a_parent_step_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("real/sibling").mkdir(parents=True)
    shutil.copyfile(tmp_path / "packet.json", "real/packet.json")
    Path("real/alias").symlink_to("sibling")

    refused = _refused(capsys, case_id, "real/alias/../packet.json")

    assert refused


@live
def test_absolute_packet_path_with_a_parent_step_is_accepted(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    Path("real").mkdir()
    packet = str(tmp_path / "project" / "real" / ".." / ".." / "packet.json")

    rc, out = _replay_cli(capsys, case_id, packet)

    assert (rc, out["status"]) == (1, "reproduced")


@live
def test_directory_symlink_earlier_in_the_path_is_refused(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "packet.json")
    Path("sibling/inner").mkdir(parents=True)
    Path("alias").symlink_to("sibling")

    refused = _refused(capsys, case_id, "alias/inner/../../packet.json")

    assert refused


@live
@pytest.mark.parametrize("suffix", ["/", "/."])
def test_packet_path_used_as_a_directory_is_refused(
    tmp_path, monkeypatch, capsys, suffix
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")

    refused = _refused(capsys, case_id, "../packet.json" + suffix)

    assert refused


@live
@pytest.mark.parametrize("form", ["relative", "absolute"])
def test_core_replay_refuses_a_cancelled_sibling_symlink(
    tmp_path, monkeypatch, capsys, form
):
    from maid_runner.core.counterexample_replay import replay_counterexample

    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    project = Path.cwd()
    Path("sibling").mkdir()
    Path("alias").symlink_to("sibling")
    _arm_import_canary()
    packet = Path("alias/../../packet.json")
    if form == "absolute":
        packet = project / packet
    elsewhere = tmp_path / "elsewhere" / "deeper"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)

    with pytest.raises(ValueError):
        replay_counterexample(project, packet, case_id, 30.0, 65536)

    assert not (project / "executed").exists()


@live
def test_relative_hard_linked_packet_is_refused(tmp_path, monkeypatch, capsys):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    os.link(tmp_path / "packet.json", tmp_path / "second.json")

    refused = _refused(capsys, case_id, "../packet.json")

    assert refused


@live
def test_packet_changed_during_relative_replay_is_rejected(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    packet = tmp_path / "packet.json"
    Path("calc.py").write_text(
        "import json\n"
        f"_path = {str(packet)!r}\n"
        "_data = json.load(open(_path))\n"
        "_section = _data['counterexamples']\n"
        "_section['records'] = []\n"
        "_section['omitted'] = 1\n"
        "open(_path, 'w').write(json.dumps(_data))\n"
        "open('executed', 'w').close()\n" + BAD
    )

    rc, out = _replay_cli(capsys, case_id, "../packet.json")

    from maid_runner.core.counterexamples import read_counterexamples

    assert rc == 2 and "error" in out
    assert Path("executed").exists()
    assert read_counterexamples(packet) == ()


def _packet_in_real_sibling(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    shutil.copyfile(tmp_path / "packet.json", tmp_path / "real" / "packet.json")
    (tmp_path / "packet.json").unlink()
    (tmp_path / "alias").symlink_to("real")


@live
def test_packet_below_a_real_parent_directory_is_accepted(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    _packet_in_real_sibling(tmp_path)

    rc, out = _replay_cli(capsys, case_id, "../real/packet.json")

    assert (rc, out["status"]) == (1, "reproduced")


@live
def test_symlinked_directory_after_the_parent_step_is_refused(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.core.counterexample_replay import replay_counterexample

    _replay_project(tmp_path / "project", monkeypatch)
    case_id = _verify_relative_packet(capsys, "../packet.json")
    _packet_in_real_sibling(tmp_path)

    refused = _refused(capsys, case_id, "../alias/packet.json")
    with pytest.raises(ValueError):
        replay_counterexample(
            Path.cwd(), Path("../alias/packet.json"), case_id, 30.0, 65536
        )

    assert refused and not Path("executed").exists()


@live
def test_verify_cli_blocks_a_deleted_contract_with_the_faulty_function(
    tmp_path, monkeypatch, capsys
):
    _replay_project(tmp_path / "project", monkeypatch)
    manifest = Path("manifests/math.manifest.yaml")
    data = yaml.safe_load(manifest.read_text())
    del data["files"]["create"][0]["artifacts"][0]["contract"]
    manifest.write_text(yaml.safe_dump(data))

    rc = main(
        [
            "verify",
            "--no-changed-scope",
            "--require-plan-lock",
            "--require-red-evidence",
            "--json",
        ]
    )
    out = capsys.readouterr().out

    assert rc == 1 and "E702" in out
