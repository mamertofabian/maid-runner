import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from _shared_project import _RECORD, _ROOTS, _read, _snapshot, _write
from maid_runner.__version__ import __version__
from maid_runner.cli.commands._main import main
from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION

_OLD = "2026.12.21.10"


def _run(root, *args):
    out, err = io.StringIO(), io.StringIO()
    cwd = Path.cwd()
    try:
        os.chdir(root)
        with redirect_stdout(out), redirect_stderr(err):
            status = main(list(args))
        return status, out.getvalue(), err.getvalue()
    finally:
        os.chdir(cwd)


def _stamp(version):
    return {
        "metadata": {
            "instruction_payload_version": version,
            "maid_runner_version": "0.1.0",
        }
    }


def test_shared_skill_warning(tmp_path: Path) -> None:
    assert _run(tmp_path, "init", "--tool", "codex", "--tool", "antigravity")[0] == 0
    baseline = _run(tmp_path, "task", "status")
    assert baseline[0] == 0 and not baseline[2]
    record = _read(tmp_path / _RECORD)
    record["version"] = _OLD
    _write(tmp_path / _RECORD, record)
    assert _OLD in _run(tmp_path, "task", "status")[2]
    for tool in record["owners"]:
        path = tmp_path / _ROOTS[tool] / "manifest.json"
        _write(path, dict(_read(path), **_stamp(_OLD)))
    before = _snapshot(tmp_path)
    status, stdout, warning = _run(tmp_path, "task", "status")
    assert (status, stdout) == baseline[:2]
    assert len(warning.splitlines()) == 1
    for text in (
        "outdated",
        _OLD,
        "codex",
        "antigravity",
        __version__,
        INSTRUCTION_PAYLOAD_VERSION,
        "maid init --check",
    ):
        assert text in warning
    assert _snapshot(tmp_path) == before
    assert _run(tmp_path, "init", "--check")[0] == 1
    refresh = ("init", "--tool", "codex", "--force")
    assert _run(tmp_path, *refresh, "--dry-run")[0] == 0
    assert _snapshot(tmp_path) == before
    assert _run(tmp_path, *refresh)[0] == 0
    assert _run(tmp_path, "init", "--check")[0] == 0
    assert _run(tmp_path, "task", "status") == baseline


def test_legacy_skill_warning(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    args = ("plan", "status", "missing.manifest.yaml", "--project-root", str(project))
    baseline = _run(tmp_path, *args)
    assert not baseline[2]
    _write(project / _RECORD, b"{")
    for tool, folder in _ROOTS.items():
        path = project / folder / "manifest.json"
        _write(path, _stamp(_OLD))
        status, stdout, err = _run(tmp_path, *args)
        assert (status, stdout) == baseline[:2]
        assert tool in err and _OLD in err and "maid init --check" in err
        assert "project root" in err
        assert _OLD in _run(project, "validate")[2]
        _write(path, b"[]")


def test_quiet_skill_checks(tmp_path: Path) -> None:
    path = tmp_path / ".codex/manifest.json"
    for version in (
        INSTRUCTION_PAYLOAD_VERSION,
        "9999.01.01.1",
        "invalid\ntext",
        None,
        [],
        {},
    ):
        _write(path, _stamp(version))
        assert not _run(tmp_path, "task", "status")[2]
    _write(path, _stamp(_OLD))
    status, out, err = _run(tmp_path, "task", "status", "--json")
    assert status == 0 and json.loads(out) is not None and not err
    for args in (("validate", "--quiet"), ("init", "--check"), ("howto", "quickstart")):
        assert _OLD not in _run(tmp_path, *args)[2]
    if os.name != "nt":
        target = path.rename(tmp_path / "target")
        path.symlink_to(target)
        assert not _run(tmp_path, "task", "status")[2]
