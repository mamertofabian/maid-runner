import json

import pytest

from maid_runner.core.plan_lock import create_plan_lock, revise_plan_lock


def _project(root, *, extra_read=False, extra_command=False):
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_actual.py").write_text("def test_actual():\n    assert True\n")
    optional = "tests/test_optional.py"
    command = ["pytest", "tests/test_actual.py"]
    if extra_command:
        command.append(optional)
    files = {"scope": [{"path": optional, "reason": "Possible fixture update"}]}
    if extra_read:
        files["read"] = [optional]
    manifest = root / "task.manifest.yaml"
    manifest.write_text(
        json.dumps(
            dict(
                schema="2",
                goal="Check optional wiring",
                type="fix",
                files=files,
                validate=[command],
            )
        )
    )
    return manifest, tests / "test_optional.py"


def test_unused_scope_path_allows_lock_and_revision(tmp_path):
    manifest, _ = _project(tmp_path)
    first = create_plan_lock(manifest, tmp_path)
    revised = revise_plan_lock(first, manifest, tmp_path, "refresh")
    assert set(revised.test_hashes) == {"tests/test_actual.py"}
    assert revised.revision == 2


@pytest.mark.parametrize("declaration", ["extra_read", "extra_command"])
def test_independently_required_missing_test_still_blocks_lock(tmp_path, declaration):
    manifest, _ = _project(tmp_path, **{declaration: True})
    with pytest.raises(FileNotFoundError, match="test_optional.py"):
        create_plan_lock(manifest, tmp_path)


def test_existing_scope_test_remains_protected_on_revision(tmp_path):
    manifest, optional = _project(tmp_path)
    optional.write_text("def test_optional():\n    assert True\n")
    first = create_plan_lock(manifest, tmp_path)
    assert "tests/test_optional.py" in first.test_hashes
    optional.unlink()
    with pytest.raises(FileNotFoundError, match="test_optional.py"):
        revise_plan_lock(first, manifest, tmp_path, "refresh")


@pytest.mark.parametrize("retain_directory", [True, False])
def test_directory_scope_keeps_pinned_children_until_removed_from_the_contract(
    tmp_path, retain_directory
):
    manifest, child = _project(tmp_path)
    directory = child.parent / "optional"
    directory.mkdir()
    child = directory / child.name
    child.write_text("def test_optional():\n    assert True\n")
    contract = json.loads(manifest.read_text())
    contract["files"]["scope"] = [
        {"path": "tests/optional", "reason": "Fixture updates"}
    ]
    manifest.write_text(json.dumps(contract))
    lock = create_plan_lock(manifest, tmp_path)
    assert "tests/optional/test_optional.py" in lock.test_hashes
    child.unlink()
    directory.rmdir()
    if retain_directory:
        with pytest.raises(FileNotFoundError, match="test_optional.py"):
            revise_plan_lock(lock, manifest, tmp_path, "refresh")
    else:
        contract["files"]["scope"] = [
            {"path": "tests/optional_extra", "reason": "Other scope"}
        ]
        manifest.write_text(json.dumps(contract))
        revised = revise_plan_lock(
            lock, manifest, tmp_path, "retire optional test directory"
        )
        assert set(revised.test_hashes) == {"tests/test_actual.py"}


def test_absent_optional_child_with_a_file_in_place_of_its_parent(tmp_path):
    manifest, _ = _project(tmp_path)
    contract = json.loads(manifest.read_text())
    contract["files"]["scope"][0]["path"] = "retired/test_optional.py"
    manifest.write_text(json.dumps(contract))
    (tmp_path / "retired").write_text("replacement")
    first = create_plan_lock(manifest, tmp_path)
    assert set(revise_plan_lock(first, manifest, tmp_path, "refresh").test_hashes) == {
        "tests/test_actual.py"
    }
