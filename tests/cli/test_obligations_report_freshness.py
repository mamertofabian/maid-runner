"""Saved obligation reports stay fresh across shell bookkeeping differences and
interpreter symlink spellings, and stale when a real input changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from maid_runner.cli.commands._main import main

M = "manifests/gate.manifest.yaml"
SAVE = ["verify", "--summary", "--no-changed-scope", "--obligations", M, "--json"]
PYTEST = "-m pytest tests/test_gate.py -q"


def _write_project(root: Path, validate: list[str]) -> None:
    Path("manifests").mkdir()
    Path("src").mkdir()
    Path("tests").mkdir()
    Path("src/gate.py").write_text(
        "def gate() -> str:\n    value = 'ok'\n    return value\n"
    )
    Path("tests/test_gate.py").write_text(
        "from src.gate import gate\n\ndef test_gate():\n    assert gate() == 'ok'\n"
    )
    data = dict(
        schema="2",
        goal="Check gate",
        type="feature",
        files=dict(
            create=[
                dict(
                    path="src/gate.py",
                    artifacts=[
                        dict(kind="function", name="gate", args=[], returns="str")
                    ],
                )
            ],
            read=["tests/test_gate.py"],
        ),
        validate=validate,
    )
    Path(M).write_text(yaml.safe_dump(data))


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    _write_project(root, [f"python {PYTEST}"])
    return tmp_path


def _save(project: Path, capsys) -> tuple[Path, dict]:
    # Save and read in the same pytest phase: pytest rewrites PYTEST_CURRENT_TEST
    # between setup and call, and the report fingerprint covers the environment.
    assert main(SAVE) == 0
    output = capsys.readouterr().out
    path = project / "report.json"
    path.write_text(output)
    return path, json.loads(output)["obligations"]


def _read(capsys, path: Path) -> tuple[int, str]:
    from maid_runner.cli.commands._main import build_parser
    from maid_runner.cli.commands.obligations import cmd_obligations

    args = build_parser().parse_args(
        ["obligations", M, "--report", str(path), "--json"]
    )
    rc = cmd_obligations(args)
    return rc, capsys.readouterr().out


def _fresh(capsys, path: Path, saved: dict) -> bool:
    rc, out = _read(capsys, path)
    return rc == 0 and json.loads(out)["obligations"] == saved


def _stale(capsys, path: Path) -> bool:
    rc, out = _read(capsys, path)
    return rc == 2 and "Invalid" in out


def _bin(project: Path) -> Path:
    # A sibling of the measured project tree, which the fingerprint walks.
    directory = project / "bin"
    directory.mkdir(exist_ok=True)
    return directory


def _symlink_or_skip(link: Path, target: Path | str) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")


def _retarget(link: Path, target: Path) -> None:
    link.unlink()
    link.symlink_to(target)


def _interpreter_copy(project: Path, name: str, extra: bytes = b"") -> Path:
    """Build a runnable interpreter whose binary is a real file, not a symlink."""
    if os.name == "nt":
        pytest.skip("copied venv layout differs on Windows")
    target = _bin(project) / name
    venv = [sys.executable, "-m", "venv", "--copies", "--without-pip", str(target)]
    subprocess.run(venv, check=True, capture_output=True)
    executable = target / "bin" / "python"
    query = "import sysconfig; print(sysconfig.get_paths()['purelib'])"
    purelib = subprocess.check_output([str(executable), "-c", query], text=True)
    paths = [entry for entry in sys.path if entry and Path(entry).is_dir()]
    Path(purelib.strip(), "_parent_environment.pth").write_text("\n".join(paths))
    if extra:
        with executable.open("ab") as handle:
            handle.write(extra)
    return executable


def _set_or_clear(monkeypatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("saved_value", "read_value"),
    [("saved", "read"), (None, "read"), ("saved", None)],
    ids=["changed", "appears", "disappears"],
)
@pytest.mark.parametrize("name", ["SHLVL", "_", "OLDPWD"])
def test_report_stays_fresh_when_shell_bookkeeping_differs(
    project, monkeypatch, capsys, name, saved_value, read_value
):
    _set_or_clear(monkeypatch, name, saved_value)
    report, saved = _save(project, capsys)
    _set_or_clear(monkeypatch, name, read_value)

    fresh = _fresh(capsys, report, saved)

    assert fresh


@pytest.mark.parametrize(
    "name",
    [
        "MAID_GATE_MODE",
        "_GATE_MODE",
        "PWD",
        pytest.param(
            "shlvl",
            marks=pytest.mark.skipif(
                os.name == "nt", reason="environment names ignore case on Windows"
            ),
        ),
    ],
)
def test_report_is_stale_when_a_test_visible_variable_changes(
    project, monkeypatch, capsys, name
):
    monkeypatch.setenv(name, "saved")
    report, saved = _save(project, capsys)
    unchanged = _fresh(capsys, report, saved)
    monkeypatch.setenv(name, "changed")

    stale = _stale(capsys, report)

    assert unchanged and stale


def test_report_ignores_variables_removed_from_test_commands(
    project, monkeypatch, capsys
):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-q")
    report, saved = _save(project, capsys)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-ra")

    fresh = _fresh(capsys, report, saved)

    assert fresh


def test_shell_bookkeeping_variables_still_reach_test_commands(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    _write_project(root, [f"python {PYTEST}"])
    Path("tests/test_gate.py").write_text(
        "import os\nfrom src.gate import gate\n\ndef test_gate():\n"
        "    assert gate() == 'ok'\n"
        "    assert os.environ['SHLVL'] == 'level'\n"
        "    assert os.environ['_'] == 'launcher'\n"
        "    assert os.environ['OLDPWD'] == 'previous'\n"
    )
    for name, value in (("SHLVL", "level"), ("_", "launcher"), ("OLDPWD", "previous")):
        monkeypatch.setenv(name, value)

    rc = main(SAVE)

    assert rc == 0


def test_report_stays_fresh_under_a_symlinked_interpreter_path(
    project, monkeypatch, capsys
):
    report, saved = _save(project, capsys)
    alias = _bin(project) / "python-alias"
    _symlink_or_skip(alias, sys.executable)
    monkeypatch.setattr(sys, "executable", str(alias))

    fresh = _fresh(capsys, report, saved)

    assert fresh


def test_report_is_stale_when_an_interpreter_alias_is_retargeted(
    project, monkeypatch, capsys
):
    alias = _bin(project) / "python-alias"
    _symlink_or_skip(alias, sys.executable)
    twin = _bin(project) / "python-twin"
    twin.write_bytes(Path(sys.executable).resolve().read_bytes())
    monkeypatch.setattr(sys, "executable", str(alias))
    report, saved = _save(project, capsys)
    unchanged = _fresh(capsys, report, saved)
    _retarget(alias, twin)

    stale = _stale(capsys, report)

    assert unchanged and stale


def test_report_is_stale_for_another_environment_sharing_the_binary(
    project, tmp_path, monkeypatch, capsys
):
    report, saved = _save(project, capsys)
    alias = _bin(project) / "python-base"
    _symlink_or_skip(alias, sys.executable)
    other_prefix = tmp_path / "other-environment"
    other_prefix.mkdir()
    monkeypatch.setattr(sys, "executable", str(alias))
    monkeypatch.setattr(sys, "prefix", str(other_prefix))

    stale = _stale(capsys, report)

    assert stale


def test_report_stays_fresh_under_a_symlinked_prefix_path(project, monkeypatch, capsys):
    report, saved = _save(project, capsys)
    alias = _bin(project) / "prefix-alias"
    _symlink_or_skip(alias, sys.prefix)
    monkeypatch.setattr(sys, "prefix", str(alias))

    fresh = _fresh(capsys, report, saved)

    assert fresh


def test_report_is_stale_when_only_the_prefix_changes(
    project, tmp_path, monkeypatch, capsys
):
    report, saved = _save(project, capsys)
    unchanged = _fresh(capsys, report, saved)
    other_prefix = tmp_path / "other-environment"
    other_prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(other_prefix))

    stale = _stale(capsys, report)

    assert unchanged and stale


def test_report_is_stale_when_the_interpreter_changes_in_place(
    project, monkeypatch, capsys
):
    copy = _interpreter_copy(project, "copy")
    monkeypatch.setattr(sys, "executable", str(copy))
    report, saved = _save(project, capsys)
    unchanged = _fresh(capsys, report, saved)
    before = copy.stat()
    content = bytearray(copy.read_bytes())
    content[-1] ^= 0xFF
    copy.write_bytes(bytes(content))
    os.utime(copy, ns=(before.st_atime_ns, before.st_mtime_ns))

    stale = _stale(capsys, report)

    assert unchanged and stale


def test_report_is_stale_for_a_different_interpreter_file(project, monkeypatch, capsys):
    first = _interpreter_copy(project, "first")
    second = _interpreter_copy(project, "second")
    monkeypatch.setattr(sys, "executable", str(first))
    report, _ = _save(project, capsys)
    monkeypatch.setattr(sys, "executable", str(second))

    stale = _stale(capsys, report)

    assert first.read_bytes() == second.read_bytes() and stale


def _tool_script(directory: Path, name: str, marker: str) -> Path:
    script = directory / name
    script.write_text(f'#!/bin/sh\n# {marker}\nexec "{sys.executable}" "$@"\n')
    script.chmod(0o755)
    return script


def test_report_is_stale_when_validate_tool_symlinks_swap_targets(
    tmp_path, monkeypatch, capsys
):
    if os.name == "nt":
        pytest.skip("requires POSIX shell scripts")
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    _write_project(root, [f"python {PYTEST}", f"python3 {PYTEST}"])
    plain = _tool_script(_bin(tmp_path), "plain", "aaaaa")
    marked = _tool_script(_bin(tmp_path), "marked", "bbbbb")
    tools = _bin(tmp_path) / "tools"
    tools.mkdir()
    _symlink_or_skip(tools / "python", plain)
    _symlink_or_skip(tools / "python3", marked)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    report, saved = _save(tmp_path, capsys)
    unchanged = _fresh(capsys, report, saved)
    _retarget(tools / "python", marked)
    _retarget(tools / "python3", plain)

    stale = _stale(capsys, report)

    assert unchanged and stale


def test_report_saved_and_read_with_the_same_interpreter_is_fresh(project, capsys):
    report, saved = _save(project, capsys)

    fresh = _fresh(capsys, report, saved)

    assert fresh
