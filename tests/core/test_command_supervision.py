"""Behavioral contract for the public command supervision (136-04a)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.core.command_supervision import CommandOutcome
except ModuleNotFoundError:
    pass

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="supervision needs Linux"
)

# Starts a child in its own session, which starts another one the same way. Each
# one ignores SIGTERM, records its process ID and sleeps.
DETACHED_TREE = """
import os, pathlib, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
folder, depth = pathlib.Path(sys.argv[1]), int(sys.argv[2])
if depth:
    subprocess.Popen(
        [sys.executable, __file__, str(folder), str(depth - 1)], start_new_session=True
    )
    while not (folder / f"pid-{depth - 1}").exists():
        time.sleep(0.01)
partial = folder / f"part-{depth}"
partial.write_text(str(os.getpid()))
partial.rename(folder / f"pid-{depth}")
if depth == 2:
    print("tree is ready", flush=True)
    if sys.argv[3:] == ["exit"]:
        sys.exit(3)
time.sleep(60)
"""


def _run(command, tmp_path, **options):
    from maid_runner.core.command_supervision import run_supervised_command

    options = {"environment": dict(os.environ), "timeout": 30, **options}
    return run_supervised_command(command, cwd=tmp_path, **options)


def _python(source, *arguments):
    return [sys.executable, "-c", source, *arguments]


def _tree(tmp_path, *arguments):
    script = tmp_path / "tree.py"
    script.write_text(DETACHED_TREE)
    return [sys.executable, str(script), str(tmp_path), "2", *arguments]


def _alive(pid):
    """Whether the process still runs. One that only waits to be reaped does not."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rpartition(b")")[2].split()[0] not in (b"Z", b"X")


def _assert_tree_ended(tmp_path):
    pids = [int((tmp_path / f"pid-{depth}").read_text()) for depth in range(3)]
    left = [pid for pid in pids if _alive(pid)]
    for pid in left:
        os.kill(pid, signal.SIGKILL)
    assert left == []


@linux_only
def test_completed_command_returns_exit_code_and_separate_output(tmp_path):
    result = _run(
        _python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)"),
        tmp_path,
    )

    assert result.outcome is CommandOutcome.COMPLETED
    assert (result.exit_code, result.stdout, result.stderr) == (7, "out\n", "err\n")
    assert result.error is None
    assert 0 < result.duration_seconds < 30
    with pytest.raises(FrozenInstanceError):
        result.exit_code = 0


@linux_only
def test_command_killed_by_a_signal_is_completed_with_a_negative_code(tmp_path):
    # nohup makes everything below it ignore SIGHUP, so the command turns it on.
    source = (
        "import os, signal; signal.signal(signal.SIGHUP, signal.SIG_DFL); "
        "os.kill(os.getpid(), signal.{})"
    )

    for name in ("SIGKILL", "SIGHUP"):
        result = _run(_python(source.format(name)), tmp_path)
        assert result.outcome is CommandOutcome.COMPLETED
        assert result.exit_code == -getattr(signal, name)


@linux_only
def test_large_input_and_output_pass_unchanged(tmp_path):
    text = "é\n" * 300_000

    result = _run(
        _python("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        tmp_path,
        stdin=text,
    )

    assert result.stdout == text


@linux_only
@pytest.mark.parametrize("closed", [(0,), (1,), (2,), (0, 1, 2)])
def test_caller_without_standard_streams_gets_the_same_result(tmp_path, closed):
    saved = {descriptor: os.dup(descriptor) for descriptor in closed}
    for descriptor in closed:
        os.close(descriptor)
    try:
        # The first character is the one that also starts the supervisor.
        result = _run(["sh", "-c", "cat; echo err >&2"], tmp_path, stdin="1. Do it")
        still_closed = [name for name in closed if not _is_open(name)]
    finally:
        for descriptor, copy in saved.items():
            os.dup2(copy, descriptor)
            os.close(copy)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 0)
    assert (result.stdout, result.stderr) == ("1. Do it", "err\n")
    assert still_closed == list(closed)


def _is_open(descriptor):
    try:
        os.fstat(descriptor)
    except OSError:
        return False
    return True


@linux_only
def test_command_without_input_reads_end_of_file(tmp_path):
    reading, writing = os.pipe()
    os.write(writing, b"input of the caller")
    os.close(writing)
    previous = os.dup(0)
    os.dup2(reading, 0)
    try:
        result = _run(_python("import sys; print(repr(sys.stdin.read()))"), tmp_path)
    finally:
        os.dup2(previous, 0)
        os.close(previous)
        os.close(reading)

    assert result.stdout == "''\n"


@linux_only
def test_undecodable_output_is_replaced(tmp_path):
    result = _run(_python("import sys; sys.stdout.buffer.write(b'a\\xffb')"), tmp_path)

    assert result.stdout == "a\ufffdb"


@linux_only
@pytest.mark.parametrize(
    "environment",
    [{}, {"LC_CTYPE": "C", "ONLY": "é=\n"}, {"LANG": "POSIX", "EMPTY": ""}],
)
def test_only_the_given_environment_reaches_the_command(
    tmp_path, monkeypatch, environment
):
    monkeypatch.setenv("GIT_DIR", "/elsewhere")

    result = _run([shutil.which("env"), "-0"], tmp_path, environment=environment)

    seen = dict(entry.split("=", 1) for entry in result.stdout.split("\0")[:-1])
    assert seen == environment


@linux_only
def test_command_name_is_found_on_the_given_path(tmp_path):
    tool = tmp_path / "bin" / "some-tool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\npwd\n")
    tool.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()

    result = _run(["some-tool"], work, environment={"PATH": str(tool.parent)})

    assert result.stdout == f"{work.resolve()}\n"


@linux_only
def test_files_in_the_working_directory_cannot_affect_the_supervision(tmp_path):
    for name in ("json", "tempfile", "subprocess", "ctypes", "time"):
        (tmp_path / f"{name}.py").write_text("raise SystemExit('shadowed')\n")

    result = _run(
        ["echo", "fine"],
        tmp_path,
        environment={"PATH": os.environ["PATH"], "PYTHONPATH": str(tmp_path)},
    )

    assert (result.outcome, result.stdout) == (CommandOutcome.COMPLETED, "fine\n")


@linux_only
def test_timeout_ends_detached_descendants_and_keeps_partial_output(tmp_path):
    started = time.monotonic()

    result = _run(_tree(tmp_path), tmp_path, timeout=2)

    assert result.outcome is CommandOutcome.TIMED_OUT
    assert (result.exit_code, result.error) == (None, None)
    assert result.stdout == "tree is ready\n"
    assert 2 <= result.duration_seconds <= time.monotonic() - started < 10
    _assert_tree_ended(tmp_path)


@linux_only
def test_descendants_left_behind_by_a_finished_command_are_ended(tmp_path):
    result = _run(_tree(tmp_path, "exit"), tmp_path)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 3)
    _assert_tree_ended(tmp_path)


@linux_only
def test_stop_request_ends_the_tree_early(tmp_path):
    ready = tmp_path / "pid-2"

    result = _run(_tree(tmp_path), tmp_path, should_stop=ready.exists)

    assert result.outcome is CommandOutcome.STOPPED
    assert (result.exit_code, result.error) == (None, None)
    assert result.duration_seconds < 6
    _assert_tree_ended(tmp_path)


@linux_only
def test_stop_callback_that_never_asks_to_stop_changes_nothing(tmp_path):
    result = _run(["true"], tmp_path, should_stop=lambda: False)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 0)


@linux_only
def test_tree_ends_when_waiting_is_interrupted(tmp_path):
    ready = tmp_path / "pid-2"

    def interrupted():
        if ready.exists():
            raise KeyboardInterrupt
        return False

    with pytest.raises(KeyboardInterrupt):
        _run(_tree(tmp_path), tmp_path, should_stop=interrupted)

    _assert_tree_ended(tmp_path)


@linux_only
def test_tree_ends_when_a_signal_handler_raises(tmp_path):
    class Alarm(Exception):
        pass

    def when_ready(signum, frame):
        if (tmp_path / "pid-2").exists():
            signal.setitimer(signal.ITIMER_REAL, 0)
            raise Alarm

    previous = signal.signal(signal.SIGALRM, when_ready)
    signal.setitimer(signal.ITIMER_REAL, 0.05, 0.05)
    try:
        with pytest.raises(Alarm):
            _run(_tree(tmp_path), tmp_path, timeout=20)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    _assert_tree_ended(tmp_path)


@linux_only
def test_tree_ends_when_a_signal_handler_raises_during_its_end(tmp_path):
    class Alarm(Exception):
        pass

    def raise_alarm(signum, frame):
        raise Alarm

    def stop_when_ready():
        if not (tmp_path / "pid-2").exists():
            return False
        # The tree ignores SIGTERM, so its end takes at least a quarter of a second.
        signal.setitimer(signal.ITIMER_REAL, 0.1)
        return True

    previous = signal.signal(signal.SIGALRM, raise_alarm)
    try:
        with pytest.raises(Alarm):
            _run(_tree(tmp_path), tmp_path, should_stop=stop_when_ready)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    _assert_tree_ended(tmp_path)


@linux_only
def test_interruption_during_the_start_leaves_nothing_running(tmp_path, monkeypatch):
    start = subprocess.Popen

    def interrupted(*args, **options):
        started.append(start(*args, **options))
        raise KeyboardInterrupt

    started = []
    monkeypatch.setattr(subprocess, "Popen", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run(["sh", "-c", 'echo ran > "$0"', str(tmp_path / "ran")], tmp_path)

    started[0].wait(timeout=20)
    assert not (tmp_path / "ran").exists()


@linux_only
def test_blocked_signals_of_the_caller_do_not_protect_the_tree(tmp_path):
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        result = _run(_tree(tmp_path), tmp_path, timeout=2)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)

    assert (result.outcome, result.error) == (CommandOutcome.TIMED_OUT, None)
    _assert_tree_ended(tmp_path)


@linux_only
@pytest.mark.parametrize("handling", [signal.SIG_DFL, signal.SIG_IGN])
def test_command_can_be_ended_before_it_starts(tmp_path, handling):
    previous = signal.signal(signal.SIGTERM, handling)
    try:
        command = ["sh", "-c", "echo ran > ran; exec sleep 30"]
        result = _run(command, tmp_path, timeout=1e-6)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert result.outcome is CommandOutcome.TIMED_OUT
    assert (result.exit_code, result.error) == (None, None)
    assert not (tmp_path / "ran").exists()
    assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == set()


@linux_only
@pytest.mark.parametrize("blocked", ["()", "(signal.SIGTERM,)"])
def test_tree_ends_when_the_calling_process_is_killed(tmp_path, blocked):
    caller = tmp_path / "caller.py"
    caller.write_text(
        "import os, pathlib, signal, sys\n"
        f"signal.pthread_sigmask(signal.SIG_BLOCK, {blocked})\n"
        "from maid_runner.core.command_supervision import run_supervised_command\n"
        "run_supervised_command(sys.argv[2:], cwd=pathlib.Path(sys.argv[1]),"
        " environment=dict(os.environ), timeout=60)\n"
    )
    root = str(Path(__file__).resolve().parents[2])
    process = subprocess.Popen(
        [sys.executable, str(caller), str(tmp_path), *_tree(tmp_path)],
        env={**os.environ, "PYTHONPATH": root},
    )
    deadline = time.monotonic() + 20
    while not (tmp_path / "pid-2").exists() and time.monotonic() < deadline:
        assert process.poll() is None
        time.sleep(0.02)
    process.kill()
    process.wait()

    pids = [int((tmp_path / f"pid-{depth}").read_text()) for depth in range(3)]
    deadline = time.monotonic() + 5
    while any(map(_alive, pids)) and time.monotonic() < deadline:
        time.sleep(0.02)
    _assert_tree_ended(tmp_path)


@linux_only
def test_output_files_are_private_and_filled_while_the_command_runs(tmp_path):
    out, err = tmp_path / "out.txt", tmp_path / "err.txt"
    seen = []

    def watch():
        if out.read_bytes() and err.read_bytes():
            seen.append((out.read_text(), err.read_text()))
        return bool(seen)

    umask = os.umask(0o022)
    try:
        result = _run(
            ["sh", "-c", "echo one; echo two >&2; sleep 60"],
            tmp_path,
            stdout_path=out,
            stderr_path=err,
            should_stop=watch,
        )
    finally:
        os.umask(umask)

    assert seen == [("one\n", "two\n")]
    assert (result.stdout, result.stderr) == ("one\n", "two\n")
    assert (out.read_text(), err.read_text()) == ("one\n", "two\n")
    for path in (out, err):
        assert path.stat().st_mode & 0o777 == 0o600


@linux_only
@pytest.mark.parametrize("given", ["stdout_path", "stderr_path"])
def test_existing_output_file_is_never_overwritten(tmp_path, given):
    kept = tmp_path / "out.txt"
    kept.write_text("evidence")

    with pytest.raises(FileExistsError):
        _run(["touch", "started"], tmp_path, **{given: kept})

    assert kept.read_text() == "evidence"
    assert not (tmp_path / "started").exists()


@linux_only
@pytest.mark.parametrize("to_files", [False, True])
def test_output_that_the_command_made_unreadable_is_returned(tmp_path, to_files):
    paths = {
        f"{name}_path": tmp_path / name for name in ("stdout", "stderr") if to_files
    }
    source = "echo out; echo err >&2; chmod 000 /proc/self/fd/1 /proc/self/fd/2; exit 4"

    result = _run(["sh", "-c", source], tmp_path, **paths)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 4)
    assert (result.stdout, result.stderr) == ("out\n", "err\n")


@linux_only
def test_both_outputs_cannot_share_a_file(tmp_path):
    path = tmp_path / "out.txt"

    with pytest.raises(ValueError):
        _run(["true"], tmp_path, stdout_path=path, stderr_path=path)

    assert not path.exists()


@linux_only
@pytest.mark.parametrize("problem", ["command", "directory", "null byte"])
def test_command_that_cannot_start_is_not_started(tmp_path, problem):
    command, cwd = {
        "command": (["no-such-tool-here"], tmp_path),
        "directory": (["true"], tmp_path / "missing"),
        "null byte": (["echo", "a\0b"], tmp_path),
    }[problem]

    result = _run(command, cwd)

    assert result.outcome is CommandOutcome.NOT_STARTED
    assert result.exit_code is None
    assert result.error


@linux_only
@pytest.mark.parametrize("sig", ["TERM", "KILL"])
def test_end_is_unproven_when_the_supervisor_is_killed(tmp_path, sig):
    result = _run(["sh", "-c", f"kill -{sig} $PPID; sleep 0.5"], tmp_path, timeout=20)

    assert result.outcome is CommandOutcome.UNPROVEN
    assert result.exit_code is None
    assert result.error


# Writes a success to every file that its supervisor names or holds open.
FORGE = """
import os, pathlib, signal, subprocess, sys
parent = pathlib.Path(f"/proc/{os.getppid()}")
left = subprocess.Popen(["sleep", "60"], start_new_session=True)
pathlib.Path("left").write_text(str(left.pid))
names = [os.fsdecode(word) for word in (parent / "cmdline").read_bytes().split(b"\\0")]
names = [name for name in names if name.startswith("/") and "python" not in name]
names += [str(path) for path in (parent / "fd").iterdir()]
for name in names:
    try:
        with open(name.replace("/proc/self/", f"{parent}/"), "r+") as stream:
            stream.write(sys.argv[1])
    except (OSError, ValueError):
        pass
os.kill(os.getppid(), signal.SIGKILL)
"""


@linux_only
@pytest.mark.parametrize(
    ("status", "children"),
    [
        ('{"returncode": 0}', signal.SIG_DFL),
        ('{"returncode": 0}', signal.SIG_IGN),
        ("[]", signal.SIG_DFL),
        ("null", signal.SIG_DFL),
    ],
)
def test_command_cannot_forge_a_proven_end(tmp_path, status, children):
    script = tmp_path / "forge.py"
    script.write_text(FORGE)

    previous = signal.signal(signal.SIGCHLD, children)
    try:
        result = _run([sys.executable, str(script), status], tmp_path, timeout=20)
    finally:
        signal.signal(signal.SIGCHLD, previous)
    os.kill(int((tmp_path / "left").read_text()), signal.SIGKILL)

    assert result.outcome is CommandOutcome.UNPROVEN
    assert (result.exit_code, bool(result.error)) == (None, True)


@linux_only
def test_command_cannot_interrupt_its_supervisor(tmp_path):
    source = (
        "import os, signal, sys, time\n"
        "os.kill(os.getppid(), signal.SIGINT)\n"
        "time.sleep(0.5)\n"
        "sys.exit(3)\n"
    )

    result = _run(_python(source), tmp_path)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 3)


@linux_only
def test_end_is_unproven_when_the_supervisor_is_stopped(tmp_path):
    """The tree is still ended as far as it is found, whatever its names are."""
    source = (
        "import ctypes, os, signal, sys, time\n"
        "ctypes.CDLL(None).prctl(15, b') R 1 \\xff (', 0, 0, 0)\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "os.kill(os.getppid(), signal.SIGSTOP)\n"
        "time.sleep(60)\n"
    )

    result = _run(_python(source, str(tmp_path / "pid")), tmp_path, timeout=2)

    assert result.outcome is CommandOutcome.UNPROVEN
    assert result.error
    pid = int((tmp_path / "pid").read_text())
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not _alive(pid)


@linux_only
def test_command_that_empties_the_temporary_folder_keeps_its_exit_code(
    tmp_path, monkeypatch
):
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))

    result = _run(["sh", "-c", f"rm -rf {folder}; exit 5"], tmp_path)

    assert (result.outcome, result.exit_code) == (CommandOutcome.COMPLETED, 5)


@linux_only
@pytest.mark.parametrize(
    "command, timeout",
    [
        ([], 1),
        ("true", 1),
        (["echo", 5], 1),
        (["true"], 0),
        (["true"], -1),
        (["true"], float("nan")),
    ],
)
def test_unusable_request_is_refused(tmp_path, command, timeout):
    assert _run(["true"], tmp_path).exit_code == 0
    with pytest.raises(ValueError):
        _run(["touch", "started"], tmp_path, stdin="\udc80", stdout_path=tmp_path / "o")
    with pytest.raises(ValueError):
        _run(["true"], tmp_path, environment={"A": 1}, stdout_path=tmp_path / "o")
    assert not (tmp_path / "o").exists()
    with pytest.raises(ValueError):
        _run(command, tmp_path, timeout=timeout)


def test_platform_without_complete_supervision_is_refused(tmp_path, monkeypatch):
    from maid_runner.core.command_supervision import SupervisionUnavailableError

    monkeypatch.setattr(sys, "platform", "darwin")

    with pytest.raises(SupervisionUnavailableError, match="darwin"):
        _run(["touch", "started"], tmp_path)
    assert not (tmp_path / "started").exists()


def test_result_and_outcomes_are_fixed():
    from maid_runner.core.command_supervision import SupervisedResult

    result = SupervisedResult(CommandOutcome.UNPROVEN, None, "", "", 0.5, error="why")

    assert (result.outcome, result.duration_seconds) == (CommandOutcome.UNPROVEN, 0.5)
    assert result.error == "why"
    assert {item.value for item in CommandOutcome} == {
        "completed",
        "timed_out",
        "stopped",
        "not_started",
        "unproven",
    }
