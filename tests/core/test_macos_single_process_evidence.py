"""Run real worker commands with a simulated external sandbox on Linux."""

import contextlib
import os
import signal
import subprocess
import sys
import time

import pytest

from maid_runner.core import _test_command_execution as execution

from maid_runner.core._runtime_command_executor import SubprocessRuntimeCommandExecutor
from maid_runner.core.knockout import KnockoutCommandExecutor, run_knockout_batch
from maid_runner.core.manifest import load_manifest
from maid_runner.core.runtime_evidence import grouped_evidence_preflight

_NATIVE = sys.platform == "darwin"
_CMD = (sys.executable, "-m", "pytest", "-q", "test_demo.py")


def _fake_sandbox(directory, mode="normal"):
    """Model sandbox-exec at the process boundary, including signal exits."""
    launcher = directory / "sandbox-exec"
    launcher.write_text('#!/bin/sh\nexec "$3" -IS "$0.py" "$@"\n')
    launcher.chmod(0o700)
    (directory / "sandbox-exec.py").write_text(
        f"mode = {mode!r}\n"
        + r"""
import os, signal, sys
from pathlib import Path

assert sys.argv[1] == "-p"
assert "deny process-fork" in sys.argv[2] and "send-signal SIGKILL" in sys.argv[2]
args = sys.argv[3:]
if "test_demo.py" in args:
    Path(__file__).with_suffix(".launched").touch()
    if mode == "reject":
        sys.exit("sandbox launch rejected")
elif isinstance(mode, int):
    Path(__file__).with_suffix(".probed").touch()
    if mode < 0:
        os.kill(os.getpid(), -mode)
    sys.exit(mode)

index = args.index("-c") + 1
args[index] = (
    "import os,sys\n"
    "sys.addaudithook(lambda event,args: os.kill(os.getpid(),9) "
    "if event in ('os.fork','os.posix_spawn') else None)\n"
    + args[index]
)
os.execv(args[0], args)
"""
    )
    return launcher


def _install_sandbox(monkeypatch, launcher):
    monkeypatch.setattr(sys, "platform", "darwin")
    prefix = getattr(execution, "_DARWIN_SANDBOX", ())
    monkeypatch.setattr(
        execution, "_DARWIN_SANDBOX", (str(launcher), *prefix[1:]), raising=False
    )


@pytest.fixture
def sandbox(monkeypatch, tmp_path_factory):
    if not _NATIVE:
        _install_sandbox(monkeypatch, _fake_sandbox(tmp_path_factory.mktemp("sandbox")))


@pytest.mark.parametrize(
    "body,code",
    [
        ("assert os.getenv('DEMO') == 'yes' and not os.getenv('REMOVE_ME')", 0),
        ("assert False", 1),
        ("os.kill(os.getpid(),9)", -9),
    ],
)
def test_worker_status(sandbox, tmp_path, monkeypatch, body, code):
    monkeypatch.setenv("REMOVE_ME", "true")
    (tmp_path / "test_demo.py").write_text(
        "import os\ndef test_demo():\n    " + body + "\n"
    )
    result = KnockoutCommandExecutor().execute(
        _CMD, tmp_path, "demo", {"DEMO": "yes"}, ("REMOVE_ME",)
    )
    assert result.exit_code == code, result.stderr
    assert result.command == _CMD and result.manifest_slug == "demo"
    if code < 0:
        assert "sandbox" in result.stderr.lower()
    else:
        assert ("passed" if not code else "failed") in result.stdout


def test_exact_coverage(sandbox, tmp_path):
    (tmp_path / "demo.py").write_text("def work():\n    return 42\n")
    (tmp_path / "test_demo.py").write_text(
        "from demo import work\ndef test_demo(): assert work()==42\n"
    )
    record = SubprocessRuntimeCommandExecutor().execute(
        ("-q", "test_demo.py"), {str(tmp_path / "demo.py")}, tmp_path, 20
    )
    assert record.returncode == 0, record.stderr
    assert record.execution_data


@pytest.mark.parametrize("status", [1, 0, -9])
def test_unproved_sandbox_never_runs_tests(monkeypatch, tmp_path, status):
    launcher = _fake_sandbox(tmp_path, status)
    _install_sandbox(monkeypatch, launcher)
    result = KnockoutCommandExecutor().execute(_CMD, tmp_path, "demo")
    assert launcher.with_suffix(".probed").exists()
    assert not launcher.with_suffix(".launched").exists()
    assert result.exit_code == -2
    assert "sandbox" in result.stderr.lower()


def test_wrapper_fails_closed(sandbox, tmp_path):
    result = KnockoutCommandExecutor().execute(("sh", "-c", "exit 1"), tmp_path, "demo")
    assert result.exit_code == -2 and "descendant ownership" in result.stderr


def test_darwin_exact_only(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    for mode in ("exact", "derived"):
        assert not grouped_evidence_preflight(tmp_path, mode)


def _project(tmp_path):
    (tmp_path / "demo.py").write_text("def work():\n    return 42\n")
    (tmp_path / "test_demo.py").write_text(
        "from demo import work\ndef test_demo(): assert work()==42\n"
    )
    path = tmp_path / "manifests" / "demo.manifest.yaml"
    path.parent.mkdir()
    path.write_text(
        """schema: '2'
goal: Check work
type: feature
created: '2026-12-22T00:00:00Z'
files:
  edit:
  - path: demo.py
    artifacts:
    - {kind: function, name: work}
  read: [test_demo.py]
validate:
- python -m pytest -q test_demo.py
"""
    )
    return load_manifest(path)


def test_no_persistent_evidence(sandbox, tmp_path, monkeypatch):
    from maid_runner.core._artifact_coverage_cache import _store_artifact_coverage_cache
    from maid_runner.core.artifact_coverage import run_artifact_coverage

    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    manifest = _project(tmp_path)
    report = run_artifact_coverage(manifest, tmp_path)
    assert report.success, report.errors
    _store_artifact_coverage_cache(
        tmp_path,
        report,
        manifest_dir="manifests",
        pytest_workers=None,
        manifest_paths=None,
    )
    assert not list((tmp_path / ".maid/cache").glob("artifact-coverage*/*.json"))
    for _ in range(2):
        result = run_knockout_batch((manifest,), tmp_path)[manifest.source_path]
        assert result.success, result.errors
        assert not result.results[0].cache_hit
    assert not list((tmp_path / ".maid/cache").glob("knockout*/*.json"))


@pytest.mark.skipif(not _NATIVE, reason="real Darwin sandbox")
def test_native_spawn_is_infrastructure_failure(tmp_path):
    (tmp_path / "test_demo.py").write_text(
        "import subprocess\ndef test_demo(): subprocess.run(['/usr/bin/true'])\n"
    )
    result = KnockoutCommandExecutor().execute(_CMD, tmp_path, "demo")
    assert result.exit_code == -signal.SIGKILL


def test_failed_launcher_is_not_a_detected_mutation(monkeypatch, tmp_path):
    launcher = _fake_sandbox(tmp_path, "reject")
    _install_sandbox(monkeypatch, launcher)
    result = KnockoutCommandExecutor().execute(_CMD, tmp_path, "demo")
    assert launcher.with_suffix(".launched").exists()
    assert result.exit_code == -2
    assert "sandbox" in result.stderr.lower()


def test_coverage_timeout_discards_evidence(sandbox, tmp_path):
    (tmp_path / "test_demo.py").write_text(
        "import time\ndef test_demo(): time.sleep(20)\n"
    )
    record = SubprocessRuntimeCommandExecutor().execute(
        ("-q", "test_demo.py"), {str(tmp_path / "test_demo.py")}, tmp_path, 1
    )
    assert record.returncode == -1
    assert "timed out" in record.stderr
    assert not record.execution_data


_COORDINATOR = """
import os, signal, subprocess, sys
from pathlib import Path
from maid_runner.core.artifact_coverage import run_artifact_coverage_batch
from maid_runner.core import _test_command_execution as execution
from maid_runner.core.knockout import KnockoutCommandExecutor, run_knockout_batch
from maid_runner.core.manifest import load_manifest

root, launcher, mode, signum = sys.argv[1:]
root = Path(root)
manifest = load_manifest(root / "manifests/demo.manifest.yaml")
if launcher:
    sys.platform = "darwin"
    prefix = getattr(execution, "_DARWIN_SANDBOX", ())
    execution._DARWIN_SANDBOX = (launcher, *prefix[1:])
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
if mode == "launch":
    # Deliver the signal after the OS child exists but before Popen returns.
    original = subprocess.Popen.__init__
    def interrupt_launch(self, args, *pos, **kw):
        original(self, args, *pos, **kw)
        if "test_demo.py" in args:
            print("launched", flush=True)
            os.kill(os.getpid(), int(signum))
    subprocess.Popen.__init__ = interrupt_launch
try:
    if mode in ("main", "launch"):
        KnockoutCommandExecutor().execute(
            (sys.executable, "-m", "pytest", "-q", "test_demo.py"), root, "demo"
        )
    elif mode == "coverage":
        run_artifact_coverage_batch((manifest,), root, jobs=2, max_processes=2)
    else:
        run_knockout_batch((manifest,), root, jobs=2, max_processes=2, no_cache=True)
except KeyboardInterrupt:
    assert int(signum) == signal.SIGINT
except SystemExit as exc:
    assert int(signum) == signal.SIGTERM and exc.code == 128 + signal.SIGTERM
else:
    raise AssertionError("coordinator did not receive cancellation")

# Check before this parent exits. An orphan or zombie can otherwise disappear
# during interpreter shutdown and hide a missing wait().
try:
    child = os.waitpid(-1, os.WNOHANG)
except ChildProcessError:
    print("reaped")
else:
    raise AssertionError(f"worker still running or unreaped: {child}")
"""


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize(
    "mode", ["main", "thread", "thread_exec", "launch", "coverage"]
)
def test_parent_only_cancellation_reaps_worker(tmp_path, monkeypatch, mode, signum):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    _project(root)
    ready = tmp_path / "ready"
    # Write readiness from the replacement interpreter, after exec has
    # discarded every thread and signal handler belonging to pytest.
    wait = (
        "import os, pathlib, time, signal; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(ready)!r}).write_text(str(os.getpid())); "
        "time.sleep(30)"
    )
    if mode == "thread_exec":
        wait = f"os.execv(sys.executable, [sys.executable, '-IS', '-c', {wait!r}])"
    (root / "test_demo.py").write_text(
        f"import os, sys\ndef test_wait():\n    {wait}\n"
    )
    launcher = "" if _NATIVE else str(_fake_sandbox(tmp_path))
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            _COORDINATOR,
            str(root),
            launcher,
            mode,
            str(int(signum)),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as parent:
        try:
            if mode == "launch":
                stdout, stderr = parent.communicate(timeout=10)
                assert parent.returncode == 0, stderr
                assert "launched" in stdout and "reaped" in stdout
                return
            deadline = time.monotonic() + 20
            while not (ready.exists() and ready.read_text()):
                if parent.poll() is not None:
                    pytest.fail(
                        f"coordinator exited before readiness: {parent.communicate()}"
                    )
                assert time.monotonic() < deadline, "worker did not become ready"
                time.sleep(0.02)
            pid = int(ready.read_text())
            parent.send_signal(signum)
            stdout, stderr = parent.communicate(timeout=5)
            assert parent.returncode == 0, stderr
            assert "reaped" in stdout
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
        except BaseException:
            # Bound cleanup even if the regression leaves the child alive.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(parent.pid, signal.SIGKILL)
            raise
