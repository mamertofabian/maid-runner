"""Git filters of the measuring machine are not extra work of a runner."""

import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tools import measure_semantic_adoption as adoption

# The command of maid_runner.core.worktree, as strace prints it.
LOOKUP = (
    '["git", "--no-replace-objects", "--literal-pathspecs", '
    '"-c", "core.fsmonitor=false", "-c", "core.quotePath=false", '
    '"-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false", '
    '"-c", "log.showSignature=false", "check-attr", "-z", "--stdin", "filter"]'
)


def _starts(filters, *commands):
    ctx = SimpleNamespace(
        project=Path("/p"),
        stage=Path("/s"),
        snapshots={"candidate": Path("/r")},
        machine_filters=filters,
        launches=lambda calls, parents: {},
    )
    lines = ['1 execve("/v/python", ["python"], 0x0) = 0']
    for pid, argv in enumerate(commands, 2):
        lines += [
            f"1 vfork() = {pid}",
            # The first folder on PATH has no Git.
            f'{pid} execve("/v/git", {argv}, 0x0) = -1 ENOENT (No such file)',
            f'{pid} execve("/t/git", {argv}, 0x0) = 0',
            f"{pid} +++ exited with 0 +++",
        ]
    lines.append("1 +++ exited with 0 +++")
    workload = SimpleNamespace(active=())
    return adoption._count(ctx, workload, "candidate", lines, 0)[0]["process_starts"]


def test_only_the_lookup_that_machine_filters_cause_is_left_out():
    status = '["git", "status"]'
    named = '["git", "ls-files", "--", "check-attr.py"]'

    assert _starts(True, status, LOOKUP) == 2
    # Without such filters nothing outside the runner explains a lookup.
    assert _starts(False, status, LOOKUP) == 3
    # Every other start counts on every machine.
    assert _starts(True, status, named) == 3
    other = LOOKUP.replace('"filter"', '"text"')
    assert _starts(True, other) == 2
    assert _starts(True, other, LOOKUP) == 2
    # MAID looks once. A repeated lookup is work of the runner.
    assert _starts(True, status, LOOKUP, LOOKUP) == 3


@pytest.mark.parametrize(
    "setting, expected",
    [
        ("filter.lfs.process", True),
        ("filter.lfs.clean", True),
        ("filter.lfs.smudge", False),
        ("include.path", True),
        ("include.home", False),
        ("include.project", True),
        (None, False),
    ],
)
def test_machine_filters_come_from_the_system_settings_alone(
    tmp_path, monkeypatch, setting, expected
):
    git = shutil.which("git")
    system = tmp_path / "system"
    system.touch()
    if setting == "include.path":
        system.write_text("[include]\n\tpath = filters\n")
        (tmp_path / "filters").write_text('[filter "lfs"]\n\tprocess = true\n')
    elif setting == "include.home":
        system.write_text("[include]\n\tpath = ~/.gitconfig\n")
    elif setting:
        subprocess.run([git, "config", "--file", system, setting, "true"], check=True)
    # Runs of MAID have an empty home folder, so personal settings do not matter.
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text('[filter "own"]\n\tclean = true\n')
    shim = tmp_path / "bin/git"
    shim.parent.mkdir()
    # MAID drops all GIT_ variables, and so must the question about the machine.
    shim.write_text(
        '#!/bin/sh\n[ -z "$GIT_CONFIG_NOSYSTEM" ] || exit 1\n'
        f'GIT_CONFIG_SYSTEM="{system}" exec "{git}" "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    ctx = adoption._Context(tmp_path / "scratch", {"failures": []}, 1, False)

    if setting == "include.project":
        ctx.project.mkdir(parents=True)
        subprocess.run([git, "init", "-q", ctx.project], check=True)
        system.write_text(
            f'[includeIf "gitdir:{ctx.project}/.git"]\n\tpath = filters\n'
        )
        (tmp_path / "filters").write_text('[filter "lfs"]\n\tclean = true\n')

    assert ctx.machine_filters is expected
