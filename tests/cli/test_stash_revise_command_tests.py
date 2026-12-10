"""Command-selected behavioral tests and untracked baselines during Git stash revision."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from maid_runner.cli.commands._main import build_parser
from maid_runner.cli.commands.plan import cmd_plan_lock, cmd_plan_revise
from maid_runner.core.plan_lock import default_plan_lock_path
from maid_runner.validators.registry import ValidatorRegistry
from tests.core.test_rust_cargo_support import _RustValidator

_MODULE = "hooks/guard.py"
_TEST = "tests/test_guard.py"
_IMPLEMENTED = "VALUE = 2\n"
_BEHAVIOR = (
    "from pathlib import Path\n\n"
    "def test_guard_value():\n"
    "    assert Path('hooks/guard.py').is_file(), 'guard source missing'\n"
    "    from hooks import guard\n"
    "    assert getattr(guard, 'VALUE', None) == 2\n"
)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=MAID", "-c", "user.email=test@example.invalid", *args],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    ).stdout


def _args(root: Path, operation: str, *options: str):
    return build_parser().parse_args(
        [
            "plan",
            operation,
            str(root / "manifests/guard.manifest.yaml"),
            "--project-root",
            str(root),
            *options,
        ]
    )


@pytest.fixture
def locked_project(tmp_path: Path) -> Path:
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks/__init__.py").write_text("")
    (tmp_path / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    (tmp_path / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "Track package before guard implementation")
    (tmp_path / "manifests").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / _MODULE).write_text('"""Outbox guard."""\n')
    (tmp_path / _TEST).write_text(_BEHAVIOR)
    (tmp_path / "manifests/guard.manifest.yaml").write_text(
        'schema: "2"\ngoal: Check the guard value\ntype: fix\n'
        'created: "2026-12-10T10:00:00Z"\n'
        "files:\n  create:\n"
        f"    - path: {_MODULE}\n      artifacts:\n"
        "        - {kind: attribute, name: VALUE, of: module, type: int}\n"
        f"validate:\n  - uv run --no-cache pytest {_TEST} -q\n"
    )
    assert cmd_plan_lock(_args(tmp_path, "lock")) == 0
    lock = json.loads(default_plan_lock_path(tmp_path, "guard").read_text())
    assert _TEST in lock["test_hashes"]
    assert lock["red_evidence"]["commands"][0]["classification"] == "red"
    (tmp_path / _MODULE).write_text(_IMPLEMENTED)
    return tmp_path


def _revise(root: Path, *options: str) -> int:
    args = _args(
        root,
        "revise",
        "--reason",
        "Review guard value",
        "--stash-implementation",
        *options,
    )
    return cmd_plan_revise(args)


def test_revise_keeps_current_command_test_and_refuses_unrelated_test(
    locked_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = locked_project
    manifest = root / "manifests/guard.manifest.yaml"
    new_test = "tests/test_reviewed_guard.py"
    manifest.write_text(manifest.read_text().replace(_TEST, new_test))
    (root / new_test).write_text(_BEHAVIOR)
    lock_path = default_plan_lock_path(root, "guard")
    before = lock_path.read_bytes()

    assert _revise(root) == 2
    refusal = capsys.readouterr().err
    assert _TEST in refusal and new_test not in refusal
    assert lock_path.read_bytes() == before
    (root / _TEST).unlink()

    assert _revise(root) == 0
    lock = json.loads(lock_path.read_text())
    assert lock["revision"] == 2
    assert set(lock["test_hashes"]) == {new_test}
    command = lock["red_evidence"]["commands"][0]
    assert command["classification"] == "red"
    assert "AssertionError: guard source missing" in command["output_tail"]
    assert (root / new_test).read_text() == _BEHAVIOR
    assert (root / _MODULE).read_text() == _IMPLEMENTED
    assert _git(root, "stash", "list") == ""


def test_revise_rejects_command_test_changed_during_capture(
    locked_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = locked_project
    test_file = root / _TEST
    test_file.write_text(
        _BEHAVIOR.replace(
            "    assert Path(",
            '    Path(__file__).write_text("def test_updated():\\n    assert True\\n")\n'
            "    assert Path(",
        )
    )
    lock_path = default_plan_lock_path(root, "guard")
    before = lock_path.read_bytes()

    assert _revise(root) == 2
    assert "changed the manifest or behavioral tests" in capsys.readouterr().err
    assert lock_path.read_bytes() == before
    assert (root / _MODULE).read_text() == _IMPLEMENTED
    assert _git(root, "stash", "list") == ""


def test_revise_explains_untracked_stub_and_restores_after_collection_failure(
    locked_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = locked_project
    reviewed = "from hooks import guard\n\ndef test_guard_value():\n    assert guard.VALUE == 3\n"
    (root / _TEST).write_text(reviewed)
    lock_path = default_plan_lock_path(root, "guard")
    before = lock_path.read_bytes()

    assert _revise(root, "--allow-sibling-dirty") == 1
    diagnostic = capsys.readouterr().err
    guidance, _, result = diagnostic.partition("did not capture valid red evidence")
    assert _MODULE in guidance and "untracked" in guidance and "stub" in guidance
    assert "plain plan revise" in guidance
    assert "exit 2" in result and "ImportError" in result
    assert lock_path.read_bytes() == before
    assert (root / _MODULE).read_text() == _IMPLEMENTED
    assert (root / _TEST).read_text() == reviewed
    assert _git(root, "stash", "list") == ""


@pytest.mark.skipif(shutil.which("cargo") is None, reason="requires Cargo metadata")
@pytest.mark.parametrize("inline_test", [False, True])
@pytest.mark.parametrize("read_listed", [False, True])
def test_revise_preserves_command_selected_cargo_test_and_lock_integrity(
    locked_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    inline_test: bool,
    read_listed: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = locked_project
    registry = ValidatorRegistry.with_builtin_validators()
    registry.register(_RustValidator)
    monkeypatch.setattr(
        ValidatorRegistry, "with_builtin_validators", classmethod(lambda cls: registry)
    )
    (root / "src").mkdir()
    (root / "checks").mkdir()
    (root / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n'
        '[[test]]\nname = "custom"\npath = "checks/custom.rs"\n'
    )
    (root / ".git/info/exclude").write_text("/target/\n/Cargo.lock\n")
    source = root / "src/lib.rs"
    baseline = "pub fn value() -> u8 { 1 }\n"
    if inline_test:
        baseline += "#[test] fn works() { assert!(value() > 0); }\n"
    source.write_text(baseline)
    _git(root, "add", "src/lib.rs", "Cargo.toml")
    _git(root, "commit", "-qm", "Track crate and mixed source baseline")
    implemented = baseline.replace("{ 1 }", "{ 2 }")
    source.write_text(implemented)
    custom_test = "checks/custom.rs"
    (root / custom_test).write_text(
        "#[test] fn checks() { assert_eq!(demo::value(), 1); }\n"
    )
    manifest = root / "manifests/guard.manifest.yaml"
    read_context = f"  read: [{custom_test}]\n" if read_listed else ""
    manifest.write_text(
        manifest.read_text().replace(
            "validate:",
            read_context
            + "  scope:\n    - {path: src/lib.rs, reason: Change crate behavior}\nvalidate:",
        )
        + "  - cargo test --offline --test custom\n"
    )

    lock_path = default_plan_lock_path(root, "guard")
    before = lock_path.read_bytes()
    result = _revise(root)
    if inline_test:
        assert result == 2
        assert "src/lib.rs" in capsys.readouterr().err
        assert lock_path.read_bytes() == before
    else:
        assert result == 0
        lock = json.loads(lock_path.read_text())
        assert set(lock["test_hashes"]) == {_TEST, custom_test}
        assert [cmd["exit_code"] for cmd in lock["red_evidence"]["commands"]] == [1, 0]
    assert source.read_text() == implemented
    assert _git(root, "stash", "list") == ""
