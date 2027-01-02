import json
import os
from pathlib import Path
import sys
import pytest
import yaml
from maid_runner.cli.commands._main import main

live = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="requires supervision",
)
M = "manifests/math.manifest.yaml"
LOCK = ".maid/plan-locks/math.lock.json"
SRC = "calc.py"
TEST = "test_calc.py"
BAD = "def maximum(a: int,b: int)->int:\n    return 0 if a==42 else max(a,b)\n"
GOOD = "def maximum(a: int,b: int)->int:\n    return max(a,b)\n"
TEST_BODY = "from calc import maximum\n\ndef test_examples():\n    assert maximum(1,2)==2 and maximum(3,2)==3\n"
VERIFY = ["verify", "--no-changed-scope", "--json"]


def _project(
    root,
    monkeypatch,
    generated=False,
    approved=True,
    lock=True,
    full=False,
    count=1,
    trust=False,
):
    root.mkdir(exist_ok=True)
    monkeypatch.chdir(root)
    Path("manifests").mkdir()
    bounds = {"a": dict(min=42, max=42), "b": dict(min=10, max=10)}
    if full:
        bounds = {k: dict(min=0, max=255) for k in "ab"}
    rules = [
        dict(
            id="lower-a" if not i else f"also-{i:02}" + "x" * 52,
            expression="result >= a",
        )
        for i in range(count)
    ]
    c = dict(domains=bounds, ensures=rules)
    if approved:
        c["counterexample_inputs"] = True
    if generated:
        bounds["b"] = dict(min=-100, max=-5)
        c.update(
            strategy="generated",
            generation=dict(seed=11, examples=3, max_attempts=10, shrink_steps=25),
        )
    a = dict(
        kind="function",
        name="maximum",
        args=[dict(name=n, type="int") for n in "ab"],
        returns="int",
        contract=c,
    )
    d = dict(
        schema="2",
        type="feature",
        goal="check maximum",
        files=dict(create=[dict(path=SRC, artifacts=[a])], read=[TEST]),
        validate=["python -m pytest test_calc.py -q"],
    )
    if trust:
        d["assumptions"] = [
            dict(id="fake", dependency="bank", guarantee="settled", evidence="mocked")
        ]
    Path(M).write_text(yaml.safe_dump(d))
    Path(TEST).write_text(TEST_BODY)
    Path(SRC).write_text(BAD.replace("return 0 if a==42 else max(a,b)", "return -1"))
    if lock:
        assert main(["plan", "lock", M]) == 0
    Path(SRC).write_text(BAD)
    return root.parent / (root.name + ".json")


def _verify(packet):
    assert main(VERIFY + ["--packet", str(packet)]) == 1
    return json.loads(packet.read_text())


def _records(packet):
    return _verify(packet)["counterexamples"]["records"]


@live
def test_exhaustive_first_failure_and_singleton_have_distinct_scoped_ids(
    tmp_path, monkeypatch
):
    from maid_runner.core.counterexamples import Counterexample, read_counterexamples
    from maid_runner.core.types import SemanticContract
    from maid_runner.core.manifest import load_manifest

    ids = set()
    for full, inputs in ((True, (42, 0)), (False, (42, 10))):
        path = _project(tmp_path / str(full), monkeypatch, full=full)
        contract: SemanticContract = (
            load_manifest(M).files_create[0].artifacts[0].contract
        )
        assert contract.counterexample_inputs is True
        (record,) = _records(path)
        (item,) = read_counterexamples(path)
        assert (
            isinstance(item, Counterexample)
            and item.counterexample_id == record["counterexample_id"]
        )
        ids.add(item.counterexample_id)
        assert (
            item.manifest_path,
            item.file_path,
            item.function_name,
            item.property_id,
        ) == (M, SRC, "maximum", "lower-a")
        assert (
            item.project_id
            and item.source_digest
            and item.lock_digest
            and item.contract_digest
            and item.obligation_id
        )
        assert (
            item.witness.inputs == inputs
            and item.witness.actual == 0
            and item.redaction_reason is None
        )
        assert (
            item.method == "exhaustive"
            and item.backend_version
            and item.role == "original"
        )
        assert not any(
            v in json.dumps(record) for v in (str(tmp_path), "result >= a", "pytest")
        )
    assert len(ids) == 2


@live
def test_generated_original_and_minimized_cases_reproduce_before_export(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch, generated=True)
    items = _records(path)
    assert [r["role"] for r in items] == ["original", "minimized"]
    assert [r["witness"]["inputs"] for r in items] == [[42, -100], [42, -5]]
    assert all(
        r["method"] == "generated" and r["witness"]["reason"] == "violation"
        for r in items
    )
    assert items[0]["counterexample_id"] != items[1]["counterexample_id"]


@live
def test_changed_source_or_flaky_results_never_become_replayable(tmp_path, monkeypatch):
    from maid_runner.core.counterexamples import collect_counterexamples
    from maid_runner.cli.commands.verify import run_verify

    _project(tmp_path, monkeypatch)
    flag = tmp_path.parent / (tmp_path.name + ".flip")
    Path(SRC).write_text(
        BAD.replace(
            "    return",
            f"    from pathlib import Path\n    marker=Path({str(flag)!r})\n    if a==42 and marker.exists():return a\n    if a==42:marker.touch()\n    return",
        )
    )
    run = run_verify("manifests", tmp_path)
    rows = collect_counterexamples(tmp_path, run, 10.0, 4096)
    assert rows and rows[0].witness is None and rows[0].redaction_reason
    Path(SRC).write_text(GOOD)
    assert not any(
        r.witness for r in collect_counterexamples(tmp_path, run, 10.0, 4096)
    )


@live
def test_packet_capture_runs_only_on_explicit_failed_verification(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch)
    marker = _marker(tmp_path)
    assert main(VERIFY) == 1 and marker.read_text() == "x"
    assert main(["obligations", M]) == 1 and marker.read_text() == "x"
    assert (
        main(VERIFY + ["--profile", "agent-retry"]) == 1 and marker.read_text() == "xx"
    )
    assert _records(path)[0]["witness"] and marker.read_text() == "xxxx"


@live
def test_missing_approval_or_lock_redacts_inputs_and_results(tmp_path, monkeypatch):
    for i, (approved, locked) in enumerate(((False, True), (True, False))):
        path = _project(tmp_path / str(i), monkeypatch, approved=approved, lock=locked)
        marker = _marker(tmp_path)
        (item,) = _records(path)
        assert marker.read_text() == "x"
        assert (
            item["redaction_reason"]
            and item["witness"] is None
            and "inputs" not in item
        )


@live
def test_typed_ids_distinguish_boolean_integer_roles_and_owners(tmp_path, monkeypatch):
    from maid_runner.core.counterexamples import read_counterexamples

    path = _project(tmp_path, monkeypatch)
    packet = _verify(path)
    original = packet["counterexamples"]["records"][0]
    assert original == _records(path)[0]
    for field, value in (
        ("project_id", "other"),
        ("manifest_path", "manifests/peer.manifest.yaml"),
        ("role", "minimized"),
        ("witness", dict(original["witness"], actual=False)),
    ):
        packet["counterexamples"]["records"] = [dict(original, **{field: value})]
        path.write_text(json.dumps(packet))
        with pytest.raises(ValueError):
            read_counterexamples(path)


@live
def test_malformed_duplicate_and_mismatched_records_are_rejected(tmp_path, monkeypatch):
    from maid_runner.core.counterexamples import read_counterexamples
    from maid_runner.core.failure_packet import (
        clear_failure_packet,
        write_failure_packet,
    )

    path = _project(tmp_path, monkeypatch)
    good = _verify(path)
    item = good["counterexamples"]["records"][0]
    for records in (
        [item, item],
        [dict(item, unexpected=True)],
        [dict(item, property_id="other")],
        [dict(item, witness=None)],
    ):
        bad = dict(
            good,
            counterexamples=dict(
                good["counterexamples"], records=records, total=len(records)
            ),
        )
        path.write_text(json.dumps(bad))
        before = path.read_bytes()
        with pytest.raises(ValueError):
            read_counterexamples(path)
        with pytest.raises(ValueError):
            clear_failure_packet(path)
        with pytest.raises(ValueError):
            write_failure_packet(good, path)
        assert path.read_bytes() == before
    path.write_text('{"exit_code":1,' + json.dumps(good)[1:])
    with pytest.raises(ValueError):
        read_counterexamples(path)


@live
def test_serialized_budget_discloses_omissions_without_orphaning_minimized_cases(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch, generated=True, count=32)
    packet = _verify(path)
    section = packet.pop("counterexamples")
    assert (
        len(path.read_bytes())
        - len((json.dumps(packet, indent=2, sort_keys=True) + "\n").encode())
        <= 32768
    )
    assert (
        0
        < len(section["records"])
        == section["total"] - section["omitted"]
        < section["total"]
    )
    owners = set()
    for r in section["records"]:
        if r["role"] == "original":
            owners.add(r["obligation_id"])
        else:
            assert r["obligation_id"] in owners


@live
def test_legacy_policy_and_trust_sections_round_trip_and_clear_safely(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch, trust=True)
    packet = _verify(path)
    assert packet["trust_boundaries"]["declarations"][0]["id"] == "fake"
    assert packet["requirements"] and packet["counterexamples"]
    Path(SRC).write_text(GOOD)
    assert main(VERIFY + ["--packet", str(path)]) == 0
    cleared = json.loads(path.read_text())
    assert (
        cleared["exit_code"] == 0
        and "trust_boundaries" not in cleared
        and "counterexamples" not in cleared
        and "requirements" not in cleared
    )


@live
def test_protected_packet_paths_preserve_original_bytes_on_refusal(
    tmp_path, monkeypatch
):
    from maid_runner.core.counterexamples import read_counterexamples

    path = _project(tmp_path, monkeypatch)
    _verify(path)
    before = path.read_bytes()
    alias = tmp_path.parent / (tmp_path.name + ".alias")
    for link in (os.link, os.symlink):
        link(path, alias)
        with pytest.raises((OSError, ValueError)):
            read_counterexamples(alias)
        assert path.read_bytes() == before
        alias.unlink()


@live
def test_missing_or_invalid_red_blocks_reproduction_and_replayable_export(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch)
    lock = json.loads(Path(LOCK).read_text())
    for invalid in (None, {"red": True}):
        Path(LOCK).write_text(json.dumps(dict(lock, red_evidence=invalid)))
        marker = _marker(tmp_path)
        (item,) = _records(path)
        assert marker.read_text() == "x"
        assert item["redaction_reason"] and item["witness"] is None

    Path(LOCK).write_text(json.dumps(lock))
    Path(TEST).write_text(TEST_BODY + "\ndef test_added(): assert True\n")
    marker = _marker(tmp_path)
    assert _records(path)[0]["witness"] is None and marker.read_text() == "x"


def _marker(tmp_path):
    marker = tmp_path.parent / (tmp_path.name + ".seen")
    Path(SRC).write_text(
        BAD.replace(
            "    return",
            f"    if a==42:\n        with open({str(marker)!r},'a') as stream: stream.write('x')\n    return",
        )
    )
    marker.unlink(missing_ok=True)
    return marker


@live
def test_approval_requires_all_declared_pins_and_current_red_commands(
    tmp_path, monkeypatch
):
    for mode in ("missing-pin", "wrong-command"):
        root = tmp_path / mode
        p = _project(root, monkeypatch, lock=False)
        data = yaml.safe_load(Path(M).read_text())
        extra = Path("test_more.py")
        extra.write_text("def test_more(): assert True\n")
        data["files"]["read"].append(str(extra))
        data["validate"][0] += " test_more.py"
        Path(M).write_text(yaml.safe_dump(data))
        Path(SRC).write_text(
            BAD.replace("return 0 if a==42 else max(a,b)", "return -1")
        )
        assert main(["plan", "lock", M]) == 0
        lock = json.loads(Path(LOCK).read_text())
        assert set(lock["test_hashes"]) == {TEST, str(extra)}
        if mode == "missing-pin":
            del lock["test_hashes"][str(extra)]
            extra.write_text("def test_more(): assert 2>1\n")
        else:
            del lock["_manifest_contract"]
            lock["red_evidence"]["commands"][0]["command"] = "other-command"
        Path(LOCK).write_text(json.dumps(lock))
        marker = _marker(root)
        (item,) = _records(p)
        assert item["witness"] is None and item["redaction_reason"]
        assert marker.read_text() == "x"


@live
def test_malformed_lock_replaces_stale_cleartext_with_a_redacted_record(
    tmp_path, monkeypatch
):
    path = _project(tmp_path, monkeypatch)
    assert _records(path)[0]["witness"]["inputs"] == [42, 10]
    Path(LOCK).write_text("{malformed")
    marker = _marker(tmp_path)
    (item,) = _records(path)
    assert item["witness"] is None and item["redaction_reason"] == "not-approved"
    assert marker.read_text() == "x"


@live
def test_budget_expiry_blocks_cached_reproduction_and_further_approval(
    tmp_path, monkeypatch
):
    import time
    from maid_runner.cli.commands.verify import run_verify
    from maid_runner.core.counterexamples import collect_counterexamples

    _project(tmp_path, monkeypatch, count=3)
    marker = _marker(tmp_path)
    result = run_verify("manifests", tmp_path)
    marker.unlink()
    clock = time.monotonic
    with monkeypatch.context() as changed:
        changed.setattr(
            time, "monotonic", lambda: clock() + (120 if marker.exists() else 0)
        )
        rows = collect_counterexamples(tmp_path, result, 60, 4096)
    assert marker.read_text() == "x"
    assert len(rows) == 3 and all(
        r.witness is None and r.redaction_reason == "budget-exhausted" for r in rows
    )
    Path(LOCK).write_text("{bad")
    rows = collect_counterexamples(tmp_path, result, 1e-12, 4096)
    assert len(rows) == 3 and all(
        r.redaction_reason == "budget-exhausted" for r in rows
    )
