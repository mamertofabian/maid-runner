"""The red check, the lock and the promotion of one child.

Implements steps 4 and 6 of "One child, step by step" in
``docs/plans/orchestrated-maid-runs.md``. The driver does all of it. No agent runs
these commands, and none of them is trusted because it exits 0.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maid_runner.core.config import load_config
from maid_runner.core.runner_recognition import recognize_runner_command
from maid_runner.orchestration.contract_comparison import ContractError, read_contract
from maid_runner.orchestration.driver_commands import maid_command
from maid_runner.orchestration.run_model import BlockReason
from maid_runner.orchestration.run_session import (
    RunBlockedError,
    RunContext,
    run_command,
)
from maid_runner.orchestration.workspace import replace_file

_SHOWN = 6000
_COLORS = re.compile(r"\x1b\[[0-9;]*m")
# MAID keeps this many lines of the output of a command in a lock.
_KEPT_LINES = 20
# maid test shows 16384 characters. A line about an unloaded file can come before them.
_CUT_LENGTH = 16_000
_PYTEST_COUNTS = re.compile(
    r"^(?:=+ )?(\d+ [a-z][a-z ]*(?:, \d+ [a-z][a-z ]*)*) in [\d.]+s", re.MULTILINE
)
# An error in a fixture. A class or file here is one that pytest could not load.
_PYTEST_ERROR = re.compile(r"^ERROR \S+::test", re.MULTILINE)
_PYTEST_NOT_LOADED = re.compile(r"^_+ ERROR collecting ", re.MULTILINE)


@dataclass(frozen=True)
class _Output:
    """Lines of a runner: its result, a result with failed tests, unloaded files."""

    result: re.Pattern[str]
    failed: re.Pattern[str]
    not_loaded: re.Pattern[str]


_UNITTEST = _Output(
    re.compile(r"^(OK|FAILED)\b.*$", re.MULTILINE),
    re.compile(r"\b(failures|errors)=\d"),
    re.compile(r"^ERROR: \S+ \(unittest\.loader\._FailedTest\b", re.MULTILINE),
)
# Exit code 1 also means other things, for example that a test file cannot be loaded.
_OUTPUTS = {
    "unittest": _UNITTEST,
    "django": _UNITTEST,
    "vitest": _Output(
        re.compile(r"^\s*Tests\s.*$", re.MULTILINE),
        re.compile(r"\b[1-9]\d* failed"),
        re.compile(r"^\W*Failed Suites \d+\W*$", re.MULTILINE),
    ),
    "jest": _Output(
        re.compile(r"^\s*Tests:\s.*$", re.MULTILINE),
        re.compile(r"\b[1-9]\d* failed"),
        re.compile(r"^\s*● Test suite failed to run\s*$", re.MULTILINE),
    ),
}


@dataclass(frozen=True)
class ChildFiles:
    """Where the manifest and the lock of a child are, relative to the worktree."""

    draft: str
    promoted: str
    lock: str


@dataclass(frozen=True)
class RedCheck:
    """Whether the tests of a child fail as they must before the implementation.

    ``problems`` are for the test author, and ``output`` is what the commands printed.
    ``passing`` says that every command ran to its end and none failed.
    """

    problems: tuple[str, ...]
    output: str
    passing: bool = False


def child_files(slug: str) -> ChildFiles:
    """Return the files of the child with this slug."""
    return ChildFiles(
        draft=f"manifests/drafts/{slug}.manifest.yaml",
        promoted=f"manifests/{slug}.manifest.yaml",
        lock=f".maid/plan-locks/{slug}.lock.json",
    )


def check_red(context: RunContext, slug: str) -> RedCheck:
    """Run the declared commands of a child and look for a failing test.

    Before its lock these are the commands of the draft, then of the promoted manifest.

    A lock keeps only the end of their output, so ``lock_child`` relies on this check
    of the same files.
    """
    files = child_files(slug)
    drafted = (context.workspace.path / files.draft).exists()
    manifest = files.draft if drafted else files.promoted
    command = maid_command(context.driver, "test", "--manifest", manifest, "--json")
    record, text = run_command(context, f"red check of {slug}", command)
    results = _results(text) if record.exit_code in (0, 1) else None
    if results is None:
        return RedCheck((f"maid test could not run:\n{text.strip()[-_SHOWN:]}",), text)
    problems = []
    shown = []
    red = False
    for item in results:
        words = tuple(item["command"])
        name, code = shlex.join(words), item["exit_code"]
        parts = [item.get("stdout_tail", ""), item.get("stderr_tail", "")]
        if (
            code == 1
            and max(map(len, parts)) >= _CUT_LENGTH
            and _runner(context, words)
        ):
            # Run it again for all of its output. env knows assignments before a command.
            again, whole = run_command(context, f"output of {name}", ("env", *words))
            code, parts = again.exit_code, [whole]
        printed = _COLORS.sub("", "\n".join(parts)).strip()
        shown.append(f"$ {name}\nexit code {code}\n{printed}".strip())
        if code < 0:
            problems.append(f"`{name}` did not run to its end:\n{printed[-_SHOWN:]}")
        elif code not in (0, 1):
            problems.append(
                f"`{name}` ended with exit code {code}. A failing test ends with 1, but "
                f"tests that cannot be loaded or found do not:\n{printed[-_SHOWN:]}"
            )
        elif code == 1 and (runner := _runner(context, words)):
            red = True
            if not _tests_failed(runner, printed):
                problems.append(
                    f"`{name}` ended with 1, but its output does not say how many "
                    "tests failed, or counts more than failed tests. Every test must "
                    "be found and loaded, and an error in a fixture must be listed "
                    f"with its test:\n{printed[-_SHOWN:]}"
                )
    if not problems and not red:
        problems.append(
            "no test command fails. Before the implementation at least one command of "
            "a test runner that MAID knows must end with 1 because a test fails. A "
            "failing maid validate or linter does not count."
        )
    passing = bool(results) and all(item["exit_code"] == 0 for item in results)
    return RedCheck(tuple(problems), "\n\n".join(shown), passing)


def lock_child(context: RunContext, slug: str) -> str:
    """Lock and promote the draft of a child, and check the evidence that is stored.

    ``check_red`` must have passed for the same files. Returns the ``created`` value
    that promotion wrote. If the evidence does not hold, everything is put back and
    RunBlockedError is raised. It is also raised, with recovery_ambiguous, if the draft
    is missing or the child is locked or promoted already.
    """
    files, top = child_files(slug), context.workspace.path
    if (top / files.draft).is_symlink() or not (top / files.draft).is_file():
        raise RunBlockedError(
            BlockReason.RECOVERY_AMBIGUOUS, f"{files.draft} is no regular file"
        )
    # A link that leads nowhere is there too.
    if left := [
        name for name in (files.lock, files.promoted) if os.path.lexists(top / name)
    ]:
        raise RunBlockedError(
            BlockReason.RECOVERY_AMBIGUOUS, f"{', '.join(left)} exists already"
        )
    draft = (top / files.draft).read_bytes()
    context.owner.save_file(_copy(slug), draft)
    try:
        for name, arguments in (
            ("lock", ("plan", "lock", files.draft)),
            ("promote", ("manifest", "promote", files.draft)),
        ):
            command = maid_command(context.driver, *arguments)
            record, text = run_command(context, f"{name} {slug}", command)
            if record.exit_code != 0:
                raise _no_evidence(slug, f"maid {name} failed:\n{text.strip()}")
        if problem := lock_problem(context, slug, checked=True):
            raise _no_evidence(slug, problem)
        return _created(top / files.promoted)
    except BaseException as error:
        # A command that may still run could write again. Its step stays open.
        if context.owner.store.pending_intent(context.owner.run_id) is None:
            _put_back(top, files, draft)
        if isinstance(error, ContractError):
            raise _no_evidence(slug, str(error)) from error
        raise


def settle_interrupted_lock(context: RunContext, slug: str) -> str | None:
    """Finish or undo a call of ``lock_child`` that a dead driver could not end.

    Returns the ``created`` value if the child is promoted with a valid lock. Otherwise
    the draft is as before the call, and the result is None. RunStoreError if its copy
    is missing although a command of the lock ran.
    """
    files, top = child_files(slug), context.workspace.path
    if not any((top / name).exists() for name in (files.lock, files.promoted)):
        return None
    if (
        not (top / files.draft).exists()
        and lock_problem(context, slug, checked=True) is None
    ):
        with suppress(ContractError):
            return str(read_contract(top / files.promoted).get("created"))
    owner = context.owner
    _put_back(top, files, owner.store.read_file(owner.run_id, _copy(slug)))
    return None


def lock_problem(context: RunContext, slug: str, checked: bool = False) -> str | None:
    """Return what is wrong with the lock of a promoted child, or None.

    The manifest and the tests must match it, and it must hold the evidence of a
    test command that failed. MAID keeps only the end of its output. If that does not
    show enough, the evidence counts only if ``checked`` says that ``check_red``
    passed for the same files.
    """
    files = child_files(slug)
    if not (context.workspace.path / files.promoted).is_file():
        return f"{files.promoted} is missing"
    command = maid_command(context.driver, "plan", "status", files.promoted, "--json")
    record, text = run_command(context, f"plan status of {slug}", command)
    status = _json(text)
    if not isinstance(status, dict) or record.exit_code not in (0, 1):
        return f"maid plan status failed:\n{text.strip()[-_SHOWN:]}"
    if status.get("locked") is not True:
        return f"{files.promoted} is not locked"
    if "red_evidence_valid" not in status:
        raise RunBlockedError(
            BlockReason.ENVIRONMENT,
            f"{command[0]} is too old: its plan status does not judge red evidence",
        )
    if record.exit_code != 0:
        return "the manifest or a test does not match the lock"
    if status["red_evidence_valid"] is not True:
        return f"the lock has no valid evidence: {status.get('red_evidence_problem')}"
    evidence = status.get("red_evidence")
    commands = evidence.get("commands") if isinstance(evidence, dict) else None
    red = False
    for item in commands if isinstance(commands, list) else []:
        try:
            words = tuple(shlex.split(item["command"]))
            code, printed = item["exit_code"], _COLORS.sub("", item["output_tail"])
        except (KeyError, TypeError, ValueError):
            return "the evidence in the lock cannot be read"
        runner = _runner(context, words)
        if code != 1 or runner is None:
            continue
        failed = _tests_failed(runner, printed)
        if failed is None and len(printed.splitlines()) >= _KEPT_LINES:
            failed = checked
        if not failed:
            return f"the evidence of `{item['command']}` does not show failed tests"
        red = True
    return None if red else "the evidence in the lock shows no failing test"


def _tests_failed(runner: str, printed: str) -> bool | None:
    """Whether a runner that ended with 1 says that only tests failed.

    None if the output does not show it. A runner without a known output is
    believed.
    """
    if runner in ("pytest", "py.test"):
        return _pytest_failed(printed)
    known = _OUTPUTS.get(runner)
    if known is None:
        return True
    if known.not_loaded.search(printed):
        return False
    results = [match.group() for match in known.result.finditer(printed)]
    return known.failed.search(results[-1]) is not None if results else None


def _pytest_failed(printed: str) -> bool | None:
    counts = _PYTEST_COUNTS.findall(printed)
    if not counts:
        return False if _PYTEST_NOT_LOADED.search(printed) else None
    numbers = {"failed": 0, "error": 0}
    for part in counts[-1].split(", "):
        number, _, word = part.partition(" ")
        numbers["error" if word == "errors" else word] = int(number)
    # pytest also counts files and classes that it could not load as errors. So each
    # error must be listed with its test, or the output does not show enough.
    if numbers["error"] != len(_PYTEST_ERROR.findall(printed)):
        return None
    return numbers["failed"] + numbers["error"] > 0


def _runner(context: RunContext, words: tuple[str, ...]) -> str | None:
    wrappers = load_config(context.workspace.path).test_runner_wrappers
    recognised = recognize_runner_command(words, wrappers)
    return recognised.runner if recognised else None


def _created(promoted: Path) -> str:
    created = read_contract(promoted).get("created")
    if not isinstance(created, str):
        raise ContractError(f"{promoted.name} has no created value")
    return created


def _results(text: str) -> list[dict[str, Any]] | None:
    data = _json(text)
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or not results or data.get("chain_errors"):
        return None
    readable = all(
        isinstance(item, dict)
        and isinstance(item.get("command"), list)
        and isinstance(item.get("exit_code"), int)
        for item in results
    )
    return results if readable else None


def _json(text: str) -> Any:
    """Return the JSON value at the start. Errors of the command follow it."""
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        return None


def _no_evidence(slug: str, problem: str) -> RunBlockedError:
    return RunBlockedError(
        BlockReason.EVIDENCE_UNAVAILABLE, f"{slug}: {problem[-_SHOWN:]}"
    )


def _copy(slug: str) -> str:
    """Return where the run keeps the draft during the lock."""
    return f"locks/{slug}.manifest.yaml"


def _put_back(top: Path, files: ChildFiles, draft: bytes) -> None:
    # The draft first, so that an interruption never leaves the worktree without it.
    replace_file(top / files.draft, draft)
    for name in (files.lock, files.promoted):
        (top / name).unlink(missing_ok=True)
