"""CLI handler for orchestrated MAID runs."""

from __future__ import annotations

import argparse
import errno
import getpass
import io
import json
import os
import signal
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from maid_runner.orchestration.run_model import RunLimits, RunPosition
    from maid_runner.orchestration.run_store import RunStore

_LIMITS = {
    "max_sessions": "max_sessions",
    "max_minutes": "max_minutes",
    "max_cost": "max_reported_cost",
}

# A closed pipe, and a terminal that is gone.
_NO_READER = (errno.EPIPE, errno.EIO)
_NOBODY = "nobody yet"


def cmd_run(args: argparse.Namespace) -> int:
    """Run ``maid run``. 0 means done or waiting for the person, 1 blocked,
    stopped, cancelled meanwhile or refused, 2 a call without a command."""
    from maid_runner.orchestration.approval import ApprovalError
    from maid_runner.orchestration.git_commands import GitError
    from maid_runner.orchestration.run_control import RunControlError
    from maid_runner.orchestration.run_store import RunStoreError

    command = _COMMANDS.get(getattr(args, "run_command", None) or "")
    if command is None:
        print(f"maid run requires one of: {', '.join(_COMMANDS)}", file=sys.stderr)
        return 2
    # A terminal may not know every character of a plan.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        code = command(args)
        sys.stdout.flush()
        return code
    except KeyboardInterrupt:
        print("Interrupted. The run is kept.", file=sys.stderr)
        return 1
    except (
        ApprovalError,
        GitError,
        OSError,
        RunControlError,
        RunStoreError,
        ValueError,
    ) as error:
        from maid_runner.orchestration.run_view import plain_text

        if isinstance(error, OSError) and error.errno in _NO_READER:
            _drop_output()
            if error.errno == errno.EPIPE:
                return 1
        with suppress(OSError):
            print(f"Error: {plain_text(error)}", file=sys.stderr)
        return 1


def _start(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import begin_run
    from maid_runner.orchestration.run_model import RunLimits
    from maid_runner.orchestration.workspace import uncommitted_paths

    task = _text(args, "task")
    left = uncommitted_paths(Path.cwd())
    run_id = begin_run(Path.cwd(), task, _limits(args, RunLimits()) or RunLimits())
    print(f"Run {run_id}")
    if left:
        print(
            f"Note: {len(left)} uncommitted {'file is' if len(left) == 1 else 'files are'}"
            " not part of the run, which starts from the last commit."
        )
    return _continue(_store(), run_id)


def _answer(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import answer_questions

    store = _store()
    answer_questions(store, args.run_id, _text(args, "answer"))
    return _continue(store, args.run_id)


def _reject(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import reject_run

    store = _store()
    reject_run(store, args.run_id, args.feedback)
    return _continue(store, args.run_id)


def _show(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.approval import current_approval
    from maid_runner.orchestration.run_control import (
        RunControlError,
        approval_problem,
        propose_approval,
    )
    from maid_runner.orchestration.run_model import RunState
    from maid_runner.orchestration.run_view import plain_text, render_plan

    store = _store()
    if store.load(args.run_id).position.state is RunState.AWAITING_APPROVAL:
        approval = propose_approval(
            store, args.run_id, commits_granted=False, by=_NOBODY, terminal=_NOBODY
        )
        if _show_change(store, args.run_id, approval, args.json):
            return 0
    else:
        if problem := approval_problem(store, args.run_id):
            raise RunControlError(problem)
        found = current_approval(store, args.run_id)
        if found is None:
            if not args.json:
                _print_run(store, args.run_id, False)
            print("There is no reviewed plan to show.", file=sys.stderr)
            return 1
        approval = found
    data = _plan_data(store, args.run_id, approval)
    given = None
    if approval.approved_by != _NOBODY:
        given = {
            "by": approval.approved_by,
            "at": approval.approved_at,
            "terminal": approval.terminal,
        }
    if args.json:
        print(json.dumps({**data, "approved": given}, indent=2))
        return 0
    print(render_plan(data), end="")
    if given:
        shown = "Approved by {by} at {at} on {terminal}".format(**given)
        print(plain_text(shown))
    return 0


def _approve(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import approve_run, propose_approval
    from maid_runner.orchestration.run_view import render_plan

    terminal = _own_terminal()
    store = _store()
    approval = propose_approval(
        store,
        args.run_id,
        commits_granted=args.allow_commits,
        by=_user(),
        terminal=terminal,
    )
    if not _show_change(store, args.run_id, approval, False):
        print(render_plan(_plan_data(store, args.run_id, approval)))
    _confirm("approve")
    approve_run(store, args.run_id, approval)
    print("Approved.")
    return _continue(store, args.run_id, start=not args.no_start)


def _accept(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import RunControlError, accept_run
    from maid_runner.orchestration.run_model import RunState

    terminal = _own_terminal()
    store = _store()
    if store.load(args.run_id).position.state is not RunState.AWAITING_PERSON:
        raise RunControlError(
            "the run waits for nothing that could be accepted; "
            f"see maid run status {args.run_id}"
        )
    _print_run(store, args.run_id, False)
    _confirm("accept")
    accept_run(store, args.run_id, _user(), terminal)
    return _continue(store, args.run_id)


def _resume(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import load_setup, resume_run

    store = _store()
    limits = _limits(args, load_setup(store, args.run_id).limits)
    # Both grant more work than before.
    terminal = _own_terminal() if args.feedback or limits else ""
    with _stop_on_signals() as stopping:
        progress = _Progress(store, args.run_id, stopping)
        resume_run(
            store,
            args.run_id,
            args.feedback,
            limits,
            should_stop=progress,
            by=_user() if terminal else "",
            terminal=terminal,
        )
        progress.show()
    return _continue(store, args.run_id)


def _status(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_store import RunStoreError
    from maid_runner.orchestration.run_view import describe_run

    store = _store()
    if args.run_id is not None:
        _print_run(store, args.run_id, args.json)
        return 0
    runs: list[dict[str, Any]] = []
    for run_id in store.list_runs():
        try:
            runs.append(describe_run(store, run_id))
        except RunStoreError as error:
            runs.append({"run_id": run_id, "state": "unreadable", "detail": str(error)})
    if args.json:
        print(json.dumps(runs, indent=2))
        return 0
    for run in runs:
        reason = f" ({run['reason']})" if run.get("reason") else ""
        print(f"{run['run_id']}  {run['state']}{reason}")
    if not runs:
        print("There are no runs.")
    return 0


def _report(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_report import render_report, save_report

    _refuse_inside_session()
    report = save_report(_store(), args.run_id)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_report(report), end="")
    return 0


def _cancel(args: argparse.Namespace) -> int:
    from maid_runner.orchestration.run_control import cancel_run

    store = _store()
    if not cancel_run(store, args.run_id):
        print("The driver was asked to stop. It cancels the run as soon as it does.")
        return 0
    print("Cancelled. The branch, the worktree and the records are kept.")
    _print_run(store, args.run_id, False)
    return 0


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "start": _start,
    "answer": _answer,
    "show": _show,
    "approve": _approve,
    "reject": _reject,
    "status": _status,
    "report": _report,
    "accept": _accept,
    "resume": _resume,
    "cancel": _cancel,
}


def _continue(store: RunStore, run_id: str, start: bool = True) -> int:
    from maid_runner.orchestration.run_control import continue_run, drafts_commit
    from maid_runner.orchestration.run_model import RunState

    with _stop_on_signals() as stopping:
        progress = _Progress(store, run_id, stopping)
        position: RunPosition = continue_run(
            store, run_id, should_stop=progress, start=start
        )
        progress.show()
    print()
    _print_run(store, run_id, False)
    if position.state is RunState.READY:
        from maid_runner.orchestration.run_report import save_report

        save_report(store, run_id)
        print(f"Report: maid run report {run_id}")
    if position.state is RunState.APPROVED:
        return 0 if drafts_commit(store, run_id) and not start else 1
    unfinished = (
        *(RunState.BLOCKED, RunState.CANCELLED),
        # It was stopped.
        *(RunState.DRAFTING, RunState.RUNNING),
    )
    return 1 if position.state in unfinished else 0


class _Progress:
    """Tells the driver whether to stop, and shows its steps meanwhile."""

    def __init__(
        self, store: RunStore, run_id: str, stopping: Callable[[], bool]
    ) -> None:
        self._store = store
        self._run_id = run_id
        self._stopping = stopping
        self._seen = len(store.events(run_id))
        self._next = 0.0

    def __call__(self) -> bool:
        if time.monotonic() >= self._next:
            self.show()
            self._next = time.monotonic() + 0.3
        return self._stopping()

    def show(self) -> None:
        """Print the new steps. The run goes on if nobody reads them any more."""
        try:
            self._show()
        except OSError as error:
            if error.errno not in _NO_READER:
                raise
            _drop_output()

    def _show(self) -> None:
        from maid_runner.orchestration.run_view import plain_text

        events = self._store.events(self._run_id)
        for event in events[self._seen :]:
            data = event.data
            if event.kind.value == "intent":
                shown = data.get("role") or data.get("purpose") or event.step
                print(f"{event.at[11:19]} {plain_text(shown)} ...", flush=True)
            elif data.get("outcome", "completed") != "completed":
                print(f"{event.at[11:19]} {plain_text(data['outcome'])}", flush=True)
        self._seen = len(events)


@contextmanager
def _stop_on_signals() -> Iterator[Callable[[], bool]]:
    """Turn the first Ctrl-C, hang-up or SIGTERM into a request to stop."""
    received: list[int] = []

    def remember(number: int, _frame: object) -> None:
        received.append(number)
        # A second Ctrl-C ends the program at once.
        signal.signal(signal.SIGINT, signal.default_int_handler)

    previous = {
        number: signal.signal(number, remember)
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    }
    try:
        yield lambda: bool(received)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _drop_output() -> None:
    """Print to nowhere from now on. The reader or the terminal is gone."""
    nowhere = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nowhere, sys.stdout.fileno())
    os.close(nowhere)


def _user() -> str:
    try:
        return getpass.getuser()
    except (ImportError, KeyError, OSError):  # A user without a name.
        return f"user {os.getuid()}"


def _store() -> RunStore:
    from maid_runner.orchestration.run_store import RunStore, find_run_root

    return RunStore(find_run_root(Path.cwd()))


def _plan_data(store: RunStore, run_id: str, approval: Any) -> dict[str, Any]:
    from maid_runner.orchestration.planning import load_planning
    from maid_runner.orchestration.run_control import load_setup
    from maid_runner.orchestration.run_view import describe_plan

    remarks = load_planning(store, run_id).remarks
    return describe_plan(approval, load_setup(store, run_id).driver, remarks)


def _show_change(store: RunStore, run_id: str, proposed: Any, as_json: bool) -> bool:
    """Print the changed contract that waits for approval. False if none does."""
    from maid_runner.orchestration.contract_change import approval_before, open_change
    from maid_runner.orchestration.run_view import describe_change, render_change

    if (change := open_change(store, run_id)) is None:
        return False
    before = approval_before(store, run_id, change)
    data = describe_change(change, before, proposed)
    print(json.dumps(data, indent=2) if as_json else render_change(data))
    return True


def _print_run(store: RunStore, run_id: str, as_json: bool) -> None:
    from maid_runner.orchestration.run_view import describe_run, render_run

    data = describe_run(store, run_id)
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        print(render_run(data), end="")


def _refuse_inside_session() -> None:
    from maid_runner.orchestration.agent_session import SESSION_MARKER
    from maid_runner.orchestration.run_control import RunControlError

    if os.environ.get(SESSION_MARKER):
        raise RunControlError("an agent session cannot do this")


def _own_terminal() -> str:
    """Return the name of the person's terminal. Raises RunControlError without one."""
    from maid_runner.orchestration.run_control import RunControlError

    _refuse_inside_session()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RunControlError("this needs your own interactive terminal")
    return os.ttyname(sys.stdin.fileno())


def _confirm(word: str) -> None:
    import termios  # It does not exist on every platform.

    from maid_runner.orchestration.run_control import RunControlError

    # What was typed before the text was shown does not count.
    termios.tcflush(sys.stdin, termios.TCIFLUSH)
    try:
        typed = input(f"Type {word} to go on: ")
    except (EOFError, KeyboardInterrupt):
        print()
        typed = ""
    if typed.strip() != word:
        raise RunControlError(f"nothing was done, because you did not type {word}")


def _text(args: argparse.Namespace, name: str) -> str:
    given = getattr(args, name)
    if (given is None) == (args.from_file is None):
        raise ValueError(f"give the {name} as text or with --from-file")
    return (
        given if given is not None else Path(args.from_file).read_text(encoding="utf-8")
    )


def _limits(args: argparse.Namespace, current: RunLimits) -> RunLimits | None:
    """Return ``current`` with the given limits, or None if none is given."""
    given = {
        field: getattr(args, option)
        for option, field in _LIMITS.items()
        if getattr(args, option) is not None
    }
    return replace(current, **given) if given else None
