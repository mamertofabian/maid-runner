"""The command supervisor on kernels without /proc/<pid>/task/<tid>/children.

Linux provides that file only with CONFIG_PROC_CHILDREN.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from maid_runner.core._test_command_execution import _COMMAND_SUPERVISOR_SOURCE

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the supervisor needs Linux"
)

# Every open passes this hook, so the kernel of the test machine does not matter.
WITHOUT_CHILDREN_FILES = """
import os, sys
def _path(value):
    return os.path.normpath(os.fsdecode(value)) if value is not None else ''
def _hide(event, args):
    if event == 'open' and _path(args[0]).endswith('/children'):
        raise FileNotFoundError(2, 'No such file or directory', args[0])
sys.addaudithook(_hide)
"""

# A process can end between the listing of /proc and the reading of its state.
VANISHING_PROCESSES = """
def _vanish(event, args):
    if event == 'open' and _path(args[0]) == '/proc/1/stat':
        raise ProcessLookupError(3, 'No such process', args[0])
    if event == 'open' and _path(args[0]) == '/proc/2/stat':
        raise FileNotFoundError(2, 'No such file or directory', args[0])
sys.addaudithook(_vanish)
_all = os.listdir
os.listdir = lambda path: [*_all(path), '1', '2'] if _path(path) == '/proc' else _all(path)
"""

WITHOUT_PROCESS_LIST = """
def _deny(event, args):
    if event in ('os.listdir', 'os.scandir') and _path(args[0]) == '/proc':
        raise PermissionError(13, 'Permission denied', args[0])
sys.addaudithook(_deny)
"""

INCOMPLETE_PROCESS_LIST = """
_listdir = os.listdir
os.listdir = lambda path: ['1', 'self'] if _path(path) == '/proc' else _listdir(path)
"""

# Starts a chain of processes, each in its own session, each ignoring SIGTERM.
# Their names hold characters that make /proc/<pid>/stat hard to read.
DETACHED_CHAIN = """
import ctypes, os, pathlib, signal, subprocess, sys, time
folder, depth = pathlib.Path(sys.argv[1]), int(sys.argv[2])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if depth:
    subprocess.Popen([sys.executable, __file__, str(folder), str(depth - 1)],
                     start_new_session=True)
    while not (folder / f'pid-{depth - 1}').exists():
        time.sleep(0.01)
ctypes.CDLL(None).prctl(15, b') R 1 \\xff (', 0, 0, 0)
partial = folder / f'partial-{depth}'
partial.write_text(str(os.getpid()))
partial.rename(folder / f'pid-{depth}')
if depth < 2 or sys.argv[3] == 'stay':
    time.sleep(60)
sys.exit(5)
"""


@pytest.fixture
def supervise(tmp_path):
    """Start the supervisor. It cannot outlive the test, even if it hangs."""
    started = []

    def start(prefix, *command):
        process = subprocess.Popen(
            (
                sys.executable,
                "-c",
                WITHOUT_CHILDREN_FILES + prefix + _COMMAND_SUPERVISOR_SOURCE,
                str(tmp_path / "status.json"),
                *command,
            ),
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
    _end_survivors(tmp_path)


def _chain(tmp_path, last):
    script = tmp_path / "chain.py"
    script.write_text(DETACHED_CHAIN)
    return sys.executable, str(script), str(tmp_path), "2", last


def _status(tmp_path):
    return json.loads((tmp_path / "status.json").read_text())


def _end_survivors(tmp_path):
    """End every process of the chain that still runs and return its depth."""
    survivors = []
    for depth in range(3):
        recorded = tmp_path / f"pid-{depth}"
        if not recorded.exists():
            continue
        pid = int(recorded.read_text())
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            continue
        # Empty for a zombie, and different if the process ID was used again.
        if os.fsencode(tmp_path / "chain.py") in command:
            os.kill(pid, signal.SIGKILL)
            survivors.append(depth)
    return survivors


def _terminate_when_ready(process, tmp_path):
    deadline = time.monotonic() + 30
    while not (tmp_path / "pid-2").exists() and time.monotonic() < deadline:
        if process.poll() is not None:
            break
        time.sleep(0.02)
    process.terminate()
    process.wait(timeout=15)


@pytest.mark.parametrize(
    "process_list", ["", VANISHING_PROCESSES], ids=["complete", "vanishing"]
)
def test_descendants_of_a_finished_command_are_ended(tmp_path, supervise, process_list):
    process = supervise(process_list, *_chain(tmp_path, "leave"))
    process.wait(timeout=15)

    assert _end_survivors(tmp_path) == []
    assert _status(tmp_path) == {"returncode": 5}


def test_descendants_of_a_terminated_command_are_ended(tmp_path, supervise):
    process = supervise("", *_chain(tmp_path, "stay"))
    _terminate_when_ready(process, tmp_path)

    assert _end_survivors(tmp_path) == []
    assert _status(tmp_path) == {"returncode": -1}


@pytest.mark.parametrize(
    "process_list",
    [WITHOUT_PROCESS_LIST, INCOMPLETE_PROCESS_LIST],
    ids=["unreadable", "incomplete"],
)
def test_leftover_process_that_cannot_be_found_is_an_error(
    tmp_path, supervise, process_list
):
    process = supervise(process_list, *_chain(tmp_path, "stay"))
    _terminate_when_ready(process, tmp_path)

    # The command itself (depth 2) is known, so it is ended in any case.
    assert 2 not in _end_survivors(tmp_path)
    assert "could not prove descendant ownership" in _status(tmp_path)["error"]


def test_finished_command_with_a_leftover_that_cannot_be_found_is_an_error(
    tmp_path, supervise
):
    process = supervise(WITHOUT_PROCESS_LIST, *_chain(tmp_path, "leave"))
    process.wait(timeout=15)

    assert "could not prove descendant ownership" in _status(tmp_path)["error"]


def test_command_without_leftovers_does_not_list_all_processes(tmp_path, supervise):
    process = supervise(
        WITHOUT_PROCESS_LIST, sys.executable, "-c", "raise SystemExit(4)"
    )
    process.wait(timeout=15)

    assert _status(tmp_path) == {"returncode": 4}
