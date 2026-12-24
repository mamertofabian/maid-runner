"""Behavioral contract for the run store and for strict run model inputs.

The store is exercised against real directories, processes and repositories.
New names are imported inside each test so that a missing module fails the test
instead of failing collection.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

# MAID resolves enum members only through module-level imports.
try:
    from maid_runner.orchestration.run_store import StepEventKind
except ModuleNotFoundError:
    pass

needs_posix = pytest.mark.skipif(
    sys.platform == "win32", reason="run ownership needs POSIX file locks"
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _store(tmp_path):
    if sys.platform == "win32":
        pytest.skip("run ownership needs POSIX file locks")
    from maid_runner.orchestration.run_store import RunStore

    return RunStore(tmp_path / "maid-runs")


def _position(state, **reasons):
    from maid_runner.orchestration.run_model import RunPosition, RunState

    return RunPosition(RunState(state), **reasons)


def _run_file(tmp_path, name, run_id="r1"):
    return tmp_path / "maid-runs" / run_id / name


def _python(code, *args, **kwargs):
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(code), *map(str, args)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **kwargs,
    )


# --- Creating and reading runs ---------------------------------------------


def test_created_run_is_drafting_and_readable_by_another_store(tmp_path):
    from maid_runner.orchestration.run_model import start_run
    from maid_runner.orchestration.run_store import RunRecord

    created = _store(tmp_path).create("r1")

    assert isinstance(created, RunRecord)
    assert created.run_id == "r1"
    assert created.position == start_run()
    assert datetime.fromisoformat(created.created_at).utcoffset() == timedelta(0)
    assert _store(tmp_path).load("r1") == created
    assert _store(tmp_path).events("r1") == ()


def test_generated_run_ids_are_distinct_and_listed_in_order(tmp_path):
    store = _store(tmp_path)
    assert store.list_runs() == ()

    ids = [store.create().run_id for _ in range(5)]

    assert len(set(ids)) == 5
    assert store.list_runs() == tuple(sorted(ids))


def test_creating_an_existing_run_is_refused_and_keeps_it(tmp_path):
    from maid_runner.orchestration.run_store import RunStoreError

    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        owner.save_position(_position("needs_input"))

    with pytest.raises(RunStoreError, match="r1"):
        store.create("r1")
    assert store.load("r1").position == _position("needs_input")


@pytest.mark.parametrize(
    "run_id",
    ["", ".", "..", "../x", "a/b", "/tmp/x", "UP", "-x", "a b", "r1\n", "a" * 65],
)
def test_unsafe_run_id_is_refused_by_every_entry_point(tmp_path, run_id):
    from maid_runner.orchestration.run_store import RunStoreError

    store = _store(tmp_path)
    store.create("r1")
    before = sorted(p.name for p in tmp_path.rglob("*"))
    for call in (store.create, store.load, store.events, store.is_owned):
        with pytest.raises(RunStoreError):
            call(run_id)
    with pytest.raises(RunStoreError):
        with store.own(run_id):
            pass
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_missing_run_is_reported_without_creating_it(tmp_path):
    from maid_runner.orchestration.run_store import RunNotFoundError, RunStoreError

    assert issubclass(RunNotFoundError, RunStoreError)
    store = _store(tmp_path)
    for call in (store.load, store.events, store.is_owned, store.pending_intent):
        with pytest.raises(RunNotFoundError, match="absent"):
            call("absent")
    with pytest.raises(RunNotFoundError, match="absent"):
        with store.own("absent"):
            pass
    assert store.list_runs() == ()


def test_every_position_survives_a_round_trip(tmp_path):
    from maid_runner.orchestration.run_model import BlockReason, RunState, StopReason

    positions = [
        _position(state.value)
        for state in RunState
        if state not in (RunState.AWAITING_PERSON, RunState.BLOCKED)
    ]
    positions += [_position("awaiting_person", stop=stop) for stop in StopReason]
    positions += [
        _position("blocked", block=block, blocked_from=RunState.RUNNING)
        for block in BlockReason
    ]
    store = _store(tmp_path)
    created = store.create("r1")
    with store.own("r1") as owner:
        for position in positions:
            owner.save_position(position)
            loaded = _store(tmp_path).load("r1")
            assert loaded.position == position
            assert loaded.created_at == created.created_at


# --- Events ----------------------------------------------------------------


def test_events_keep_order_kind_and_data(tmp_path):
    from maid_runner.orchestration.run_store import StepEvent

    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        intent = owner.record_intent("lock", {"child": "é\n1"})
        assert store.pending_intent("r1") == intent
        result = owner.record_result("lock", {"exit": 0, "paths": ["a", None]})
        assert store.pending_intent("r1") is None
    with store.own("r1") as owner:
        later = owner.record_intent("commit")

    assert store.events("r1") == (intent, result, later)
    assert isinstance(intent, StepEvent)
    assert [event.sequence for event in store.events("r1")] == [1, 2, 3]
    assert [event.kind for event in store.events("r1")] == [
        StepEventKind.INTENT,
        StepEventKind.RESULT,
        StepEventKind.INTENT,
    ]
    assert (StepEventKind.INTENT.value, StepEventKind.RESULT.value) == (
        "intent",
        "result",
    )
    assert [event.step for event in store.events("r1")] == ["lock", "lock", "commit"]
    assert intent.data == {"child": "é\n1"}
    assert result.data == {"exit": 0, "paths": ["a", None]}
    assert later.data == {}
    assert datetime.fromisoformat(later.at).utcoffset() == timedelta(0)
    assert store.pending_intent("r1") == later


def test_history_is_only_ever_appended(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    path = _run_file(tmp_path, "events.jsonl")
    seen = b""
    with store.own("r1") as owner:
        for step in ("one", "two"):
            owner.record_intent(step)
            owner.record_result(step)
            content = path.read_bytes()
            assert content.startswith(seen) and len(content) > len(seen)
            seen = content
    assert seen.count(b"\n") == 4


def test_intents_and_results_must_pair_up(tmp_path):
    from maid_runner.orchestration.run_store import RunStoreError

    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        with pytest.raises(RunStoreError):
            owner.record_result("lock")
        owner.record_intent("lock")
        with pytest.raises(RunStoreError, match="lock"):
            owner.record_intent("commit")
        with pytest.raises(RunStoreError, match="lock"):
            owner.record_result("commit")
        owner.record_result("lock")
    assert [event.step for event in store.events("r1")] == ["lock", "lock"]


@pytest.mark.parametrize(
    "data",
    [{"x": float("nan")}, {"x": object()}, {1: "x"}, {"x": {1: 2}}, ["x"], {"x": (1,)}],
)
def test_data_that_json_would_change_is_refused_before_writing(tmp_path, data):
    from maid_runner.orchestration.run_store import RunStoreError

    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        with pytest.raises(RunStoreError):
            owner.record_intent("lock", data)
        with pytest.raises(RunStoreError):
            owner.record_intent(" ")
        assert store.events("r1") == ()
        owner.record_intent("lock", {"x": [1, 1.5, True, None, {"y": "z"}]})


# --- Ownership -------------------------------------------------------------


def test_second_driver_is_refused_until_the_first_leaves(tmp_path):
    from maid_runner.orchestration.run_store import RunOwnedError, RunStoreError

    assert issubclass(RunOwnedError, RunStoreError)
    store = _store(tmp_path)
    store.create("r1")
    store.create("r2")
    assert store.is_owned("r1") is False
    with store.own("r1") as owner:
        assert store.is_owned("r1") is True
        assert store.is_owned("r2") is False
        started = time.monotonic()
        with pytest.raises(RunOwnedError, match="r1"):
            with _store(tmp_path).own("r1"):
                pass
        assert time.monotonic() - started < 5
        assert store.is_owned("r1") is True
        with store.own("r2"):
            owner.record_intent("still-owner")
        assert store.load("r1").run_id == "r1"
    assert store.is_owned("r1") is False
    with store.own("r1"):
        pass


_CHECKER = """
import fcntl, sys, time
from pathlib import Path
from maid_runner.orchestration.run_store import RunStore

held, pause = float(sys.argv[2]), float(sys.argv[3])
real = fcntl.flock

def slow(*args):
    real(*args)
    time.sleep(held)

if held:
    fcntl.flock = slow
store = RunStore(Path(sys.argv[1]))
print("checking", flush=True)
while True:
    store.is_owned("r1")
    time.sleep(pause)
"""


def test_status_checks_never_cause_a_driver_to_be_refused(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    # Each check keeps its lock for 20 ms, so nearly every start meets one.
    checker = _python(_CHECKER, tmp_path / "maid-runs", 0.02, 0.005)
    try:
        assert checker.stdout.readline().strip() == "checking"
        for _ in range(30):
            with store.own("r1"):
                pass
        assert checker.poll() is None
    finally:
        checker.kill()
        checker.communicate(timeout=10)


def test_concurrent_status_checks_never_report_a_phantom_driver(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    checker = _python(_CHECKER, tmp_path / "maid-runs", 0.02, 0)
    try:
        assert checker.stdout.readline().strip() == "checking"
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            assert store.is_owned("r1") is False
        assert checker.poll() is None
    finally:
        checker.kill()
        checker.communicate(timeout=10)


def test_store_never_proceeds_without_file_locks(tmp_path):
    _store(tmp_path).create("r1")
    process = _python(
        """
        import sys
        from pathlib import Path
        sys.modules["fcntl"] = None
        from maid_runner.orchestration.run_store import RunStore, RunStoreError
        store = RunStore(Path(sys.argv[1]))
        print(store.load("r1").run_id)
        for attempt in (lambda: store.is_owned("r1"), store.own("r1").__enter__):
            try:
                attempt()
            except RunStoreError:
                print("refused")
        """,
        tmp_path / "maid-runs",
    )
    output, errors = process.communicate(timeout=30)
    assert output.split() == ["r1", "refused", "refused"], errors


def test_owner_cannot_write_after_leaving(tmp_path):
    from maid_runner.orchestration.run_store import RunOwner, RunStoreError

    store = _store(tmp_path)
    created = store.create("r1")
    with store.own("r1") as owner:
        assert isinstance(owner, RunOwner)
        assert owner.run_id == "r1"
    for write in (
        lambda: owner.save_position(_position("needs_input")),
        lambda: owner.record_intent("lock"),
        lambda: owner.record_result("lock"),
    ):
        with pytest.raises(RunStoreError):
            write()
    assert store.load("r1") == created
    assert store.events("r1") == ()


def test_ownership_ends_when_the_body_fails(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    with pytest.raises(KeyError):
        with store.own("r1"):
            raise KeyError("boom")
    assert store.is_owned("r1") is False


def test_killed_driver_releases_the_run(tmp_path):
    from maid_runner.orchestration.run_store import RunOwnedError

    store = _store(tmp_path)
    store.create("r1")
    driver = _python(
        """
        import sys
        from pathlib import Path
        from maid_runner.orchestration.run_store import RunStore
        with RunStore(Path(sys.argv[1])).own("r1") as owner:
            owner.record_intent("agent")
            print("owned", flush=True)
            sys.stdin.read()
        """,
        tmp_path / "maid-runs",
    )
    try:
        assert driver.stdout.readline().strip() == "owned"
        assert store.is_owned("r1") is True
        with pytest.raises(RunOwnedError):
            with store.own("r1"):
                pass
    finally:
        driver.kill()
        driver.communicate(timeout=10)
    assert driver.returncode == -signal.SIGKILL
    assert store.pending_intent("r1").step == "agent"
    with store.own("r1") as owner:
        owner.record_result("agent", {"interrupted": True})


def test_surviving_child_process_does_not_keep_ownership(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1"):
        child = _python("import sys; sys.stdin.read()", close_fds=False)
    try:
        assert child.poll() is None
        assert store.is_owned("r1") is False
        with store.own("r1"):
            pass
    finally:
        child.kill()
        child.communicate(timeout=10)


def test_forked_child_neither_keeps_nor_uses_ownership(tmp_path):
    _store(tmp_path).create("r1")
    process = _python(
        """
        import os, sys
        from pathlib import Path
        from maid_runner.orchestration.run_store import RunStore, RunStoreError
        store = RunStore(Path(sys.argv[1]))
        wait, release = os.pipe()
        report, say = os.pipe()
        with store.own("r1") as owner:
            child = os.fork()
            if child == 0:
                os.close(release)
                try:
                    owner.record_intent("child")
                    os.write(say, b"wrote")
                except RunStoreError:
                    os.write(say, b"refused")
                os.read(wait, 1)
                os._exit(0)
            print(os.read(report, 20).decode())
            print(store.is_owned("r1"))
            owner.record_intent("parent")
        print(store.is_owned("r1"))
        with store.own("r1"):
            print("owned again")
        os.close(release)
        os.waitpid(child, 0)
        """,
        tmp_path / "maid-runs",
    )
    output, errors = process.communicate(timeout=30)
    assert output.splitlines() == ["refused", "True", "False", "owned again"], errors


def test_reading_and_status_checks_change_no_file(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    run = tmp_path / "maid-runs" / "r1"
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in run.iterdir()}
    assert store.is_owned("r1") is False
    store.load("r1")
    store.events("r1")
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in run.iterdir()}
    assert after == before


def test_owner_refuses_a_position_of_the_wrong_type(tmp_path):
    from maid_runner.orchestration.run_store import RunStoreError

    store = _store(tmp_path)
    created = store.create("r1")
    with store.own("r1") as owner:
        for value in ("running", None):
            with pytest.raises(RunStoreError):
                owner.save_position(value)
    assert store.load("r1") == created


# --- Interrupted writes ----------------------------------------------------

# Forks one driver per kill point. The nth call to a patched os function is
# replaced by SIGKILL; a write first stores half of its bytes.
_KILL_SCRIPT = """
import json, os, signal, sys
from pathlib import Path
from maid_runner.orchestration.run_model import RunPosition, RunState
from maid_runner.orchestration.run_store import RunStore

OPS = ("open", "mkdir", "write", "fsync", "replace", "rename", "link", "ftruncate")
base = Path(sys.argv[1])


def arm(kill_at, trace):
    seen = [0]
    def wrap(name, real):
        def call(*args, **kwargs):
            seen[0] += 1
            if seen[0] == kill_at:
                if name == "write":
                    real(args[0], bytes(args[1])[: len(args[1]) // 2])
                os.kill(os.getpid(), signal.SIGKILL)
            os_write(trace, (name + "\\n").encode())
            return real(*args, **kwargs)
        return call
    os_write = os.write
    for name in OPS:
        setattr(os, name, wrap(name, getattr(os, name)))


def drive(store):
    store.create("r1")
    with store.own("r1") as owner:
        owner.record_intent("draft", {"note": "x" * 40})
        owner.save_position(RunPosition(RunState.NEEDS_INPUT))
        owner.record_result("draft", {"ok": True})


def inspect(root):
    store = RunStore(root)
    out = {"exists": "r1" in store.list_runs()}
    if not out["exists"]:
        drive(store)
        out["recovered"] = len(store.events("r1")) == 2
        return out
    raw = root / "r1" / "events.jsonl"
    text = raw.read_bytes() if raw.exists() else b""
    out["torn"] = bool(text) and not text.endswith(b"\\n")
    out["state"] = store.load("r1").position.state.value
    before = store.events("r1")
    out["kinds"] = [event.kind.value for event in before]
    with store.own("r1") as owner:
        if store.pending_intent("r1") is None:
            owner.record_intent("draft")
        owner.record_result("draft", {"recovered": True})
        owner.save_position(RunPosition(RunState.DRAFTING))
    after = RunStore(root).events("r1")
    out["recovered"] = (
        after[: len(before)] == before
        and len(after) % 2 == 0
        and store.load("r1").position.state is RunState.DRAFTING
    )
    return out


results = []
for kill_at in range(1, 400):
    root = base / str(kill_at) / "maid-runs"
    root.parent.mkdir(parents=True)
    log = root.parent / "trace"
    pid = os.fork()
    if pid == 0:
        trace = os.open(log, os.O_CREAT | os.O_WRONLY)
        try:
            arm(kill_at, trace)
            drive(RunStore(root))
        except BaseException:
            os._exit(3)
        os._exit(0)
    status = os.waitpid(pid, 0)[1]
    killed = os.WIFSIGNALED(status)
    entry = {"killed": killed, "exit": None if killed else os.WEXITSTATUS(status)}
    entry["trace"] = log.read_text().split()
    entry.update(inspect(root))
    results.append(entry)
    if not killed:
        break
print(json.dumps(results))
"""


@needs_posix
def test_a_driver_killed_at_any_write_point_leaves_a_readable_run(tmp_path):
    import maid_runner.orchestration.run_store  # noqa: F401  (clear red failure)

    process = _python(_KILL_SCRIPT, tmp_path)
    output, errors = process.communicate(timeout=60)
    assert process.returncode == 0, errors
    *interrupted, completed = json.loads(output)

    assert completed["exit"] == 0
    assert completed["state"] == "needs_input"
    assert completed["kinds"] == ["intent", "result"]
    trace = completed["trace"]
    assert len(interrupted) == len(trace)
    # The store must write through os functions, or this test proves nothing.
    assert trace.count("write") >= 4
    assert trace.count("fsync") >= 4
    assert trace.count("replace") + trace.count("rename") >= 2
    for index, name in enumerate(trace):
        if name in ("replace", "rename"):
            written = max(i for i in range(index) if trace[i] == "write")
            assert "fsync" in trace[written:index], "replaced before it was synced"
        if name in ("write", "replace", "rename"):
            following = trace[index + 1 :]
            changes = ("write", "replace", "rename")
            until = next(
                (i for i, op in enumerate(following) if op in changes), len(following)
            )
            assert "fsync" in following[:until], f"{name} was never synced"

    allowed = [
        ("drafting", []),
        ("drafting", ["intent"]),
        ("needs_input", ["intent"]),
        ("needs_input", ["intent", "result"]),
    ]
    order = []
    for point, outcome in enumerate(interrupted, start=1):
        assert outcome["killed"], point
        assert outcome["recovered"], point
        if outcome["exists"]:
            order.append(allowed.index((outcome["state"], outcome["kinds"])))
    assert order == sorted(order), "a later kill point showed an earlier run"
    assert set(order) >= {0, 1, 2}
    assert any(outcome.get("torn") for outcome in interrupted)


def test_unfinished_last_line_is_ignored_then_replaced(tmp_path):
    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        intent = owner.record_intent("lock")
    path = _run_file(tmp_path, "events.jsonl")
    whole = path.read_bytes()
    path.write_bytes(whole + b'{"sequence": 2, "ki')

    assert store.events("r1") == (intent,)
    assert store.pending_intent("r1") == intent
    with store.own("r1") as owner:
        result = owner.record_result("lock")
    assert store.events("r1") == (intent, result)
    assert path.read_bytes().startswith(whole)


# --- Corrupt state ---------------------------------------------------------


def _changed(**changes):
    def apply(content):
        return json.dumps({**json.loads(content), **changes}).encode()

    return apply


def _without(key):
    def apply(content):
        value = json.loads(content)
        del value[key]
        return json.dumps(value).encode()

    return apply


def _partial_place(content):
    value = json.loads(content)
    del value["position"]["blocked_from"]
    return json.dumps(value).encode()


def _place(**changes):
    plain = {"state": "running", "stop": None, "block": None, "blocked_from": None}
    return _changed(position={**plain, **changes})


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda content: b"",
        lambda content: content[: len(content) // 2],
        lambda content: b"[]",
        lambda content: b"\xff\xfe",
        _changed(version=99),
        _changed(version=True),
        _changed(run_id="other"),
        _changed(created_at=5),
        _changed(created_at="yesterday"),
        _changed(position="running"),
        _changed(surprise=1),
        _without("position"),
        _without("version"),
        _place(state="flying"),
        _place(state="blocked"),
        _place(stop="weaker_test"),
        _place(extra=None),
        _partial_place,
        _changed(created_at="2026-12-24T08:00:00+08:00"),
        _changed(created_at="2026-12-24T08:00:00"),
        _changed(created_at="2026-12-24T08:00:00Z"),
        lambda content: b"[" * 100_000,
        lambda content: content.replace(b"{", b'{"version": 1, ', 1),
    ],
)
def test_corrupt_run_file_fails_with_its_path_and_is_left_alone(tmp_path, corrupt):
    from maid_runner.orchestration.run_store import CorruptRunError, RunStoreError

    assert issubclass(CorruptRunError, RunStoreError)
    store = _store(tmp_path)
    store.create("r1")
    store.create("r2")
    path = _run_file(tmp_path, "run.json")
    path.write_bytes(_place()(path.read_bytes()))
    assert store.load("r1").position == _position("running")
    broken = corrupt(path.read_bytes())
    path.write_bytes(broken)

    with pytest.raises(CorruptRunError) as caught:
        store.load("r1")
    assert caught.value.path == path
    assert str(path) in str(caught.value)
    with pytest.raises(CorruptRunError):
        with store.own("r1") as owner:
            owner.save_position(_position("drafting"))
    # run.json also vouches for the format of the history.
    for read in (store.events, store.pending_intent):
        with pytest.raises(CorruptRunError):
            read("r1")
    with pytest.raises(CorruptRunError):
        with store.own("r1") as owner:
            owner.record_intent("lock")
    assert _run_file(tmp_path, "events.jsonl").read_bytes() == b""
    assert path.read_bytes() == broken
    assert store.list_runs() == ("r1", "r2")
    assert store.load("r2").run_id == "r2"


def test_missing_run_file_is_corrupt_not_absent(tmp_path):
    from maid_runner.orchestration.run_store import CorruptRunError

    store = _store(tmp_path)
    store.create("r1")
    path = _run_file(tmp_path, "run.json")
    path.unlink()
    with pytest.raises(CorruptRunError) as caught:
        store.load("r1")
    assert caught.value.path == path
    assert store.list_runs() == ("r1",)


def test_missing_history_is_corrupt_not_empty(tmp_path):
    from maid_runner.orchestration.run_store import CorruptRunError

    store = _store(tmp_path)
    store.create("r1")
    path = _run_file(tmp_path, "events.jsonl")
    assert path.read_bytes() == b""
    path.unlink()
    with pytest.raises(CorruptRunError) as caught:
        store.events("r1")
    assert caught.value.path == path
    with pytest.raises(CorruptRunError):
        with store.own("r1") as owner:
            owner.record_intent("lock")
    assert not path.exists()


def _line(index, **changes):
    def apply(lines):
        lines[index] = json.dumps({**json.loads(lines[index]), **changes})
        return lines

    return apply


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda lines: [lines[0], "not json", *lines[2:]],
        lambda lines: [lines[0], "", *lines[1:]],
        lambda lines: [lines[0], "[]", *lines[2:]],
        lambda lines: lines[1:],
        lambda lines: [lines[0], lines[0], *lines[1:]],
        lambda lines: [lines[0], *lines[2:]],
        _line(1, kind="guess"),
        _line(1, step="commit"),
        _line(1, step=7),
        _line(1, sequence="2"),
        _line(1, data=[]),
        _line(1, at="later"),
        _line(1, surprise=1),
        _line(2, kind="result"),
        lambda lines: [*lines[:3], "not json"],
        _line(0, sequence=True),
        _line(1, data={"x": float("inf")}),
        lambda lines: [lines[0].replace("{", '{"step": "lock", ', 1), *lines[1:]],
        _line(1, at="2026-12-24T08:00:00+08:00"),
    ],
)
@pytest.mark.parametrize("tail", [b"", b'{"sequence": 5, "ki'])
def test_corrupt_history_fails_with_its_path_and_is_left_alone(tmp_path, corrupt, tail):
    from maid_runner.orchestration.run_store import CorruptRunError

    store = _store(tmp_path)
    store.create("r1")
    with store.own("r1") as owner:
        for step in ("lock", "promote"):
            owner.record_intent(step)
            owner.record_result(step)
    path = _run_file(tmp_path, "events.jsonl")
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_bytes(("\n".join(corrupt(lines)) + "\n").encode() + tail)
    broken = path.read_bytes()

    for read in (store.events, store.pending_intent):
        with pytest.raises(CorruptRunError) as caught:
            read("r1")
        assert caught.value.path == path
        assert str(path) in str(caught.value)
    with pytest.raises(CorruptRunError):
        with store.own("r1") as owner:
            owner.record_intent("commit")
    assert path.read_bytes() == broken


# --- Privacy ---------------------------------------------------------------


def test_run_data_is_private_even_with_an_open_umask(tmp_path):
    store = _store(tmp_path)
    previous = os.umask(0)
    try:
        store.create("r1")
        with store.own("r1") as owner:
            owner.record_intent("lock")
            owner.save_position(_position("needs_input"))
    finally:
        os.umask(previous)

    root = tmp_path / "maid-runs"
    entries = [root, *root.rglob("*")]
    assert {"run.json", "events.jsonl"} <= {entry.name for entry in entries}
    for entry in entries:
        expected = 0o700 if entry.is_dir() else 0o600
        assert stat.S_IMODE(entry.stat().st_mode) == expected, entry


# --- Location --------------------------------------------------------------


def _git(cwd, *args):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    clean.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(
        ["git", *identity, *args],
        cwd=cwd,
        env=clean,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repository(tmp_path):
    main = tmp_path / "main repo"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "base")
    _git(main, "worktree", "add", "-q", "../linked", "-b", "linked")
    (main / "sub").mkdir()
    return main


@needs_posix
def test_run_is_visible_from_every_worktree_and_unknown_to_git(repository):
    from maid_runner.orchestration.run_store import RunStore, find_run_root

    linked = repository.parent / "linked"
    root = find_run_root(repository)
    assert root == repository.resolve() / ".git" / "maid-runs"
    assert find_run_root(linked) == root
    assert find_run_root(repository / "sub") == root

    created = RunStore(find_run_root(linked)).create("r1")
    with RunStore(root).own("r1"):
        assert RunStore(find_run_root(linked)).is_owned("r1") is True
    assert RunStore(root).load("r1") == created
    for tree in (repository, linked):
        assert _git(tree, "status", "--porcelain") == ""


def test_inherited_git_variables_cannot_redirect_the_store(
    repository, tmp_path, monkeypatch
):
    from maid_runner.orchestration.run_store import find_run_root

    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_COMMON_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(repository))
    root = repository.resolve() / ".git" / "maid-runs"
    assert find_run_root(repository) == root
    assert find_run_root(repository / "sub") == root


def test_location_outside_a_repository_is_refused(tmp_path):
    from maid_runner.orchestration.run_store import RunStoreError, find_run_root

    if not any((parent / ".git").exists() for parent in tmp_path.parents):
        with pytest.raises(RunStoreError, match="repository"):
            find_run_root(tmp_path)
    with pytest.raises(RunStoreError):
        find_run_root(tmp_path / "absent")


# --- Strict run model inputs -----------------------------------------------


@pytest.mark.parametrize(
    "field",
    ["approval_current", "drafts_committed", "driver_live", "delivery_conditions_met"],
)
@pytest.mark.parametrize("value", ["false", "", None, 0, 1])
def test_run_facts_accept_only_real_booleans(field, value):
    from maid_runner.orchestration.run_model import RunFacts

    assert getattr(RunFacts(**{field: True}), field) is True
    assert getattr(RunFacts(**{field: False}), field) is False
    with pytest.raises(ValueError, match=field):
        RunFacts(**{field: value})


@pytest.mark.parametrize(
    "conditions", [None, "feedback_given", {"feedback_given"}, ["feedback_given"]]
)
def test_run_facts_accept_only_a_frozen_set_of_conditions(conditions):
    from maid_runner.orchestration.run_model import ResumeCondition, RunFacts

    RunFacts(resume_conditions=frozenset({ResumeCondition.FEEDBACK_GIVEN}))
    with pytest.raises(ValueError, match="resume_conditions"):
        RunFacts(resume_conditions=conditions)
    with pytest.raises(ValueError, match="resume_conditions"):
        RunFacts(resume_conditions=frozenset({"feedback_given"}))


def test_run_position_refuses_text_in_place_of_enums():
    from maid_runner.orchestration.run_model import (
        BlockReason,
        RunPosition,
        RunState,
        StopReason,
    )

    stop, block = StopReason.WEAKER_TEST, BlockReason.NO_PROGRESS
    RunPosition(RunState.AWAITING_PERSON, stop=stop)
    RunPosition(RunState.BLOCKED, block=block, blocked_from=RunState.RUNNING)
    for build in (
        lambda: RunPosition("running"),
        lambda: RunPosition("blocked"),
        lambda: RunPosition(RunState.AWAITING_PERSON, stop="weaker_test"),
        lambda: RunPosition(
            RunState.BLOCKED, block="no_progress", blocked_from=RunState.RUNNING
        ),
        lambda: RunPosition(RunState.BLOCKED, block=block, blocked_from="running"),
    ):
        with pytest.raises(ValueError):
            build()


def test_advance_refuses_text_in_place_of_enums():
    from maid_runner.orchestration.run_model import (
        InvalidTransitionError,
        RunEvent,
        RunFacts,
        RunPosition,
        RunState,
        advance,
    )

    running, facts = RunPosition(RunState.RUNNING), RunFacts()
    for event, reasons in (
        ("cancel", {}),
        (RunEvent.PERSON_NEEDED, {"stop": "weaker_test"}),
        (RunEvent.BLOCK, {"block": "no_progress"}),
    ):
        with pytest.raises(InvalidTransitionError):
            advance(running, event, facts, **reasons)


def test_run_plan_refuses_values_that_are_not_tuples_of_text():
    from maid_runner.orchestration.run_model import (
        AcceptanceCriterion,
        PlannedChild,
        RunPlan,
    )

    child = PlannedChild("a", (), ("t",))
    criterion = AcceptanceCriterion("AC-1", "works", "a")
    valid = {
        "goal": "g",
        "children": (child,),
        "criteria": (criterion,),
        "assumptions": ("x",),
        "out_of_scope": (),
    }
    hash(RunPlan(**valid))
    for field, value in (
        ("goal", 1),
        ("children", [child]),
        ("children", ("a",)),
        ("criteria", [criterion]),
        ("criteria", ("AC-1",)),
        ("assumptions", "x"),
        ("assumptions", (1,)),
        ("out_of_scope", ["x"]),
    ):
        with pytest.raises(ValueError, match=field):
            RunPlan(**{**valid, field: value})
    for args, field in (
        ((1, (), ("t",)), "slug"),
        (("b", "a", ("t",)), "depends_on"),
        (("b", ["a"], ("t",)), "depends_on"),
        (("b", (), "t"), "planned_tests"),
        (("b", (), (1,)), "planned_tests"),
    ):
        with pytest.raises(ValueError, match=field):
            PlannedChild(*args)
    for args, field in (
        ((1, "t", "a"), "id"),
        (("AC-1", None, "a"), "text"),
        (("AC-1", "t", 1), "child"),
    ):
        with pytest.raises(ValueError, match=field):
            AcceptanceCriterion(*args)
