"""Behavioral contract for the recovery of a run at every step (136-18)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.orchestration.run_child import (
    LOCK,
    PROMOTED,
    change_step,
    change_verdict,
    child_draft,
    code_step,
    code_verdict,
    planner_step,
    verdict_step,
)
from tests.orchestration.run_harness import DRAFT, git, review_step
from tests.orchestration.test_child_queue import (
    FINAL,
    FIRST,
    SECOND,
    SLUGS,
    Queue,
    _author,
    _coder,
    _module,
    _test,
)

from tests.orchestration.test_reopened_contracts import STRICTER, WIDER, _wider
from tests.orchestration.test_whole_run import _final, _finding

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="sessions run under supervision"
)

# Answers by role and child, so that a session that is repeated gets the same answer.
_CLI = """#!{python}
import json, os, pathlib, subprocess, sys
steps = json.loads(pathlib.Path({steps!r}).read_text())
sys.stdin.buffer.read()
role = os.environ["MAID_RUN_SESSION"]
active = os.environ.get("MAID_ACTIVE_MANIFEST", "")
schema = pathlib.Path(sys.argv[sys.argv.index("--schema") + 1]).read_text()
if role == "implementation_reviewer" and '"child"' in schema:
    role = "run_reviewer"
slug = pathlib.Path(active).name.partition(".")[0]
answers = steps.get(f"{{role}} {{slug}}") or steps[role]
log = subprocess.run(["git", "log", "--format=%s"], capture_output=True, text=True)


def holds(condition):
    kind, name, text = condition
    if "committed" in kind:
        return (kind == "committed") == (f"Add {{name}}" in log.stdout)
    path = pathlib.Path(name)
    return (kind == "has") == (path.exists() and text in path.read_text())


step = next(step for conditions, step in answers if all(map(holds, conditions)))
with open({steps!r} + ".log", "a") as log:
    log.write(f"{{role}} {{slug}}\\n")
for name, text in step.get("write", {{}}).items():
    path = pathlib.Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
sys.stdout.write(step["stdout"])
"""
# What differs between two drivers that do the same.
_CHANGING = re.compile(
    r"\d{4}-\d\d-\d\dT[\d:.+Z-]+|\b[0-9a-f]{7,64}\b|\d+\.\d+(e-\d+)?|/\d{4}\b"
    r"|/tmp[a-z0-9_]{8}(?=\.)"  # A temporary file
)
_MOST_DRIVERS = 900


class Deaths:
    """Ends each driver at the first place where none died before.

    Each part of a test takes some of the places. All parts must give a place the same
    key, or some places belong to nobody. Without a part nothing dies, and the places
    are only written down.
    """

    def __init__(self, run, folder, part=None, parts=1) -> None:
        self.file = folder / "deaths.json"
        self.file.write_text("[]")
        self._reached = folder / "reached.txt"
        self._part, self._parts = part, parts
        self._names = {str(folder): "FOLDER", run.id: "RUN"}

    @property
    def seen(self):
        return json.loads(self.file.read_text())

    @property
    def reached(self):
        return set(self._reached.read_text().splitlines())

    def would_die(self, *place):
        text, key = self._key(place)
        if self._part is None:
            with self._reached.open("a") as reached:
                reached.write(f"{text!r}\n")
            return False
        ours = int(key[:8], 16) % self._parts == self._part
        return ours and key not in [item[0] for item in self.seen]

    def reach(self, *place):
        """Called in a driver, before and after everything that has an effect."""
        if self.would_die(*place):
            text, key = self._key(place)
            self.file.write_text(json.dumps([*self.seen, [key, text[:300]]]))
            os._exit(9)

    def _key(self, place):
        text = " ".join(map(str, place))
        for name, shown in self._names.items():
            text = text.replace(name, shown)
        text = _CHANGING.sub("#", text)
        return text, hashlib.sha256(text.encode()).hexdigest()

    def install(self):
        """Let the store of this process die. Only for a process of its own."""
        from maid_runner.orchestration.run_store import RunOwner

        for name in ("save_position", "save_file", "_append"):
            real = getattr(RunOwner, name)

            def dying(owner, *arguments, _name=name, _real=real):
                # Most results look the same, so the step that they end belongs to it.
                pending = owner.store.pending_intent(owner.run_id)
                step = pending.data.get("purpose", pending.step) if pending else ""
                self.reach("before", _name, *arguments, step)
                result = _real(owner, *arguments)
                self.reach("after", _name, *arguments, step)
                return result

            setattr(RunOwner, name, dying)
        self._install_effects()

    def _install_effects(self):
        """Let it also die around commands and commits, and with half a file."""
        from maid_runner.orchestration import child_commit, run_session

        for module, name in (
            (run_session, "run_driver_command"),
            (child_commit, "commit_paths"),
        ):
            real = getattr(module, name)

            def dying(*arguments, _name=name, _real=real, **options):
                place = _name, arguments[0]
                if _name == "commit_paths":
                    place = _name, sorted(arguments[1]), arguments[2]
                self.reach("before", *place)
                result = _real(*arguments, **options)
                self.reach("after", *place)
                return result

            setattr(module, name, dying)
        remove = Path.unlink

        def unlink(path, *arguments, **options):
            self.reach("before", "unlink", path)
            remove(path, *arguments, **options)
            self.reach("after", "unlink", path)

        Path.unlink = unlink
        whole = Path.write_bytes

        def half(path, content):
            place = ("within", "write_bytes", path, content)
            if self.would_die(*place):
                whole(path, content[: len(content) // 2])
                self.reach(*place)
            return whole(path, content)

        Path.write_bytes = half


class Driven(Queue):
    """A run whose drivers are processes that can die."""

    def answer_by_role(self, folder, eventful=False):
        """Each role has steps with conditions about the files. The first match counts."""
        steps = {
            "test_reviewer": [([], verdict_step())],
            "implementation_reviewer": [([], code_verdict())],
            "run_reviewer": [([], FINAL[0])],
        }
        for slug in SLUGS:
            steps[f"test_author {slug}"] = [([], _author(slug))]
            steps[f"implementer {slug}"] = [([], _coder(slug))]
        if eventful:
            self._add_events(steps)
        self.steps = folder / "steps.json"
        self.steps.write_text(json.dumps(steps))
        script = _CLI.format(python=sys.executable, steps=str(self.steps))
        self.cli.executable.write_text(script)

    def _add_events(self, steps):
        """A changed contract, two changed tests and a child that is reopened."""
        manifest, test = PROMOTED.format(FIRST), _test(FIRST)
        locked, narrow = ("has", manifest, "goal"), ("lacks", manifest, "name: by")
        open_child = ("uncommitted", FIRST, "")
        run = SimpleNamespace(owner=SimpleNamespace(store=self.store, run_id=self.id))
        draft = child_draft(FIRST, tests=["test_higher"])
        # As the stand-in for maid promotes it.
        promoted = _wider(draft.replace("2026-12-24T00", "2026-12-25T09"))
        named = STRICTER + "\n\n# named\n"
        steps["planner"] = [([], planner_step(run, {manifest: promoted}))]
        steps["plan_reviewer"] = [([], review_step())]
        steps["test_reviewer"].insert(0, ([locked, open_child], change_verdict()))
        steps[f"test_author {FIRST}"][:0] = [
            ([locked, ("has", test, "by=2")], change_step({test: named})),
            ([locked], change_step({test: STRICTER})),
        ]
        steps[f"implementer {FIRST}"] = [
            ([narrow], code_step({}, gap="It needs a number")),
            ([], code_step(WIDER)),
        ]
        steps["implementation_reviewer"].insert(
            0, ([("lacks", test, "# named")], code_verdict(tests=["No name"]))
        )
        steps[f"implementer {SECOND}"].insert(
            0, ([("committed", SECOND, "")], _coder(SECOND, "1 + 1"))
        )
        found = _final(_finding(SECOND, "Show the unit"))
        steps["run_reviewer"].insert(0, ([("lacks", "show_limit.py", "1 + 1")], found))
        self._lock_by_content(manifest, test)

    def _lock_by_content(self, manifest, test):
        """The stand-in for maid knows which files the lock of the first child covers."""
        lock = LOCK.format(FIRST)
        red = (
            '{"locked": true, "red_evidence_valid": true, "test_files": {"T": {"match": '
            '%s}}, "red_evidence": {"commands": [{"command": "pytest x", "exit_code": 1,'
            ' "output_tail": "1 failed in 1s"}]}}'
        ).replace('"T"', f'"{test}"')
        state = (
            f"state=$(grep -c 'by=2' {test})$(grep -c '# named' {test})"
            f"$(grep -c 'name: by' {manifest}); "
        )
        self.answers(
            **{
                "plan status": {
                    "sh": f"{state} if [ $state = 000 ] || grep -q $state {lock}; "
                    f"then echo '{red % 'true'}'; else echo '{red % 'false'}'; exit 1; fi"
                },
                "plan revise": {
                    "sh": f"""{state} echo "{{\\"s\\": $state}}" > {lock}"""
                },
            }
        )

    def driver(self, deaths=None):
        """Resume the run in a process of its own. Return how that process ended."""
        child = os.fork()
        if child == 0:
            code = 99
            try:
                code = 98
                if deaths is not None:
                    deaths.install()
                self._drive()
                code = 0
            except BaseException as error:  # Shown by the test that waits for it.
                self.steps.with_name("error.txt").write_text(repr(error))
            finally:
                os._exit(code)
        _, status = os.waitpid(child, 0)
        return os.waitstatus_to_exitcode(status)

    def _drive(self):
        """What maid run resume does."""
        from maid_runner.orchestration.run_control import continue_run, resume_run

        if self.state == "ready":
            return  # The last one died after the last write.
        if self.state == "awaiting_approval":
            self.approve()
        else:
            resume_run(self.store, self.id, adapters=self.adapters)
        continue_run(self.store, self.id, self.adapters, start=True)

    @property
    def left(self):
        """The position and what a person would read."""
        from maid_runner.orchestration.run_view import describe_run

        data = describe_run(self.store, self.id)
        return data["state"], data["reason"], data["detail"], data["next"]


@pytest.fixture
def planned(tmp_path, monkeypatch, capsys):
    return Driven(tmp_path, monkeypatch, capsys).planned()


def _die_everywhere(run, deaths):
    """Start drivers until one ends by itself, and let the person approve changes."""
    folder = deaths.file.parent
    for _ in range(_MOST_DRIVERS):
        code = run.driver(deaths)
        if code != 9 and not (code == 0 and run.state == "awaiting_approval"):
            break
    last = deaths.seen[-1][1] if deaths.seen else "nowhere"
    error = folder / "error.txt"
    said = error.read_text() if error.exists() else ""
    assert (code, run.left[0]) == (0, "ready"), f"{last}: {said} {run.left}"


def _approved(run):
    """What was approved in turn. Who dies while recording it is asked once more."""
    from maid_runner.orchestration.approval import load_approvals

    found = []
    for item in load_approvals(run.store, run.id):
        contracts = [contract.contract for contract in item.contracts]
        if contracts not in found:
            found.append(contracts)
    return found


def _revisions(run):
    from maid_runner.orchestration.run_store import StepEventKind

    return [
        event.data.get("form")
        for event in run.store.events(run.id)
        if event.step == "lock_revision" and event.kind is StepEventKind.RESULT
    ]


def _contents(run):
    """The committed files, without what holds a time."""
    found = {}
    for name in git(run.tree, "ls-files").split():
        text = (run.tree / name).read_text()
        found[name] = _CHANGING.sub("#", text).replace(run.id, "RUN")
    return found


def test_each_place_is_the_same_one_in_every_part(tmp_path, monkeypatch, capsys):
    """Otherwise a place belongs to no part, and no driver dies there."""
    found = []
    for name in ("one", "another"):
        folder = tmp_path / name
        folder.mkdir()
        run = Driven(folder, monkeypatch, capsys).planned()
        run.answer_by_role(folder, eventful=True)
        deaths = Deaths(run, folder)
        while run.state != "ready":
            assert run.driver(deaths) == 0, run.left
        found.append(deaths.reached)

    assert sorted(found[0] ^ found[1]) == []
    shown = "\n".join(found[0])
    for effect in (
        "--stash-implementation",
        f"Add {SECOND}",
        "unlink",
        "_append",
        "write_bytes",
    ):
        assert effect in shown


@pytest.mark.parametrize("part", range(6))
def test_run_ends_the_same_wherever_its_driver_dies(planned, tmp_path, part):
    driven, deaths = planned, Deaths(planned, tmp_path, part, 6)
    driven.answer_by_role(tmp_path)

    _die_everywhere(driven, deaths)

    assert len(deaths.seen) > 20
    # One commit for each, whatever was repeated.
    subjects = [line.partition(":")[2].strip() for line in driven.commits]
    assert subjects[:2] == [f"Add {slug}" for slug in reversed(SLUGS)]
    assert len(subjects) == 3 and driven.is_clean
    files = _contents(driven)
    for slug in SLUGS:
        assert files[f"{_module(slug)}.py"].endswith("return 2\n")
        assert _test(slug) in files and LOCK.format(slug) in files
        assert "status: completed" in files[PROMOTED.format(slug)]
        assert DRAFT.format(slug) not in files
        assert files[PROMOTED.format(slug)].count("outcome:") == 1
    assert len(_approved(driven)) == 1


@pytest.mark.parametrize("part", range(8))
def test_eventful_run_ends_the_same_wherever_its_driver_dies(planned, tmp_path, part):
    driven, deaths = planned, Deaths(planned, tmp_path, part, 8)
    driven.answer_by_role(tmp_path, eventful=True)

    _die_everywhere(driven, deaths)

    assert len(deaths.seen) > 20
    subjects = [line.partition(":")[2].strip() for line in driven.commits]
    assert subjects[:3] == [f"Add {SECOND}", f"Add {SECOND}", f"Add {FIRST}"]
    assert len(subjects) == 4 and driven.is_clean
    files = _contents(driven)
    assert files["add_limit.py"] == WIDER["add_limit.py"]
    assert files["show_limit.py"].endswith("return 1 + 1\n")
    assert files[_test(FIRST)] == STRICTER + "\n\n# named\n"
    assert "name: by" in files[PROMOTED.format(FIRST)]
    for slug in SLUGS:
        assert files[PROMOTED.format(slug)].count("status: completed") == 1
        assert DRAFT.format(slug) not in files
    assert len(_approved(driven)) == 2
    # Each revision of the lock is in the history once. A test author who is asked again
    # can finish both changes in one, and an interrupted record is made again.
    recorded = _revisions(driven)
    assert [form for form in recorded if form] in (["plain"], ["plain", "stash"])
    assert recorded[-1]


# --- What a dead driver can leave ----------------------------------------------


class DiesAt:
    """Ends the driver at one command, after ``effect`` did what is left of it."""

    def __init__(self, word, effect=None) -> None:
        self._word, self._effect = word, effect

    def install(self):
        from maid_runner.orchestration import run_session

        real = run_session.run_driver_command

        def dying(command, directory, *arguments):
            if self._word not in command:
                return real(command, directory, *arguments)
            if self._effect is None:
                real(command, directory, *arguments)
            else:
                self._effect(directory)
            os._exit(9)

        run_session.run_driver_command = dying


def _until(run, reached):
    """Let a driver work until a condition holds after a complete step."""
    from maid_runner.orchestration.run_control import continue_run

    def complete():
        # Whoever stops during a commit has it taken back, and the condition with it.
        return run.store.pending_intent(run.id) is None and bool(reached())

    position = continue_run(run.store, run.id, run.adapters, complete, start=True)
    assert position.state.value == "running" and reached()


def test_index_that_a_dead_driver_left_is_in_nobodys_way(tmp_path, monkeypatch, capsys):
    run = Driven(tmp_path, monkeypatch, capsys)
    (run.project / ".gitignore").write_text("__pycache__/\n")
    git(run.project, "commit", "-qam", "the index is not ignored")
    run.answers(learn={"write": {".maid/outcomes.json": "{}"}})
    run.planned()
    run.answer_by_role(tmp_path)

    assert run.driver(DiesAt("learn")) == 9
    assert ".maid/outcomes.json" in git(run.tree, "status", "--porcelain", "-uall")

    assert run.driver() == 0 and run.state == "ready", run.left
    assert ".maid/outcomes.json" not in git(run.tree, "ls-files")


def test_implementation_in_the_stash_stops_until_it_is_back(planned, tmp_path):
    planned.answer_by_role(tmp_path, eventful=True)
    assert planned.driver() == 0 and planned.state == "awaiting_approval"

    def put_aside(tree):
        """What maid plan revise has done when it dies with its driver."""
        words = ("-m", "maid plan revise add-limit", "--", "add_limit.py")
        git(tree, "stash", "push", "-q", "-u", *words)

    # The first revision has no code yet, and the second one puts it aside.
    assert planned.driver(DiesAt("--stash-implementation", put_aside)) == 9
    before = git(planned.tree, "stash", "list")

    assert planned.driver() == 0

    state, reason, detail, _ = planned.left
    assert (state, reason) == ("blocked", "recovery_ambiguous")
    assert "add_limit.py" in detail and "maid plan revise add-limit" in detail
    assert git(planned.tree, "stash", "list") == before != ""
    git(planned.tree, "stash", "pop", "-q")
    assert planned.driver() == 0 and planned.state == "ready", planned.left


def test_lock_file_of_git_is_named_and_can_be_removed(planned, tmp_path):
    planned.answer_by_role(tmp_path)
    _until(planned, lambda: planned.commits)
    place = git(planned.tree, "rev-parse", "--absolute-git-dir").strip()
    lock = Path(place) / "index.lock"
    lock.write_text("")

    assert planned.driver() == 0

    state, _, detail, offered = planned.left
    assert state == "blocked" and "index.lock" in detail
    assert any(line.startswith("maid run resume") for line in offered)
    lock.unlink()
    assert planned.driver() == 0 and planned.state == "ready", planned.left


def test_half_written_file_is_removed(planned, tmp_path):
    planned.answer_by_role(tmp_path)
    _until(planned, lambda: planned.commits)
    left = planned.tree / f"manifests/.{FIRST}.manifest.yaml.maid-tmp"
    left.write_text("half")

    assert planned.driver() == 0 and planned.state == "ready", planned.left

    assert not left.exists()


def test_only_files_that_the_driver_left_are_removed(tmp_path):
    from maid_runner.orchestration.workspace import RunWorkspace, remove_leftovers

    names = {".kept.maid-tmp", "own.maid-tmp", ".left.maid-tmp"}
    git(tmp_path, "init", "-q")
    (tmp_path / ".kept.maid-tmp").write_text("tracked")
    git(tmp_path, "add", "-A")
    who = ("-c", "user.name=x", "-c", "user.email=x@example.invalid")
    git(tmp_path, *who, "commit", "-q", "-m", "first")
    for name in names:
        (tmp_path / name).write_text("changed")

    remove_leftovers(RunWorkspace(tmp_path, "main", "0"))

    assert {i.name for i in tmp_path.glob("*maid-tmp")} == names - {".left.maid-tmp"}


def test_link_beside_a_file_is_not_followed(tmp_path):
    from maid_runner.orchestration.workspace import replace_file

    other, path = tmp_path / "other", tmp_path / "file"
    other.write_text("not mine")
    (tmp_path / ".file.maid-tmp").symlink_to(other)

    replace_file(path, b"new")

    assert (path.read_bytes(), other.read_text()) == (b"new", "not mine")


def test_file_is_replaced_as_a_whole_with_its_mode(tmp_path):
    from maid_runner.orchestration.workspace import (
        RunWorkspace,
        remove_leftovers,
        replace_file,
    )

    path = tmp_path / "script.sh"
    path.write_bytes(b"old")
    path.chmod(0o755)
    other = tmp_path / "link"
    os.link(path, other)

    replace_file(path, b"new")
    replace_file(tmp_path / "fresh.txt", b"first")

    assert (path.read_bytes(), other.read_bytes()) == (b"new", b"old")
    assert path.stat().st_mode & 0o777 == 0o755
    assert (tmp_path / "fresh.txt").read_bytes() == b"first"
    assert {item.name for item in tmp_path.iterdir()} == {
        "script.sh",
        "link",
        "fresh.txt",
    }
    git(tmp_path, "init", "-q")
    who = ("-c", "user.name=x", "-c", "user.email=x@example.invalid")
    git(tmp_path, *who, "commit", "-q", "--allow-empty", "-m", "first")
    (tmp_path / ".script.sh.maid-tmp").write_text("half")
    remove_leftovers(RunWorkspace(tmp_path, "main", "0"))
    assert not (tmp_path / ".script.sh.maid-tmp").exists() and path.exists()
