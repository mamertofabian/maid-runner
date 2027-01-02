"""Supervise commands on kernels built without per-task procfs children files.

Hiding those files reproduces such a kernel on any Linux host. The supervisor
then runs unchanged, so each check observes real processes.
"""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from maid_runner.core import _test_command_execution as execution

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="The descendant-owning command supervisor is Linux-specific",
)

_HIDE = """
import builtins, os
_real_open, _real_exists = builtins.open, os.path.exists
def _hidden(path):
    return isinstance(path, (str, bytes, os.PathLike)) and os.fsdecode(path).endswith('/children')
def _open(path, *args, **kwargs):
    if _hidden(path):
        raise FileNotFoundError(path)
    return _real_open(path, *args, **kwargs)
builtins.open = _open
os.path.exists = lambda path: not _hidden(path) and _real_exists(path)
"""
_DENY = """
import os
_real_listdir = os.listdir
def _listdir(path='.'):
    if os.fspath(path) == '/proc':
        raise PermissionError('global procfs enumeration denied')
    return _real_listdir(path)
os.listdir = _listdir
"""
_STUBBORN = (
    "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
    "print('ready',flush=True);time.sleep(60)"
)


@pytest.fixture(params=["hidden", "native"])
def kernel(request, monkeypatch):
    _supervise(monkeypatch, _HIDE if request.param == "hidden" else "")


def _supervise(monkeypatch, prelude):
    source = prelude + execution._COMMAND_SUPERVISOR_SOURCE
    monkeypatch.setattr(execution, "_COMMAND_SUPERVISOR_SOURCE", source)


_OMIT = """
import os
_listing = os.listdir
def _omitting(path='.'):
    names = _listing(path)
    if os.fspath(path) != '/proc' or not os.path.exists('pids'):
        return names
    with open('pids') as stream:
        hidden = stream.read().split()
    return [name for name in names if name not in hidden]
os.listdir = _omitting
"""


def _run(root, body, timeout=20, limit=None):
    """Run a target that records every process it starts before it returns."""
    script = root / "target.py"
    script.write_text(
        "import os,subprocess,sys,threading,time\n"
        "def start(detached, code=" + repr(_STUBBORN) + "):\n"
        "    p = subprocess.Popen([sys.executable,'-c',code], start_new_session=detached,\n"
        "                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)\n"
        "    p.stdout.readline()\n"
        "    with open('pids','a') as f: f.write(str(p.pid)+'\\n')\n" + body
    )
    return execution._run_test_command(
        (sys.executable, str(script)),
        cwd=root,
        timeout=timeout,
        require_descendant_ownership=True,
        output_limit_bytes=limit,
    )


def _survivors(root, expected):
    """List recorded processes that outlived the command, then remove them."""
    pids = [int(p) for p in (root / "pids").read_text().split()]
    assert len(pids) == expected
    alive = [p for p in pids if Path(f"/proc/{p}").exists()]
    for pid in alive:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
    return alive


def test_clean_exit_reaps_every_background_child(kernel, tmp_path):
    result = _run(tmp_path, "start(False)\nstart(True)\nprint('done')\n")
    assert _survivors(tmp_path, 2) == []
    assert result.exit_code == 0 and result.stdout == "done\n"


def test_failed_exit_keeps_its_code_and_reaps_children(kernel, tmp_path):
    result = _run(tmp_path, "start(True)\nsys.exit(7)\n")
    assert _survivors(tmp_path, 1) == [] and result.exit_code == 7


def test_timeout_reaps_children_of_other_threads(kernel, tmp_path):
    body = "threading.Thread(target=start,args=(True,)).start()\ntime.sleep(60)\n"
    result = _run(tmp_path, body, timeout=3)
    assert _survivors(tmp_path, 1) == [] and result.exit_code == -1


def test_orphaned_grandchildren_are_adopted_and_reaped(kernel, tmp_path):
    body = (
        "if os.fork() == 0:\n"
        "    os.setsid(); start(True); os._exit(0)\n"
        "os.wait()\n"
    )
    result = _run(tmp_path, body)
    assert _survivors(tmp_path, 1) == [] and result.exit_code == 0


def test_unrelated_processes_are_left_running(kernel, tmp_path):
    other = subprocess.Popen(
        [sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True
    )
    try:
        assert _run(tmp_path, "start(True)\n").exit_code == 0
        assert _survivors(tmp_path, 1) == [] and other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_commands_without_leftovers_never_enumerate_all_processes(
    monkeypatch, tmp_path
):
    _supervise(monkeypatch, _HIDE + _DENY)
    result = _run(tmp_path, "print('done')\n")
    assert result.exit_code == 0 and result.stdout == "done\n"


def test_undiscoverable_children_never_count_as_a_clean_exit(monkeypatch, tmp_path):
    _supervise(monkeypatch, _HIDE + _DENY)
    started = time.monotonic()
    result = _run(tmp_path, "start(True)\n")
    assert _survivors(tmp_path, 1)
    assert result.exit_code == -2 and "descendant" in result.stderr
    assert time.monotonic() - started < 15


def test_children_missing_from_the_listing_are_not_a_clean_exit(monkeypatch, tmp_path):
    _supervise(monkeypatch, _HIDE + _OMIT)
    result = _run(tmp_path, "start(True)\n")
    assert _survivors(tmp_path, 1)
    assert result.exit_code == -2 and "descendant" in result.stderr


def test_bounded_output_commands_also_reap_children(kernel, tmp_path):
    assert _run(tmp_path, "start(True)\n", limit=1024).exit_code == 0
    assert _survivors(tmp_path, 1) == []
    (tmp_path / "pids").unlink()
    flood = "start(True)\nprint('x' * 5000, flush=True)\ntime.sleep(60)\n"
    assert _run(tmp_path, flood, limit=1024).exit_code == -3
    assert _survivors(tmp_path, 1) == []


def test_target_is_stopped_even_when_descendants_cannot_be_listed(
    monkeypatch, tmp_path
):
    _supervise(monkeypatch, _HIDE + _DENY)
    body = (
        "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "open('pids','w').write(str(os.getpid()))\n"
        "print('x' * 5000, flush=True)\ntime.sleep(60)\n"
    )
    for limit in (None, 1024):
        result = _run(tmp_path, body, timeout=2, limit=limit)
        assert _survivors(tmp_path, 1) == []
        assert result.exit_code == -2 and "descendant" in result.stderr
