"""Subprocess execution for resolved maid test commands."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Union

from maid_runner.core.result import TestRunResult
from maid_runner.core.types import TestStream


_COMMAND_SUPERVISOR_SOURCE = r"""
import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

status_path = sys.argv[1]
command = sys.argv[2:]
budget = None
if sys.flags.isolated and command[0] == '--bounded-output':
    budget = int(command[1])
    command = command[2:]
child = None
if hasattr(signal, 'SIGCHLD'):
    # An ignored SIGCHLD survives exec. The kernel would then reap children by
    # itself, and their exit codes would read as 0.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)

def direct_children(parent):
    task_root = '/proc/' + str(parent) + '/task'
    try:
        task_entries = os.listdir(task_root)
    except FileNotFoundError:
        # The process exited while its owned tree was being traversed. Any
        # surviving child is reparented to this subreaper and appears in the
        # next root scan during cleanup.
        return set()
    except OSError as exc:
        raise RuntimeError('could not prove descendant ownership') from exc
    children = set()
    for task_entry in task_entries:
        try:
            task_id = int(task_entry)
        except ValueError as exc:
            raise RuntimeError('could not prove descendant ownership') from exc
        if task_id <= 0:
            raise RuntimeError('could not prove descendant ownership')
        path = task_root + '/' + task_entry + '/children'
        try:
            with open(path, encoding='utf-8') as stream:
                payload = stream.read()
        except FileNotFoundError:
            # The task exited after enumeration. Its live children are
            # reparented and become visible from a subsequent root scan.
            continue
        except OSError as exc:
            raise RuntimeError('could not prove descendant ownership') from exc
        for entry in payload.split():
            try:
                child = int(entry)
            except ValueError as exc:
                raise RuntimeError('could not prove descendant ownership') from exc
            if child <= 0:
                raise RuntimeError('could not prove descendant ownership')
            children.add(child)
    return children

def has_children():
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return False
    return True

def scanned_descendants():
    # Kernels without CONFIG_PROC_CHILDREN have no per-task children files.
    # Every orphan is adopted by this subreaper, so the kernel's own answer
    # that it has no child proves that no descendant remains. Nothing else
    # can reap a direct child while this single thread scans.
    if not has_children():
        return set()
    children = {}
    try:
        entries = os.listdir('/proc')
    except OSError as exc:
        raise RuntimeError('could not prove descendant ownership') from exc
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open('/proc/' + entry + '/stat', 'rb') as stream:
                payload = stream.read()
        except OSError:
            # It exited, or belongs to another user. A hidden descendant
            # cannot pass as clean: it stays a child in the check above.
            continue
        try:
            parent = int(payload[payload.rindex(b')') + 1:].split()[1])
        except (ValueError, IndexError) as exc:
            raise RuntimeError('could not prove descendant ownership') from exc
        children.setdefault(parent, set()).add(int(entry))
    found = set()
    pending = [os.getpid()]
    while pending:
        direct = children.get(pending.pop(), set()) - found
        found.update(direct)
        pending.extend(direct)
    if not found:
        raise RuntimeError('could not find a surviving descendant')
    return found

own_task = '/proc/' + str(os.getpid()) + '/task/' + str(os.getpid())
per_task_children = os.path.exists(own_task + '/children')

def descendants(parent):
    if not per_task_children:
        return scanned_descendants()
    found = set()
    pending = [parent]
    while pending:
        current = pending.pop()
        for child in direct_children(current):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found

def signal_all(sig):
    pids = descendants(os.getpid())
    groups = set()
    if child is not None:
        pids.add(child.pid)
    for pid in pids:
        try:
            groups.add(os.getpgid(pid))
        except (OSError, ProcessLookupError):
            pass
    own_group = os.getpgrp()
    for group in groups:
        if group != own_group:
            try:
                os.killpg(group, sig)
            except (OSError, ProcessLookupError):
                pass
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (OSError, ProcessLookupError):
            pass

def reap():
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid <= 0:
            return

def cleanup():
    signal_all(signal.SIGTERM)
    deadline = time.monotonic() + 0.25
    while time.monotonic() < deadline and descendants(os.getpid()):
        reap()
        time.sleep(0.01)
    signal_all(signal.SIGKILL)
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        reap()
        if not descendants(os.getpid()):
            break
        # A child can be reparented to the subreaper after the first KILL
        # wave. Rescan and signal until cleanup is positively acknowledged.
        signal_all(signal.SIGKILL)
        time.sleep(0.01)
    else:
        raise RuntimeError('could not prove descendant cleanup')
    reap()

def stop_target():
    # The target leads its own session and is known without any listing.
    if child is None or child.returncode is not None:
        return
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        try:
            if os.waitpid(child.pid, os.WNOHANG)[0]:
                return
        except ChildProcessError:
            return
        time.sleep(0.01)

def finish():
    # A child that cannot be found or stopped must not look like a clean exit.
    try:
        cleanup()
    except Exception as exc:
        stop_target()
        with open(status_path, 'w', encoding='utf-8') as stream:
            json.dump({'error': 'could not prove descendant cleanup: ' + str(exc)}, stream)
        sys.exit(0)

def terminate(_signum, _frame):
    try:
        cleanup()
        payload = {'returncode': -1}
    except Exception as exc:
        stop_target()
        payload = {'error': 'could not prove descendant cleanup: ' + str(exc)}
    with open(status_path, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream)
    os._exit(124)

if os.name == 'posix' and sys.platform.startswith('linux'):
    try:
        if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
            raise OSError('could not enable per-command child subreaper')
    except Exception as exc:
        with open(status_path, 'w', encoding='utf-8') as stream:
            json.dump({'error': str(exc)}, stream)
        sys.exit(0)

try:
    descendants(os.getpid())
except Exception as exc:
    with open(status_path, 'w', encoding='utf-8') as stream:
        json.dump({'error': 'could not prove descendant ownership: ' + str(exc)}, stream)
    sys.exit(0)

signal.signal(signal.SIGTERM, terminate)
try:
    creation = {'start_new_session': True} if os.name != 'nt' else {
        'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP
    }
    stdout_file = subprocess.PIPE if budget is not None else tempfile.TemporaryFile()
    stderr_file = subprocess.STDOUT if budget is not None else tempfile.TemporaryFile()
    child = subprocess.Popen(
        command,
        stdout=stdout_file,
        stderr=stderr_file,
        **creation,
    )
except Exception as exc:
    with open(status_path, 'w', encoding='utf-8') as stream:
        json.dump({'error': str(exc)}, stream)
    sys.exit(0)

if budget is not None:
    # Consume both streams without buffering target output. The caller
    # receives only a fixed status and an independent evidence file.
    import select
    returncode = None
    while True:
        ready, _, _ = select.select([child.stdout], [], [], 0.05)
        if not ready:
            if child.poll() is not None:
                break
            continue
        chunk = child.stdout.read1(65536)
        if not chunk:
            break
        budget -= len(chunk)
        if budget < 0:
            returncode = -3
            break
    if returncode is None:
        returncode = child.wait()
    finish()
else:
    returncode = child.wait()
    finish()
    stdout_file.seek(0)
    stderr_file.seek(0)
    sys.stdout.buffer.write(stdout_file.read())
    sys.stderr.buffer.write(stderr_file.read())
with open(status_path, 'w', encoding='utf-8') as stream:
    json.dump({'returncode': returncode}, stream)
sys.exit(0)
"""


_strict_validation_for_tests: ContextVar[bool] = ContextVar(
    "maid_strict_validation_for_tests",
    default=False,
)
_strict_validation_process_lock = threading.Lock()
_strict_validation_process_depth = 0


@contextmanager
def _strict_validation_test_environment(
    enabled: bool,
    *,
    process_wide: bool = False,
) -> Iterator[None]:
    global _strict_validation_process_depth

    context_token = _strict_validation_for_tests.set(enabled)
    if enabled and process_wide:
        with _strict_validation_process_lock:
            _strict_validation_process_depth += 1
    try:
        if process_wide:
            yield
        else:
            with _darwin_worker_scope():
                yield
    finally:
        if enabled and process_wide:
            with _strict_validation_process_lock:
                _strict_validation_process_depth -= 1
        _strict_validation_for_tests.reset(context_token)


def _inherited_strict_validation() -> bool:
    if _strict_validation_for_tests.get():
        return True
    with _strict_validation_process_lock:
        return _strict_validation_process_depth > 0


def _strict_validation_test_active() -> bool:
    return _inherited_strict_validation()


_DARWIN_SANDBOX = (
    "/usr/bin/sandbox-exec",
    "-p",
    "(version 1)(allow default)(deny process-fork (with send-signal SIGKILL))",
)
# Only the main thread receives process signals. Share pending cancellation
# with its workers until the enclosing pool has joined.
_darwin_scope_active = False
_darwin_cancelled: int | None = None


@contextmanager
def _darwin_worker_scope() -> Iterator[None]:
    global _darwin_scope_active, _darwin_cancelled
    if (
        sys.platform != "darwin"
        or threading.current_thread() is not threading.main_thread()
        or _darwin_scope_active
    ):
        yield
        return

    previous = {}

    def cancel(signum, frame):
        # Raising here can interrupt Popen between spawning the child and
        # returning the handle. Let the owner reap before propagating.
        global _darwin_cancelled
        _darwin_cancelled = signum

    try:
        _darwin_scope_active = True
        for sig, default in (
            (signal.SIGINT, signal.default_int_handler),
            (signal.SIGTERM, signal.SIG_DFL),
        ):
            if signal.getsignal(sig) == default:
                previous[sig] = signal.signal(sig, cancel)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _darwin_scope_active = False
        pending = _darwin_cancelled
        _darwin_cancelled = None
        if pending == signal.SIGTERM:
            raise SystemExit(128 + pending)
        if pending == signal.SIGINT:
            raise KeyboardInterrupt


def _sandbox_process(
    argv: tuple[str, ...],
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.CompletedProcess[str]:
    if _darwin_cancelled:
        raise RuntimeError("batch cancelled")
    # Keep ownership in MAID even during interpreter startup or execv.
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        pass_fds=pass_fds,
    ) as proc:
        try:
            while not _darwin_cancelled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                try:
                    stdout, stderr = proc.communicate(timeout=min(remaining, 0.1))
                except subprocess.TimeoutExpired:
                    continue
                return subprocess.CompletedProcess(
                    argv, proc.returncode, stdout, stderr
                )
            raise RuntimeError("batch cancelled")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


_DARWIN_BOOTSTRAP = r"""
import os, runpy, sys
import pytest

status_fd = int(sys.argv[1])
os.set_inheritable(status_fd, False)
module = sys.argv[2]
sys.argv = sys.argv[2:]

# Observe pytest itself without changing the caller's plugin environment.
# Interpreter and plugin startup failures can also return exit 1.
class Outcomes:
    failed = False

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed = True

outcomes = Outcomes()
original_main = pytest.main
original_console = pytest.console_main

def observed_main(args=None, plugins=None):
    pytest.main = original_main
    pytest.console_main = original_console
    status = original_main(args, plugins=[outcomes, *(plugins or ())])
    if status == pytest.ExitCode.OK:
        os.write(status_fd, b"pass")
    elif status == pytest.ExitCode.TESTS_FAILED and outcomes.failed:
        os.write(status_fd, b"failed")
    return status

if module == "coverage":
    # The generated runner calls main, while coverage run -m pytest uses console_main.
    pytest.main = pytest.console_main = observed_main
    runpy.run_module("coverage", run_name="__main__", alter_sys=True)
else:
    sys.exit(observed_main(sys.argv[1:]))
"""


def _check_darwin_sandbox() -> None:
    """Reject policy parse errors, catchable denials and death before startup."""
    for action, expected in (
        ("pass", 0),
        ("if os.fork() == 0: os._exit(0)\nos.wait()", -signal.SIGKILL),
        (
            "os.waitpid(os.posix_spawn('/usr/bin/true', ['true'], {}), 0)",
            -signal.SIGKILL,
        ),
    ):
        probe = _sandbox_process(
            (
                *_DARWIN_SANDBOX,
                sys.executable,
                "-IS",
                "-c",
                "import os\nprint('ready', flush=True)\n" + action,
            ),
            cwd="/",
            env={},
            timeout=5,
        )
        if probe.returncode != expected or probe.stdout != "ready\n":
            raise RuntimeError("could not verify process-fork SIGKILL enforcement")


@_darwin_worker_scope()
def _run_darwin_evidence(
    command: tuple[str, ...],
    *,
    cwd: Union[str, Path],
    timeout: int,
    manifest_slug: str,
    stream: TestStream,
    env: dict[str, str],
    start: float,
) -> TestRunResult:
    """A single sandboxed process lets MAID reap the entire workload."""
    import shutil

    result = TestRunResult(
        manifest_slug=manifest_slug,
        command=command,
        exit_code=-2,
        stdout="",
        stderr="",
        duration_ms=0,
        stream=stream,
    )
    try:
        if len(command) < 3 or command[1:3] not in (
            ("-m", "pytest"),
            ("-m", "coverage"),
        ):
            raise RuntimeError("use direct python -m pytest without wrappers")
        executable = shutil.which(command[0], path=env.get("PATH", os.defpath))
        if (
            not executable
            or not os.path.isabs(executable)
            or not os.path.samefile(executable, sys.executable)
        ):
            raise RuntimeError(
                "use the MAID Python interpreter for single-process pytest"
            )
        _check_darwin_sandbox()
        # Never mix worker status with pytest output. Python startup and
        # atexit handlers may write diagnostics before or after pytest runs.
        with tempfile.TemporaryFile() as status:
            worker = _sandbox_process(
                (
                    *_DARWIN_SANDBOX,
                    executable,
                    "-c",
                    _DARWIN_BOOTSTRAP,
                    str(status.fileno()),
                    *command[2:],
                ),
                cwd=str(cwd),
                env=env,
                timeout=timeout,
                pass_fds=(status.fileno(),),
            )
            status.seek(0)
            proof = status.read(7)
        result.stdout = worker.stdout
        result.stderr = worker.stderr
        if worker.returncode < 0:
            result.stderr += "\nmacOS sandbox worker did not complete. Use single-process pytest without subprocesses."
        elif (worker.returncode, proof) not in ((0, b"pass"), (1, b"failed")):
            raise RuntimeError(
                f"worker startup or pytest infrastructure failure (exit {worker.returncode}): {worker.stderr}"
            )
        result.exit_code = worker.returncode
    except subprocess.TimeoutExpired:
        result.exit_code = -1
        result.stderr = f"macOS sandbox command timed out after {timeout}s"
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        result.stderr = f"macOS sandbox could not establish descendant ownership: {exc}"
    result.duration_ms = (time.monotonic() - start) * 1000
    return result


def _run_test_command(
    command: tuple[str, ...],
    *,
    cwd: Union[str, Path] = ".",
    timeout: int = 300,
    manifest_slug: str = "",
    stream: TestStream = TestStream.IMPLEMENTATION,
    environment_overrides: Mapping[str, str] | None = None,
    environment_removals: Sequence[str] = (),
    require_descendant_ownership: bool = False,
    output_limit_bytes: int | None = None,
) -> TestRunResult:
    env = _test_command_environment()
    for name in environment_removals:
        env.pop(name, None)
    if environment_overrides:
        env.update(environment_overrides)
    start = time.monotonic()
    if require_descendant_ownership and sys.platform == "darwin":
        return _run_darwin_evidence(
            command,
            cwd=cwd,
            timeout=timeout,
            manifest_slug=manifest_slug,
            stream=stream,
            env=env,
            start=start,
        )
    if not _descendant_ownership_supported():
        if require_descendant_ownership or output_limit_bytes is not None:
            return TestRunResult(
                manifest_slug=manifest_slug,
                command=command,
                exit_code=-2,
                stdout="",
                stderr=(
                    "Complete descendant ownership is unavailable on "
                    f"platform {sys.platform}"
                ),
                duration_ms=(time.monotonic() - start) * 1000,
                stream=stream,
            )
        return _run_test_command_legacy(
            command,
            cwd=cwd,
            timeout=timeout,
            manifest_slug=manifest_slug,
            stream=stream,
            env=env,
            start=start,
        )
    status_path = ""
    try:
        status_fd, status_path = tempfile.mkstemp(
            prefix="maid-command-", suffix=".json"
        )
        os.close(status_fd)
        creation = {}
        if os.name == "nt":
            creation["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            creation["start_new_session"] = True
        supervised_command = (
            sys.executable,
            *(("-I", "-B") if output_limit_bytes is not None else ()),
            "-c",
            _COMMAND_SUPERVISOR_SOURCE,
            status_path,
            *(
                ("--bounded-output", str(output_limit_bytes))
                if output_limit_bytes is not None
                else ()
            ),
            *command,
        )
        proc = subprocess.Popen(
            supervised_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(cwd),
            env=env,
            **creation,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(proc)
            _bounded_communicate(proc)
            _cleanup_code, cleanup_error = _supervised_status(
                status_path, proc.returncode
            )
            duration = (time.monotonic() - start) * 1000
            if cleanup_error is not None:
                return TestRunResult(
                    manifest_slug=manifest_slug,
                    command=command,
                    exit_code=-2,
                    stdout="",
                    stderr=cleanup_error,
                    duration_ms=duration,
                    stream=stream,
                )
            return TestRunResult(
                manifest_slug=manifest_slug,
                command=command,
                exit_code=-1,
                stdout="",
                stderr=f"Command timed out after {timeout}s",
                duration_ms=duration,
                stream=stream,
            )
        returncode, execution_error = _supervised_status(status_path, proc.returncode)
        duration = (time.monotonic() - start) * 1000
        if execution_error is not None:
            return TestRunResult(
                manifest_slug=manifest_slug,
                command=command,
                exit_code=-2,
                stdout="",
                stderr=execution_error,
                duration_ms=duration,
                stream=stream,
            )
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=returncode,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration,
            stream=stream,
        )
    except Exception as e:
        duration = (time.monotonic() - start) * 1000
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=-2,
            stdout="",
            stderr=str(e),
            duration_ms=duration,
            stream=stream,
        )
    finally:
        if status_path:
            try:
                os.unlink(status_path)
            except FileNotFoundError:
                pass


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        subprocess.run(
            ("taskkill", "/PID", str(process.pid), "/T", "/F"),
            capture_output=True,
            check=False,
        )
        if process.poll() is None:
            process.kill()
        return
    try:
        process.terminate()
    except (OSError, ProcessLookupError):
        return
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.02)

    pids = _descendant_pids(process.pid)
    groups: set[int] = set()
    for pid in (*pids, process.pid):
        try:
            groups.add(os.getpgid(pid))
        except (OSError, ProcessLookupError):
            pass
    own_group = os.getpgrp()
    for group in groups:
        if group != own_group:
            try:
                os.killpg(group, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
    for pid in (*pids, process.pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass


def _descendant_pids(parent: int) -> tuple[int, ...]:
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError as exc:
        raise RuntimeError("could not prove descendant ownership") from exc
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            stat = Path(f"/proc/{entry}/stat").read_text()
            closing = stat.rfind(")")
            fields = stat[closing + 2 :].split()
            if closing < 0 or len(fields) < 2:
                raise ValueError("malformed proc stat")
            children.setdefault(int(fields[1]), []).append(int(entry))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, IndexError) as exc:
            raise RuntimeError("could not prove descendant ownership") from exc
    found: list[int] = []
    pending = [parent]
    while pending:
        direct = children.get(pending.pop(), ())
        found.extend(direct)
        pending.extend(direct)
    return tuple(found)


def _bounded_communicate(process: subprocess.Popen[str]) -> None:
    try:
        process.communicate(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()


def _supervised_status(
    status_path: str,
    supervisor_returncode: int,
) -> tuple[int, str | None]:
    try:
        import json

        payload = json.loads(Path(status_path).read_text())
    except Exception:
        return -2, "Command supervisor did not produce valid completion status"
    error = payload.get("error")
    if isinstance(error, str):
        return -2, error
    returncode = payload.get("returncode")
    if isinstance(returncode, int):
        return returncode, None
    return -2, (
        "Command supervisor did not produce valid completion status "
        f"(exit {supervisor_returncode})"
    )


def _descendant_ownership_supported() -> bool:
    if os.name != "posix" or not sys.platform.startswith("linux"):
        return False
    try:
        entries = os.listdir("/proc")
        stat = Path(f"/proc/{os.getpid()}/stat").read_text()
        closing = stat.rfind(")")
        fields = stat[closing + 2 :].split()
    except OSError:
        return False
    return str(os.getpid()) in entries and closing >= 0 and len(fields) >= 2


def _run_test_command_legacy(
    command: tuple[str, ...],
    *,
    cwd: Union[str, Path],
    timeout: int,
    manifest_slug: str,
    stream: TestStream,
    env: Mapping[str, str],
    start: float,
) -> TestRunResult:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            cwd=str(cwd),
            timeout=timeout,
            env=env,
        )
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            duration_ms=(time.monotonic() - start) * 1000,
            stream=stream,
        )
    except subprocess.TimeoutExpired:
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=-1,
            stdout="",
            stderr=f"Command timed out after {timeout}s",
            duration_ms=(time.monotonic() - start) * 1000,
            stream=stream,
        )
    except Exception as exc:
        return TestRunResult(
            manifest_slug=manifest_slug,
            command=command,
            exit_code=-2,
            stdout="",
            stderr=str(exc),
            duration_ms=(time.monotonic() - start) * 1000,
            stream=stream,
        )


def _test_command_environment() -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "NODE_OPTIONS",
        "PYTEST_ADDOPTS",
        "PYTEST_XDIST_WORKER",
        "PYTEST_XDIST_WORKER_COUNT",
    ):
        env.pop(name, None)
    return env
