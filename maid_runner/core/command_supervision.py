"""Run one command so that none of its processes outlives it.

This is the public form of the supervision that MAID applies to test commands.
It differs in what a long-running command needs: input, output that survives a
timeout, a stop request, and an end when the calling process dies.
"""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from enum import Enum
from io import FileIO
from pathlib import Path
from typing import BinaryIO

from maid_runner.core._test_command_execution import (
    _COMMAND_SUPERVISOR_SOURCE,
    _descendant_ownership_supported,
    _supervised_status,
    _terminate_process_tree,
)

_POLL_SECONDS = 0.1
# Exit codes of the supervisor program with --owner. Python reports 0 for a process
# that something else in this process has waited for, so 0 proves nothing.
_TREE_ENDED = 123
_TERMINATED = 124
_NOT_STARTED = 125
# The supervisor needs up to 2.25 seconds to prove that a tree has ended.
_GRACE_SECONDS = 5.0


class SupervisionUnavailableError(RuntimeError):
    """This platform cannot prove that a process tree has ended."""


class CommandOutcome(str, Enum):
    """How a supervised command ended."""

    COMPLETED = "completed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"
    NOT_STARTED = "not_started"
    UNPROVEN = "unproven"


@dataclass(frozen=True)
class SupervisedResult:
    """What a supervised command did.

    ``exit_code`` is set only for COMPLETED, and is negative after a signal.
    ``error`` is set only for NOT_STARTED and UNPROVEN. After UNPROVEN, processes
    of the command may still run, because their end could not be proven.
    """

    outcome: CommandOutcome
    exit_code: int | None
    stdout: str
    stderr: str
    duration_seconds: float
    error: str | None = None


@contextmanager
def _standard_descriptors_in_use() -> Iterator[None]:
    """Fill closed standard descriptors of this process for a moment.

    Otherwise a pipe or file opened here could get one of these numbers. In the
    supervisor, its own input or output would then take the place of it.
    """
    opened = [os.open(os.devnull, os.O_RDWR)]
    try:
        while opened[-1] <= 2:
            opened.append(os.open(os.devnull, os.O_RDWR))
        yield
    finally:
        for descriptor in opened:
            os.close(descriptor)


@_standard_descriptors_in_use()
def run_supervised_command(
    command: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    timeout: float,
    stdin: str = "",
    stdout_path: Path | None = None,
    stderr_path: Path | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> SupervisedResult:
    """Run ``command`` and return after its whole process tree has ended.

    A command can kill the supervisor, which has the same user. Then the outcome is
    UNPROVEN and the tree may still run. A command that ends just when the time is
    over or a stop is requested counts as TIMED_OUT or STOPPED.

    ``environment`` is the complete environment; nothing is inherited. Output is
    written while the command runs, to new private files if paths are given.
    ``should_stop`` is asked several times a second. Raises
    SupervisionUnavailableError on a platform without complete supervision. If the
    calling process ignores SIGCHLD or waits for processes that it did not start, the
    outcome is UNPROVEN.
    """
    if (
        isinstance(command, str)
        or not command
        or not all(isinstance(word, str) for word in command)
    ):
        raise ValueError("command must be a non-empty sequence of words")
    if not all(isinstance(text, str) for item in environment.items() for text in item):
        raise ValueError("environment must map text to text")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds")
    if not _descendant_ownership_supported():
        raise SupervisionUnavailableError(
            f"supervised commands are not available on platform {sys.platform}"
        )
    if stdout_path is not None and stdout_path == stderr_path:
        raise ValueError("stdout_path and stderr_path must be different files")
    given = stdin.encode()
    start = time.monotonic()
    gate, start_signal = os.pipe()
    with (
        open(gate, "rb", buffering=0),
        open(start_signal, "wb", buffering=0) as starter,
        tempfile.TemporaryFile() as source,
        # Has no name that the command could remove.
        tempfile.TemporaryFile() as status,
        _output(stdout_path) as stdout,
        _output(stderr_path) as stderr,
    ):
        source.write(given)
        source.seek(0)
        status_path = f"/proc/self/fd/{status.fileno()}"
        exit_code: int | None = None
        problem: str | None = None
        try:
            with _sigterm_held_back():
                process = subprocess.Popen(
                    (
                        sys.executable,
                        # The working directory must not provide the supervisor's modules.
                        "-I",
                        "-c",
                        _COMMAND_SUPERVISOR_SOURCE,
                        "--owner",
                        str(os.getpid()),
                        str(gate),
                        status_path,
                        *command,
                    ),
                    stdin=source,
                    stdout=stdout,
                    stderr=stderr,
                    pass_fds=(status.fileno(), gate),
                    cwd=cwd,
                    env=dict(environment),
                    start_new_session=True,
                    text=True,
                )
        except (OSError, ValueError) as error:
            outcome = CommandOutcome.NOT_STARTED
            problem = str(error) or type(error).__name__
        else:
            asked = _wait(process, starter, start + timeout, should_stop)
            code, error_text = _supervised_status(status_path, process.returncode)
            outcome = _judge(asked, process.returncode, error_text)
            if outcome is CommandOutcome.COMPLETED:
                exit_code = code
            elif outcome in (CommandOutcome.NOT_STARTED, CommandOutcome.UNPROVEN):
                problem = error_text or "nothing proves that the command ended"
        return SupervisedResult(
            outcome=outcome,
            exit_code=exit_code,
            stdout=_text(stdout),
            stderr=_text(stderr),
            duration_seconds=time.monotonic() - start,
            error=problem,
        )


@contextmanager
def _sigterm_held_back() -> Iterator[None]:
    """Block SIGTERM in this thread, and so in a process that it starts.

    An early SIGTERM then waits until the supervisor handles it. Otherwise it would
    be lost if this process ignores SIGTERM, which the supervisor inherits.
    """
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGTERM,))
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _judge(asked: CommandOutcome, code: int, error: str | None) -> CommandOutcome:
    """Return the outcome. ``asked`` says why waiting ended, ``code`` what was proven.

    The command can write to the status, so only the exit code of the supervisor
    is trusted for what matters.
    """
    if code == _NOT_STARTED:
        if asked is CommandOutcome.COMPLETED:
            return CommandOutcome.NOT_STARTED
        return asked
    if asked is CommandOutcome.COMPLETED:
        proven = code == _TREE_ENDED and error is None
    else:
        proven = code in (_TREE_ENDED, _TERMINATED)
    return asked if proven else CommandOutcome.UNPROVEN


def _wait(
    process: subprocess.Popen[str],
    starter: FileIO,
    deadline: float,
    should_stop: Callable[[], bool] | None,
) -> CommandOutcome:
    # An interruption before this point closes the starter, so nothing ever runs.
    try:
        try:
            starter.write(b"1")
            while True:
                remaining = deadline - time.monotonic()
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=max(0.0, min(remaining, _POLL_SECONDS)))
                    return CommandOutcome.COMPLETED
                if should_stop is not None and should_stop():
                    return CommandOutcome.STOPPED
                if remaining <= 0:
                    return CommandOutcome.TIMED_OUT
        finally:
            _end_tree(process)  # Also when should_stop or a signal handler raises.
    finally:
        # A signal handler can also raise while the tree is being ended.
        _end_tree(process)


def _end_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        _terminate_process_tree(process, _GRACE_SECONDS)
    except RuntimeError:
        process.kill()  # Its exit code then says that nothing is proven.
    process.wait()


def _output(path: Path | None) -> BinaryIO:
    if path is None:
        return tempfile.TemporaryFile()
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
    return os.fdopen(os.open(path, flags, 0o600), "w+b")


def _text(output: BinaryIO) -> str:
    # Not opened again, because the command can have changed the mode of the file. Read
    # by offset, because it shares the position of this descriptor.
    descriptor = output.fileno()
    content = bytearray()
    size = os.fstat(descriptor).st_size
    while len(content) < size:
        part = os.pread(descriptor, size - len(content), len(content))
        if not part:
            break
        content += part
    return content.decode(errors="replace")
