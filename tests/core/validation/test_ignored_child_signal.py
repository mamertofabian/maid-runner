"""Supervise commands for a caller that ignores SIGCHLD.

An ignored SIGCHLD survives exec. The kernel then reaps children by itself and
their exit codes are lost. Each check runs in its own process, so that the
disposition of the test runner stays untouched.
"""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="The descendant-owning command supervisor is Linux-specific",
)
ROOT = Path(__file__).resolve().parents[3]

_CALLER = """
import json, os, signal, sys
from pathlib import Path
from maid_runner.core._test_command_execution import _run_test_command
code, timeout, limit, ignore = json.loads(sys.argv[1])
signal.signal(signal.SIGCHLD, signal.SIG_IGN if ignore else signal.SIG_DFL)
before = signal.getsignal(signal.SIGCHLD)
Path("caller").write_text(str(os.getpid()))
extra = {} if limit is None else {"output_limit_bytes": limit}
result = _run_test_command(
    (sys.executable, "-c", code),
    cwd=Path.cwd(),
    timeout=timeout,
    require_descendant_ownership=True,
    **extra,
)
unchanged = signal.getsignal(signal.SIGCHLD) == before
print(json.dumps([result.exit_code, unchanged]))
"""


def _run(root, code, timeout=20, limit=None, ignore=True):
    run = subprocess.run(
        [sys.executable, "-c", _CALLER, json.dumps([code, timeout, limit, ignore])],
        cwd=root,
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr[-1500:]
    code, unchanged = json.loads(run.stdout)
    assert unchanged, "the caller's own disposition must be left alone"
    return code


@pytest.mark.parametrize("limit", [None, 65536])
def test_failed_commands_keep_their_exit_code(tmp_path, limit):
    assert _run(tmp_path, "raise SystemExit(7)", limit=limit) == 7
    assert _run(tmp_path, "pass", limit=limit) == 0


def test_commands_killed_by_a_signal_report_the_same_code(tmp_path):
    code = "import os,signal;os.kill(os.getpid(),signal.SIGKILL)"
    assert _run(tmp_path, code, ignore=False) == -signal.SIGKILL
    assert _run(tmp_path, code) == -signal.SIGKILL


def test_the_supervisor_itself_restores_an_inherited_disposition(tmp_path):
    """Leave out the caller. Only the supervisor can repair what it inherits."""
    from maid_runner.core._test_command_execution import _COMMAND_SUPERVISOR_SOURCE

    become = (
        "import os,signal,sys;signal.signal(signal.SIGCHLD,signal.SIG_IGN);"
        "os.execv(sys.executable,[sys.executable,'-c',*sys.argv[1:]])"
    )
    status = tmp_path / "status"
    target = [sys.executable, "-c", "raise SystemExit(7)"]
    subprocess.run(
        [sys.executable, "-c", become, _COMMAND_SUPERVISOR_SOURCE, status, *target],
        cwd=tmp_path,
        env=dict(os.environ),
        capture_output=True,
        timeout=60,
    )
    assert json.loads(status.read_text()) == {"returncode": 7}


def test_the_caller_ignores_the_signal_while_the_command_runs(tmp_path):
    # Changing the caller for the duration of a command would affect its other
    # children, so the running command looks at the caller from outside.
    code = (
        "import signal;from pathlib import Path;"
        "status=Path('/proc',Path('caller').read_text(),'status').read_text();"
        "mask=int(status.split('SigIgn:')[1].split()[0],16);"
        "raise SystemExit(9 if mask>>(signal.SIGCHLD-1)&1 else 8)"
    )
    assert _run(tmp_path, code) == 9
    assert _run(tmp_path, code, ignore=False) == 8


def test_timeouts_and_output_limits_keep_their_own_codes(tmp_path):
    assert _run(tmp_path, "import time;time.sleep(60)", timeout=2) == -1
    assert _run(tmp_path, "print('x'*70000)", limit=65536) == -3


def test_commands_can_read_the_exit_codes_of_their_own_children(tmp_path):
    nested = (
        "import subprocess,sys;"
        "sys.exit(subprocess.call([sys.executable,'-c','raise SystemExit(5)']))"
    )
    assert _run(tmp_path, nested) == 5


def test_background_children_are_still_stopped(tmp_path):
    code = (
        "import subprocess,sys;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
        "start_new_session=True,stdout=subprocess.DEVNULL);"
        "open('pid','w').write(str(p.pid));sys.exit(3)"
    )
    assert _run(tmp_path, code) == 3
    assert not Path("/proc", (tmp_path / "pid").read_text()).exists()
