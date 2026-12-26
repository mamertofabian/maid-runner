"""Durable, private storage for orchestrated MAID runs.

Implements "Storage and recovery" of ``docs/plans/orchestrated-maid-runs.md``.
Reading needs no ownership. Every write goes through :class:`RunOwner`,
except the request to cancel a run.

All writes call ``os.<name>`` so that the interruption test can stop a driver at
each of them.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from maid_runner.orchestration.run_model import (
    BlockReason,
    RunPosition,
    RunState,
    StopReason,
    start_run,
)

try:
    import fcntl as _fcntl
except ImportError:  # platforms without POSIX locks
    _fcntl = None  # type: ignore[assignment]

_VERSION = 1
_RUN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_RUN_FILE = "run.json"
_EVENTS_FILE = "events.jsonl"
_LOCK_FILE = "driver.lock"
_CANCEL_FILE = "cancel"
_OWN_FILES = {_RUN_FILE, _EVENTS_FILE, _LOCK_FILE, _CANCEL_FILE}
_FILE_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_LOCK_PATIENCE_SECONDS = 0.5
_RUN_KEYS = {"version", "run_id", "created_at", "position"}
_POSITION_KEYS = {"state", "stop", "block", "blocked_from"}
_EVENT_KEYS = {"sequence", "kind", "step", "at", "data"}


class RunStoreError(Exception):
    """A run could not be stored, read or owned."""


class RunNotFoundError(RunStoreError):
    """No run has the requested ID."""


class RunOwnedError(RunStoreError):
    """Another driver owns the run."""


class RunFileMissingError(RunStoreError):
    """The run has no such file."""


class CorruptRunError(RunStoreError):
    """Stored data cannot be trusted. The file is left unchanged."""

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(f"corrupt run data in {path}: {problem}")
        self.path = path


class StepEventKind(str, Enum):
    """Whether a step is about to start or has ended."""

    INTENT = "intent"
    RESULT = "result"


@dataclass(frozen=True)
class StepEvent:
    """One entry of a run's history."""

    sequence: int
    kind: StepEventKind
    step: str
    at: str
    data: dict[str, Any]


@dataclass(frozen=True)
class RunRecord:
    """The content of ``run.json``."""

    run_id: str
    created_at: str
    position: RunPosition


def find_run_root(project_root: Path) -> Path:
    """Return the run directory shared by all worktrees of a repository."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("GIT_")
    }
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=project_root,
            env=environment,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise RunStoreError(f"cannot run git in {project_root}: {error}") from error
    if result.returncode != 0:
        reason = os.fsdecode(result.stderr).strip()
        raise RunStoreError(f"no git repository found at {project_root}: {reason}")
    common = Path(os.fsdecode(result.stdout.rstrip(b"\r\n")))
    return (Path(project_root) / common).resolve() / "maid-runs"


class RunStore:
    """Runs stored below one root directory."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def create(self, run_id: str | None = None) -> RunRecord:
        """Create a run in ``drafting``, completely or not at all."""
        created = _now()
        if run_id is None:
            run_id = f"{created:%Y%m%d}-{secrets.token_hex(4)}"
        target = self._path(run_id)
        record = RunRecord(run_id, created.isoformat(), start_run())
        # The leading dot keeps an unfinished directory out of list_runs.
        prepared = self._root / f".{run_id}-{secrets.token_hex(8)}"
        try:
            with suppress(FileExistsError):
                os.mkdir(self._root, 0o700)
                _sync_directory(self._root.parent)
            os.mkdir(prepared, 0o700)
            _write_new(prepared / _RUN_FILE, _encode_record(record))
            _write_new(prepared / _EVENTS_FILE, b"")
            _write_new(prepared / _LOCK_FILE, b"")
            _sync_directory(prepared)
            if target.exists():
                raise FileExistsError("it already exists")
            # A run directory is never empty, so rename cannot replace one.
            os.rename(prepared, target)
            _sync_directory(self._root)
        except OSError as error:
            shutil.rmtree(prepared, ignore_errors=True)
            raise RunStoreError(f"cannot create run '{run_id}': {error}") from error
        return record

    def list_runs(self) -> tuple[str, ...]:
        """Return the sorted IDs of all runs, including corrupt ones."""
        try:
            return tuple(
                sorted(
                    entry.name
                    for entry in self._root.iterdir()
                    if _RUN_ID.fullmatch(entry.name) and entry.is_dir()
                )
            )
        except FileNotFoundError:
            return ()
        except OSError as error:
            raise RunStoreError(f"cannot list {self._root}: {error}") from error

    def load(self, run_id: str) -> RunRecord:
        """Return the current state of a run."""
        path = self._existing(run_id) / _RUN_FILE
        content = _read(path)
        try:
            record = _decode_record(content)
            if record.run_id != run_id:
                raise ValueError(f"it belongs to run '{record.run_id}'")
        except ValueError as error:
            raise CorruptRunError(path, str(error)) from error
        return record

    def events(self, run_id: str) -> tuple[StepEvent, ...]:
        """Return the history, without an interrupted last line."""
        return self._history(run_id)[0]

    def pending_intent(self, run_id: str) -> StepEvent | None:
        """Return the intent that has no result yet."""
        return _pending(self.events(run_id))

    def folder(self, run_id: str) -> Path:
        """Return where a run is stored, to show it to the person."""
        return self._existing(run_id)

    def read_file(self, run_id: str, name: str) -> bytes:
        """Return a file that :meth:`RunOwner.save_file` stored."""
        self.load(run_id)
        path = self._path(run_id).joinpath(*_file_parts(name))
        try:
            return path.read_bytes()
        except (FileNotFoundError, NotADirectoryError) as error:
            raise RunFileMissingError(f"run '{run_id}' has no {name}") from error
        except OSError as error:
            raise RunStoreError(f"cannot read {path}: {error}") from error

    def is_owned(self, run_id: str) -> bool:
        """Return whether a live driver owns the run."""
        descriptor = _try_lock(self._existing(run_id) / _LOCK_FILE, shared=True)
        if descriptor is None:
            return True
        os.close(descriptor)
        return False

    def request_cancel(self, run_id: str) -> None:
        """Ask for the end of a run. This needs no ownership, so a driver can see it."""
        path = self._existing(run_id) / _CANCEL_FILE
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            _sync_directory(path.parent)
        except OSError as error:
            raise RunStoreError(f"cannot write {path}: {error}") from error

    def cancel_requested(self, run_id: str) -> bool:
        """Return whether somebody asked for the end of the run."""
        return (self._existing(run_id) / _CANCEL_FILE).exists()

    @contextmanager
    def own(self, run_id: str) -> Iterator[RunOwner]:
        """Own a run for the duration of the block, or fail within a second."""
        directory = self._existing(run_id)
        descriptor = _lock_soon(directory / _LOCK_FILE)
        if descriptor is None:
            raise RunOwnedError(f"run '{run_id}' is owned by another driver")
        owner = RunOwner(self, run_id, directory, descriptor)
        _live_owners.add(owner)
        try:
            yield owner
        finally:
            _live_owners.discard(owner)
            owner._release()

    def _history(self, run_id: str) -> tuple[tuple[StepEvent, ...], int]:
        """Return the events and their size, once run.json vouches for the format."""
        self.load(run_id)
        return _read_events(self._path(run_id) / _EVENTS_FILE)

    def _path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise RunStoreError(f"invalid run ID {run_id!r}")
        return self._root / run_id

    def _existing(self, run_id: str) -> Path:
        path = self._path(run_id)
        try:
            exists = path.is_dir()
        except OSError as error:
            raise RunStoreError(f"cannot read {path}: {error}") from error
        if not exists:
            raise RunNotFoundError(f"no run '{run_id}' in {self._root}")
        return path


class RunOwner:
    """Write access to one run, handed out by :meth:`RunStore.own`."""

    def __init__(
        self, store: RunStore, run_id: str, directory: Path, lock: int
    ) -> None:
        self.run_id = run_id
        self._store = store
        self._directory = directory
        self._lock: int | None = lock

    @property
    def store(self) -> RunStore:
        """The store that holds this run."""
        return self._store

    def save_position(self, position: RunPosition) -> None:
        """Replace the current position atomically."""
        self._require_active()
        if not isinstance(position, RunPosition):
            raise RunStoreError(f"{position!r} is not a RunPosition")
        current = self._store.load(self.run_id)
        record = RunRecord(current.run_id, current.created_at, position)
        self._replace(self._directory / _RUN_FILE, _encode_record(record))

    def save_file(self, name: str, content: bytes) -> None:
        """Replace one of the run's other files atomically.

        ``name`` is a relative path with ``/``. Its folders are created.
        """
        self._require_active()
        if not isinstance(content, bytes):
            raise RunStoreError("file content must be bytes")
        self._store.load(self.run_id)
        *folders, last = _file_parts(name)
        directory = self._made_folder(folders)
        self._replace(directory / last, content)

    def new_folder(self, name: str) -> Path:
        """Create a folder of the run, for a program that writes its own files.

        ``name`` is spelled as for :meth:`save_file`. It must not exist yet.
        """
        self._require_active()
        self._store.load(self.run_id)
        *folders, last = _file_parts(name)
        directory = self._made_folder(folders) / last
        try:
            os.mkdir(directory, 0o700)
            _sync_directory(directory.parent)
        except OSError as error:
            raise RunStoreError(f"cannot create {directory}: {error}") from error
        return directory

    def record_intent(
        self, step: str, data: Mapping[str, Any] | None = None
    ) -> StepEvent:
        """Record that a step is about to start."""
        return self._append(StepEventKind.INTENT, step, data)

    def record_result(
        self, step: str, data: Mapping[str, Any] | None = None
    ) -> StepEvent:
        """Record how the pending step ended."""
        return self._append(StepEventKind.RESULT, step, data)

    def _made_folder(self, folders: list[str]) -> Path:
        directory = self._directory
        for folder in folders:
            directory = directory / folder
            try:
                with suppress(FileExistsError):
                    os.mkdir(directory, 0o700)
                    _sync_directory(directory.parent)
            except OSError as error:
                raise RunStoreError(f"cannot create {directory}: {error}") from error
        return directory

    def _replace(self, path: Path, content: bytes) -> None:
        temporary = path.parent / f".{path.name}-{secrets.token_hex(8)}"
        try:
            _write_new(temporary, content)
            os.replace(temporary, path)
            _sync_directory(path.parent)
        except OSError as error:
            with suppress(OSError):
                temporary.unlink()
            raise RunStoreError(f"cannot write {path}: {error}") from error

    def _append(
        self, kind: StepEventKind, step: str, data: Mapping[str, Any] | None
    ) -> StepEvent:
        self._require_active()
        path = self._directory / _EVENTS_FILE
        events, complete_size = self._store._history(self.run_id)
        event = StepEvent(
            len(events) + 1, kind, step, _now().isoformat(), _checked_data(data)
        )
        try:
            _check_order(_pending(events), event)
        except ValueError as error:
            raise RunStoreError(f"run '{self.run_id}': {error}") from error
        line = json.dumps(
            {
                "sequence": event.sequence,
                "kind": event.kind.value,
                "step": event.step,
                "at": event.at,
                "data": event.data,
            }
        )
        try:
            _append_line(path, complete_size, line.encode() + b"\n")
        except OSError as error:
            raise RunStoreError(f"cannot write {path}: {error}") from error
        return event

    def _require_active(self) -> None:
        if self._lock is None:
            raise RunStoreError(f"run '{self.run_id}' is no longer owned here")

    def _release(self) -> None:
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None


_live_owners: set[RunOwner] = set()


def _drop_ownership_in_forked_child() -> None:
    """Close inherited locks, which would otherwise outlive the driver."""
    for owner in _live_owners:
        owner._release()
    _live_owners.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_drop_ownership_in_forked_child)


def _file_parts(name: str) -> tuple[str, ...]:
    """Return the parts of a safe file name, refusing the store's own files."""
    parts = tuple(name.split("/")) if isinstance(name, str) else ()
    if not all(_FILE_PART.fullmatch(part) for part in parts) or not parts:
        raise RunStoreError(f"invalid run file name {name!r}")
    if parts[0].casefold() in _OWN_FILES:
        raise RunStoreError(f"{name!r} is written by the store itself")
    return parts


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _try_lock(path: Path, *, shared: bool = False) -> int | None:
    """Return a locked descriptor, or None when a conflicting lock is held."""
    if _fcntl is None:
        raise RunStoreError("run ownership needs POSIX file locks")
    try:
        descriptor = os.open(path, os.O_RDONLY if shared else os.O_RDWR)
    except OSError as error:
        raise RunStoreError(f"cannot open {path}: {error}") from error
    try:
        mode = _fcntl.LOCK_SH if shared else _fcntl.LOCK_EX
        _fcntl.flock(descriptor, mode | _fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except OSError as error:
        os.close(descriptor)
        raise RunStoreError(f"cannot lock {path}: {error}") from error
    return descriptor


def _lock_soon(path: Path) -> int | None:
    """Like _try_lock, but outlast a status check that holds the lock briefly."""
    deadline = time.monotonic() + _LOCK_PATIENCE_SECONDS
    while True:
        descriptor = _try_lock(path)
        if descriptor is not None or time.monotonic() >= deadline:
            return descriptor
        time.sleep(0.001)


def _write_new(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        _write_all(descriptor, content)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _append_line(path: Path, complete_size: int, line: bytes) -> None:
    """Append and sync one line, first dropping an interrupted one."""
    descriptor = os.open(path, os.O_RDWR)
    try:
        if os.fstat(descriptor).st_size > complete_size:
            os.ftruncate(descriptor, complete_size)
        os.lseek(descriptor, complete_size, os.SEEK_SET)
        _write_all(descriptor, line)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_all(descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        remaining = remaining[os.write(descriptor, remaining) :]


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _encode_record(record: RunRecord) -> bytes:
    position = record.position
    value = {
        "version": _VERSION,
        "run_id": record.run_id,
        "created_at": record.created_at,
        "position": {
            "state": position.state.value,
            "stop": position.stop.value if position.stop else None,
            "block": position.block.value if position.block else None,
            "blocked_from": (
                position.blocked_from.value if position.blocked_from else None
            ),
        },
    }
    return json.dumps(value, indent=2).encode() + b"\n"


def _decode_record(content: bytes) -> RunRecord:
    value = _object(_parse(content), _RUN_KEYS)
    if type(value["version"]) is not int or value["version"] != _VERSION:
        raise ValueError(f"unsupported version {value['version']!r}")
    if not isinstance(value["run_id"], str):
        raise ValueError("run_id is not text")
    place = _object(value["position"], _POSITION_KEYS)
    stop, block, origin = place["stop"], place["block"], place["blocked_from"]
    position = RunPosition(
        RunState(place["state"]),
        stop=None if stop is None else StopReason(stop),
        block=None if block is None else BlockReason(block),
        blocked_from=None if origin is None else RunState(origin),
    )
    return RunRecord(value["run_id"], _utc_text(value["created_at"]), position)


def _read(path: Path) -> bytes:
    """Read a file that every run has."""
    try:
        return path.read_bytes()
    except FileNotFoundError as error:
        raise CorruptRunError(path, "the file is missing") from error
    except OSError as error:
        raise RunStoreError(f"cannot read {path}: {error}") from error


def _read_events(path: Path) -> tuple[tuple[StepEvent, ...], int]:
    """Return the complete events and the size in bytes that they occupy."""
    content = _read(path)
    complete = content[: content.rfind(b"\n") + 1]
    events: list[StepEvent] = []
    for number, line in enumerate(complete.split(b"\n")[:-1], start=1):
        try:
            event = _decode_event(line)
            if event.sequence != number:
                raise ValueError(f"sequence {event.sequence} is out of order")
            _check_order(_pending(events), event)
        except ValueError as error:
            raise CorruptRunError(path, f"line {number}: {error}") from error
        events.append(event)
    return tuple(events), len(complete)


def _decode_event(line: bytes) -> StepEvent:
    value = _object(_parse(line), _EVENT_KEYS)
    if type(value["sequence"]) is not int:
        raise ValueError("sequence is not a number")
    if not isinstance(value["data"], dict):
        raise ValueError("data is not an object")
    return StepEvent(
        value["sequence"],
        StepEventKind(value["kind"]),
        value["step"],
        _utc_text(value["at"]),
        value["data"],
    )


def _pending(events: tuple[StepEvent, ...] | list[StepEvent]) -> StepEvent | None:
    if events and events[-1].kind is StepEventKind.INTENT:
        return events[-1]
    return None


def _check_order(pending: StepEvent | None, event: StepEvent) -> None:
    if not isinstance(event.step, str) or not event.step.strip():
        raise ValueError("a step needs a name")
    if event.kind is StepEventKind.INTENT:
        if pending is not None:
            raise ValueError(f"step '{pending.step}' has no result yet")
    elif pending is None:
        raise ValueError(f"step '{event.step}' has a result but no intent")
    elif pending.step != event.step:
        raise ValueError(f"step '{pending.step}' is pending, not '{event.step}'")


def _checked_data(data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a copy of ``data``, refusing anything JSON would change."""
    if data is None:
        return {}
    if not isinstance(data, Mapping):
        raise RunStoreError("event data must be a mapping")
    original = dict(data)
    try:
        copy = json.loads(json.dumps(original, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as error:
        raise RunStoreError(f"event data is not valid JSON: {error}") from error
    if copy != original:
        raise RunStoreError("event data would change when stored as JSON")
    return copy


def _parse(content: bytes) -> object:
    """Parse JSON strictly, reporting every problem as ValueError."""
    try:
        return json.loads(
            content, parse_constant=_refuse_constant, object_pairs_hook=_unique_keys
        )
    except RecursionError as error:
        raise ValueError("it is nested too deeply") from error


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("a key is repeated")
    return value


def _object(value: object, keys: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    if set(value) != keys:
        raise ValueError(f"unexpected or missing keys: {sorted(set(value) ^ keys)}")
    return value


def _utc_text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("a time is not text")
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() != timedelta(0) or moment.isoformat() != value:
        raise ValueError(f"time {value!r} is not ISO 8601 with +00:00")
    return value
