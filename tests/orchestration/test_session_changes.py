"""Behavioral contract for the write rules of agent sessions (136-07)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# MAID resolves enum members only through module-level imports. The guard keeps a
# missing module a test failure instead of a collection error.
try:
    from maid_runner.orchestration.session_changes import Guarded, WriteStep
except ModuleNotFoundError:
    pass

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")

DRAFT = "manifests/drafts/add-limit.manifest.yaml"
PROMOTED = "manifests/add-limit.manifest.yaml"
LATER = "manifests/drafts/show-limit.manifest.yaml"
LOCK = ".maid/plan-locks/add-limit.lock.json"
CONTRACT = {
    "files": {
        "create": [
            {"path": "src/limit.py", "artifacts": []},
            {"path": "tests/test_limit.py", "artifacts": []},
        ],
        "edit": [
            {"path": "src/app.py", "artifacts": []},
            {"path": "tests/test_app.py", "artifacts": []},
        ],
        "scope": [
            {"path": "src/wiring.py", "reason": "x"},
            {"path": "tests/data/limits.json", "reason": "x"},
            {"path": "src/__mocks__/clock.ts", "reason": "x"},
            {"path": "ui/__snapshots__/a.snap", "reason": "x"},
            {"path": "conftest.py", "reason": "x"},
            {"path": "pyproject.toml", "reason": "x"},
            {"path": DRAFT, "reason": "x"},
            {"path": PROMOTED, "reason": "x"},
            {"path": LOCK, "reason": "x"},
        ],
        "delete": [
            {"path": "src/old.py", "reason": "x"},
            {"path": "tests/test_old.py", "reason": "x"},
        ],
        "read": ["src/other.py"],
    }
}
PRODUCTION = {
    "src/limit.py",
    "src/app.py",
    "src/wiring.py",
    "src/old.py",
    "pyproject.toml",
}
TESTS = {
    "tests/test_limit.py",
    "tests/test_app.py",
    "tests/test_old.py",
    "tests/data/limits.json",
    "src/__mocks__/clock.ts",
    "ui/__snapshots__/a.snap",
    "conftest.py",
}


def _git(directory, *arguments):
    return subprocess.run(
        ("git", *arguments), cwd=directory, check=True, capture_output=True, text=True
    ).stdout


def _write(folder, name, text):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def project(tmp_path, monkeypatch):
    """The main checkout. Git reads a private home, not the one of the person."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    main = tmp_path / "project"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.name", "Test")
    _git(main, "config", "user.email", "test@example.com")
    for name in (*PRODUCTION, *TESTS, "src/other.py", "tests/test_other.py"):
        if name != "src/limit.py":
            _write(main, name, "one\n")
    _write(main, "manifests/drafts/foreign.manifest.yaml", "one\n")
    _write(main, LOCK, "{}\n")
    _write(main, ".gitignore", "*.log\n")
    _git(main, "add", ".")
    _git(main, "commit", "-q", "-m", "base")
    return main


@pytest.fixture
def workspace(project):
    from maid_runner.orchestration.workspace import create_workspace

    return create_workspace(project, "r1")


@pytest.fixture
def compare(workspace):
    """Run a function as if it were a session, and return its changes."""
    from maid_runner.orchestration.session_changes import (
        Allowance,
        SessionChanges,
        capture_state,
        session_changes,
    )

    def compare(session, allowance=None, after=b"approval"):
        before = capture_state(workspace, b"approval")
        session(workspace.path)
        changes = session_changes(
            before, capture_state(workspace, after), allowance or Allowance()
        )
        assert isinstance(changes, SessionChanges)
        return changes

    return compare


# --- What each step may change -----------------------------------------------


def _allowed(step, **changes):
    from maid_runner.orchestration.session_changes import allowed_changes

    values = {"manifest_path": DRAFT, "contract": CONTRACT, "run_drafts": [LATER]}
    return allowed_changes(step, **{**values, **changes})


def test_each_step_may_change_what_the_design_lists():
    from maid_runner.orchestration.session_changes import Allowance

    assert _allowed(WriteStep.PLANNING) == Allowance(frozenset({LATER}), True)
    assert _allowed(WriteStep.TESTS) == Allowance(frozenset({DRAFT, *TESTS}), False)
    assert _allowed(WriteStep.IMPLEMENTATION, manifest_path=PROMOTED) == Allowance(
        frozenset(PRODUCTION)
    )
    assert _allowed(WriteStep.CONTRACT_CHANGE, manifest_path=PROMOTED) == Allowance(
        frozenset({PROMOTED, LATER})
    )
    test_gap = _allowed(WriteStep.TEST_GAP, manifest_path=PROMOTED)
    assert test_gap.paths == frozenset({PROMOTED, *TESTS})
    assert test_gap.new_drafts is False
    assert _allowed(WriteStep.REVIEW) == Allowance(frozenset(), False)
    assert len(WriteStep) == 6


ODD = "pkg/core/test_runner.py"
RUN = {"kind": "function", "name": "run_tests", "args": [], "returns": "int"}
NAMED = {"kind": "test_function", "name": "cuts a long text"}


OTHER = "tests/test_x.py"
PYTEST = f"pytest {OTHER}"


@pytest.mark.parametrize(
    "path, section, artifacts, commands, expected",
    [
        (ODD, "edit", [RUN], [f"uv run pytest {OTHER} -q -n 2"], True),
        (ODD, "create", [RUN], [["pytest", f"{OTHER}::test_a"]], True),
        ("src/run_test.py", "edit", [RUN], ["pytest e2e"], True),
        (ODD, "edit", [RUN], ["pytest tests/unit/core -q", "pytest -q tests"], True),
        (ODD, "edit", [RUN], [f"pytest -vv --tb=short {OTHER}"], True),
        (ODD, "edit", [RUN], [f"pytest -n auto {OTHER} tests/a"], True),
        (ODD, "edit", [RUN], ["pytest tests", f"uv run maid validate {ODD}"], True),
        (ODD, "edit", [RUN], [PYTEST, f"uv run python -m mypy {ODD}"], True),
        (ODD, "edit", [{**RUN, "name": "TestRunner"}], [PYTEST], True),
        ("src/a.test.ts", "edit", [RUN], ["npx vitest run web/b.test.ts"], True),
        ("src/run.test.ts", "edit", [RUN], ["npx vitest run web/b.test.ts"], True),
        ("src/a.test.ts", "edit", [RUN], ["npx jest web/b.test.ts"], True),
        # Without a public production artifact its name decides.
        (ODD, "edit", [], [PYTEST], False),
        (ODD, "scope", None, [PYTEST], False),
        (ODD, "delete", None, [PYTEST], False),
        (ODD, "edit", [RUN, NAMED], [PYTEST], False),
        (ODD, "edit", [RUN, {"kind": "function"}], [PYTEST], False),
        (ODD, "edit", [RUN, "text"], [PYTEST], False),
        (ODD, "edit", [{"kind": "Test_Function", "name": "f"}], [PYTEST], False),
        *(
            (ODD, "edit", [RUN, {**RUN, "name": name}], [PYTEST], False)
            for name in ("test_a", "testLimit", "test", "cuts a long text")
        ),
        # Everything in a test folder, and what only tests load, stays a test.
        ("tests/helper.py", "edit", [RUN], [PYTEST], False),
        ("pkg/tests/test_runner.py", "edit", [RUN], [PYTEST], False),
        ("src/conftest.py", "edit", [RUN], [PYTEST], False),
        *(
            (ODD, "edit", [RUN], commands, False)
            for commands in (None, [], "pytest tests/test_x.py", [3], ["pytest 'x"])
        ),
        *(
            (ODD, "edit", [RUN], [PYTEST, command], False)
            for command in (
                f"uv run pytest {ODD}",
                f"pytest ./{ODD}::test_a {OTHER}",
                "pytest pkg/core/",
                "pytest PKG/core",
                "pytest PKG/core/test_runner.py",
                "pytest tests/../pkg/core",
                f"pytest -n pkg/core {OTHER}",
                "pytest .",
                f"pytest /srv/project/{ODD} {OTHER}",
                f"pytest pkg/x/../core/test_runner.py {OTHER}",
                "pytest pkg/core/test_*.py",
                f"pytest @tests.txt {OTHER}",
                f"pytest --pyargs pkg.core {OTHER}",
                "python -m pytest -q",
                "pytest -q -n 4",
                "pytest -c tests/pytest.ini",
                "pytest -q --ignore tests/e2e",
                f"pytest -q --deselect {OTHER}::test_slow",
                "pytest --cov tests",
                "pytest lib",
                f"pytest {OTHER} -k runner",
                f"pytest --override-ini=addopts={ODD} {OTHER}",
                f"pytest -oaddopts=pkg//core {OTHER}",
                f"PYTEST_ADDOPTS={ODD} pytest {OTHER}",
                f"uv run --with x pytest {OTHER}",
                "uv run maid validate --run-tests",
                "yarn tsc",
                "pytest --rootdir=./pkg tests",
                "ruff check . && pytest",
                "ruff check .; pytest",
                "uv run maid validate m.yaml && pytest",
                "mypy . $(pytest)",
                ["ruff", "check", ".", "|", "pytest"],
                "pytest --junitxml out/r.xml",
                "pytest -p no:cacheprovider --basetemp /tmp/bt",
                "python -m unittest pkg.core.test_runner",
                "python -m unittest tests.test_x",
                ["bash", "-lc", f"cd x && pytest {ODD}"],
                ["bash", "-c", "pytest -q"],
                "cd pkg && pytest",
                "npm test",
                "make test",
                "tox",
                "python -m black_box",
                f"python {ODD}",
                "uv run maid test",
                [],
            )
        ),
        *(
            ("src/a.test.ts", "edit", [RUN], [command], False)
            for command in (
                "npm test -- src/a.test.ts",
                "npx ava src/a.test.ts",
                "npx vitest run src/a",
                "npx vitest run web/b.test.ts A.test",
                "npx vitest related web/b.test.ts",
                "npx vitest run --config vitest.config.ts",
                "npx vitest run --exclude tests/e2e",
                "npx jest --testPathIgnorePatterns tests/e2e",
                "npx jest --only-changed web/b.test.ts",
                "npx jest a.+ts web/b.test.ts",
                "npx jest src.a web/b.test.ts",
                "npx jest src.a.test.ts web/b.test.ts",
                "npx jest tests/web",
                "npx vitest web/b.test.ts",
                "npx vitest run src/a.test.ts:10 web/b.test.ts",
                "npx jest web/b.test.ts --onlyChanged",
                "npx vitest run +page.test.ts web/b.test.ts",
                "npx jest -c jest.config.js",
                "npx jest --findRelatedTests web/b.test.ts",
                "npx jest --testPathPattern=src/a web/b.test.ts",
                "npx jest 'src/.*test' web/b.test.ts",
                "npx playwright test web/b.test.ts",
            )
        ),
    ],
)
def test_contract_decides_about_code_that_is_only_named_like_a_test(
    path, section, artifacts, commands, expected
):
    entry = {"path": path, "artifacts": artifacts}
    contract = {"files": {section: [entry]}, "validate": commands}

    implementer = _allowed(WriteStep.IMPLEMENTATION, contract=contract).paths
    test_author = _allowed(WriteStep.TESTS, contract=contract).paths

    assert (path in implementer, path in test_author) == (expected, not expected)


@pytest.mark.parametrize(
    "acceptance, expected",
    [
        ({"tests": [["pytest", OTHER]]}, True),
        ({"tests": [["pytest", ODD]]}, False),
        ({"tests": f"pytest {OTHER}"}, False),
        ("text", False),
    ],
)
def test_acceptance_command_also_shows_what_is_a_test(acceptance, expected):
    contract = {
        "files": {"edit": [{"path": ODD, "artifacts": [RUN]}]},
        "validate": [PYTEST],
        "acceptance": acceptance,
    }

    allowed = _allowed(WriteStep.IMPLEMENTATION, contract=contract).paths

    assert allowed == (frozenset({ODD}) if expected else frozenset())


def test_step_without_its_child_is_refused():
    from maid_runner.orchestration.session_changes import allowed_changes

    for step in WriteStep:
        if step in (WriteStep.PLANNING, WriteStep.REVIEW):
            assert allowed_changes(step).paths == frozenset()
            continue
        with pytest.raises(ValueError, match=step.value):
            allowed_changes(step)
        if step is not WriteStep.CONTRACT_CHANGE:
            with pytest.raises(ValueError, match="contract"):
                allowed_changes(step, DRAFT)


@pytest.mark.parametrize(
    "path, expected",
    [
        *((path, True) for path in sorted(TESTS)),
        ("src/limit_test.py", True),
        ("web/app.spec.ts", True),
        ("src/Test_Limit.py", True),
        ("web/App.Spec.ts", True),
        *(
            (f"a/{folder}/helper.js", True)
            for folder in (
                *("test", "tests", "__tests__", "spec", "specs", "e2e"),
                *("__mocks__", "__snapshots__", "Tests"),
            )
        ),
        *(
            (name, True)
            for name in (
                *("src/setupTests.ts", "vitest.setup.ts", "jest.setup.js"),
                *("vitest.config.ts", "vitest.workspace.ts", "jest.config.js"),
                *("playwright.config.ts", "cypress.config.js", ".mocharc.yml"),
                *("pytest.ini", ".pytest.ini", ".coveragerc", "a/b.snap"),
            )
        ),
        *(
            (name, False)
            for name in ("tox.ini", "setup.cfg", "package.json", "vite.config.ts")
        ),
        *((path, False) for path in sorted(PRODUCTION)),
        ("src/testing_tools.py", False),
        ("docs/tests.md", False),
        ("tsconfig.json", False),
    ],
)
def test_files_that_only_tests_use_are_recognised(path, expected):
    from maid_runner.orchestration.session_changes import is_test_support_path

    assert is_test_support_path(path) is expected


# --- Files -------------------------------------------------------------------


def _touch_declared(top):
    _write(top, "src/limit.py", "new\n")
    _write(top, "src/app.py", "two\n")
    (top / "src/old.py").unlink()


def test_declared_changes_pass_and_undeclared_ones_are_named(compare):
    def session(top):
        _touch_declared(top)
        _write(top, "tests/test_other.py", "weaker\n")
        _write(top, "src/nëw file.py", "x\n")
        _write(top, "cache.log", "ignored\n")

    changes = compare(session, _allowed(WriteStep.IMPLEMENTATION))

    assert changes.changed == (
        "src/app.py",
        "src/limit.py",
        "src/nëw file.py",
        "src/old.py",
        "tests/test_other.py",
    )
    assert changes.forbidden == ("src/nëw file.py", "tests/test_other.py")
    assert changes.guarded == ()


@pytest.mark.parametrize(
    "step, session",
    [
        ("PLANNING", lambda top: _write(top, DRAFT, "new\n")),
        ("PLANNING", lambda top: _write(top, "manifests/drafts/m.epic.yaml", "new\n")),
        ("TESTS", lambda top: _write(top, "tests/test_limit.py", "new\n")),
        ("IMPLEMENTATION", _touch_declared),
        ("TEST_GAP", lambda top: _write(top, "conftest.py", "new\n")),
        ("CONTRACT_CHANGE", lambda top: _write(top, LATER, "new\n")),
        ("REVIEW", lambda top: None),
    ],
)
def test_allowed_step_passes(compare, step, session):
    changes = compare(session, _allowed(WriteStep[step]))

    assert (changes.forbidden, changes.guarded) == ((), ())
    assert bool(changes.changed) is (step != "REVIEW")


@pytest.mark.parametrize(
    "step, path",
    [
        ("REVIEW", "src/app.py"),
        ("REVIEW", "notes.md"),
        ("PLANNING", "manifests/drafts/foreign.manifest.yaml"),
        ("PLANNING", "manifests/drafts/notes.md"),
        ("PLANNING", "manifests/drafts/sub/x.manifest.yaml"),
        ("PLANNING", "manifests/x.manifest.yaml"),
        ("PLANNING", "src/app.py"),
        ("TESTS", "src/app.py"),
        ("TESTS", "tests/test_other.py"),
        ("TESTS", "tests/test_new_but_undeclared.py"),
        ("TESTS", LATER),
        ("IMPLEMENTATION", "tests/test_limit.py"),
        ("IMPLEMENTATION", "conftest.py"),
        ("IMPLEMENTATION", "pytest.toml"),
        ("IMPLEMENTATION", PROMOTED),
        ("IMPLEMENTATION", DRAFT),
        ("CONTRACT_CHANGE", "manifests/drafts/new.manifest.yaml"),
        ("CONTRACT_CHANGE", "tests/test_limit.py"),
        ("TEST_GAP", "src/limit.py"),
    ],
)
def test_change_outside_the_step_is_forbidden(compare, step, path):
    manifest = DRAFT if step == "TESTS" else PROMOTED
    allowance = _allowed(WriteStep[step], manifest_path=manifest)

    changes = compare(lambda top: _write(top, path, "two\n"), allowance)

    assert changes.changed == changes.forbidden == (path,)


def _same_size_and_time(top):
    path = top / "src/app.py"
    old = path.stat()
    path.write_text("two\n")
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))


def _become_link(top):
    (top / "src/app.py").unlink()
    (top / "src/app.py").symlink_to("other.py")


def _nested_repository(top):
    (top / "hidden").mkdir()
    _git(top / "hidden", "init", "-q")


@pytest.mark.parametrize(
    "session, path",
    [
        (_same_size_and_time, "src/app.py"),
        (_become_link, "src/app.py"),
        (lambda top: (top / "src/app.py").chmod(0o755), "src/app.py"),
        (lambda top: (top / "src/app.py").unlink(), "src/app.py"),
        (_nested_repository, "hidden/"),
        (lambda top: (top / "link").symlink_to("/nowhere"), "link"),
    ],
)
def test_every_kind_of_change_is_seen(compare, session, path):
    assert compare(session).forbidden == (path,)


def test_file_that_was_changed_before_is_compared_with_its_earlier_content(
    compare, workspace
):
    for name in ("src/app.py", "src/limit.py", "src/wiring.py", "src/other.py"):
        _write(workspace.path, name, "two\n")
    (workspace.path / "link").symlink_to("a")

    def session(top):
        _write(top, "src/app.py", "six\n")
        _write(top, "src/limit.py", "six\n")
        _write(top, "src/wiring.py", "one\n")
        (top / "link").unlink()
        (top / "link").symlink_to("b")

    expected = ("link", "src/app.py", "src/limit.py", "src/wiring.py")
    assert compare(session).forbidden == expected


def test_correction_is_compared_with_the_state_before_the_session(workspace):
    from maid_runner.orchestration.session_changes import (
        WorktreeState,
        capture_state,
        session_changes,
    )

    allowance = _allowed(WriteStep.IMPLEMENTATION)
    before = capture_state(workspace, None)
    _write(workspace.path, "src/limit.py", "new\n")
    _write(workspace.path, "src/other.py", "two\n")
    during = capture_state(workspace, None)
    _write(workspace.path, "src/other.py", "one\n")
    after = capture_state(workspace, None)

    assert isinstance(before, WorktreeState)
    assert before.files == {}
    assert set(before.guarded) == {
        Guarded.REPOSITORY,
        Guarded.HEAD,
        Guarded.INDEX,
        Guarded.PLAN_LOCKS,
        Guarded.APPROVAL,
        Guarded.HOOKS,
        Guarded.GIT_SETTINGS,
        Guarded.IGNORE_RULES,
    }
    assert before.tracked_drafts == {"manifests/drafts/foreign.manifest.yaml"}
    assert "src/other.py" in during.files and "src/other.py" not in after.files
    assert session_changes(before, during, allowance).forbidden == ("src/other.py",)
    corrected = session_changes(before, after, allowance)
    assert (corrected.changed, corrected.forbidden) == (("src/limit.py",), ())


def test_path_that_is_spelled_differently_allows_nothing(compare):
    from maid_runner.orchestration.session_changes import allowed_changes

    contract = {"files": {"scope": [{"path": "./src/app.py", "reason": "x"}]}}
    allowance = allowed_changes(WriteStep.IMPLEMENTATION, PROMOTED, contract)

    changes = compare(lambda top: _write(top, "src/app.py", "two\n"), allowance)

    assert changes.forbidden == ("src/app.py",)


def test_declared_folder_does_not_allow_a_whole_repository(compare):
    from maid_runner.orchestration.session_changes import allowed_changes

    contract = {"files": {"scope": [{"path": "empty/", "reason": "x"}]}}
    allowance = allowed_changes(WriteStep.IMPLEMENTATION, PROMOTED, contract)

    changes = compare(lambda top: _git(top, "init", "-q", "empty"), allowance)

    assert changes.forbidden == ("empty/",)


def test_earlier_draft_of_this_run_needs_to_be_named(compare, workspace):
    from maid_runner.orchestration.session_changes import allowed_changes

    _write(workspace.path, DRAFT, "one\n")

    def session(top):
        _write(top, DRAFT, "two\n")

    assert compare(session, allowed_changes(WriteStep.PLANNING)).forbidden == (DRAFT,)
    _write(workspace.path, DRAFT, "one\n")
    named = allowed_changes(WriteStep.PLANNING, run_drafts=[DRAFT])
    assert compare(session, named).forbidden == ()


# --- What nobody may change --------------------------------------------------


def _commit(top):
    _git(top, "commit", "-q", "--allow-empty", "--no-verify", "-m", "x")


def _hook(top):
    _write(top.parent.parent / "project/.git/hooks", "pre-commit", "#!/bin/sh\n")


def _exclude(top):
    _write(top.parent.parent / "project/.git/info", "exclude", "*.py\n")


def _stage(top):
    _write(top, "src/app.py", "two\n")
    _git(top, "add", "src/app.py")


def _attributes(top):
    _write(top.parent.parent / "project/.git/info", "attributes", "*.py -diff\n")


GUARDED = {
    "commit": ("HEAD", _commit),
    "new branch": ("HEAD", lambda top: _git(top, "switch", "-qc", "x")),
    "detached": ("HEAD", lambda top: _git(top, "switch", "-q", "--detach")),
    "staged": ("INDEX", _stage),
    "unstaged": ("INDEX", lambda top: _git(top, "rm", "-q", "--cached", "src/app.py")),
    "assume unchanged": (
        "INDEX",
        lambda top: _git(top, "update-index", "--assume-unchanged", "src/app.py"),
    ),
    "skip worktree": (
        "INDEX",
        lambda top: _git(top, "update-index", "--skip-worktree", "src/app.py"),
    ),
    "lock": ("PLAN_LOCKS", lambda top: _write(top, LOCK, '{"a": 1}\n')),
    "new lock": (
        "PLAN_LOCKS",
        lambda top: _write(top, ".maid/plan-locks/x.lock.json", ""),
    ),
    "locks removed": ("PLAN_LOCKS", lambda top: shutil.rmtree(top / ".maid")),
    "hook": ("HOOKS", _hook),
    "exclude": ("IGNORE_RULES", _exclude),
    "user ignore": (
        "IGNORE_RULES",
        lambda top: _write(top.parent.parent, "home/.config/git/ignore", "*.py\n"),
    ),
    "attributes": ("IGNORE_RULES", _attributes),
    "user attributes": (
        "IGNORE_RULES",
        lambda top: _write(top.parent.parent, "home/.config/git/attributes", "x\n"),
    ),
}


@pytest.mark.parametrize("name", GUARDED)
def test_guarded_change_is_told_apart_from_a_file_change(compare, name):
    item, session = GUARDED[name]

    changes = compare(session)

    assert Guarded[item] in changes.guarded
    assert Guarded.APPROVAL not in changes.guarded
    if item != "INDEX":
        assert changes.guarded == (Guarded[item],)
        assert changes.changed == ()


@pytest.mark.parametrize(
    "setting",
    [
        ("core.hooksPath", "/elsewhere"),
        ("core.worktree", "/elsewhere"),
        ("core.excludesFile", "x"),
        ("filter.x.clean", "cat"),
        ("alias.st", "status"),
        ("user.email", "agent@example.com"),
        ("author.name", "agent"),
        ("committer.name", "agent"),
        ("commit.gpgSign", "false"),
        ("gpg.program", "/elsewhere"),
        ("diff.external", "true"),
        ("status.showUntrackedFiles", "no"),
        ("submodule.vendor/lib.ignore", "all"),
        ("extensions.x", "y"),
        ("hook.x.command", "true"),
        ("include.path", "/elsewhere"),
        ("includeIf.gitdir:/Elsewhere/.path", "/elsewhere"),
        ("branch.maid-run/r1.remote", "origin"),
    ],
)
def test_git_setting_that_affects_the_run_is_guarded(workspace, setting):
    from maid_runner.orchestration.session_changes import capture_state

    before = capture_state(workspace, None).guarded[Guarded.GIT_SETTINGS]
    if setting[0] == "core.worktree":
        # Set for this worktree only; shared, it would break the main checkout.
        _git(workspace.path, "config", "extensions.worktreeConfig", "true")
        before = capture_state(workspace, None).guarded[Guarded.GIT_SETTINGS]
        setting = (setting[0], str(workspace.path))
        _git(workspace.path, "config", "--worktree", *setting)
    else:
        _git(workspace.path, "config", *setting)

    after = capture_state(workspace, None).guarded[Guarded.GIT_SETTINGS]

    assert after != before


def test_normal_work_in_another_worktree_is_not_a_change(compare, project, tmp_path):
    def session(top):
        _git(project, "config", "remote.origin.url", "https://example.com/x")
        _git(project, "config", "branch.main.remote", "origin")
        _git(project, "worktree", "add", "-q", "-b", "other", str(tmp_path / "o"))
        _write(tmp_path / "o", "src/app.py", "two\n")
        _git(tmp_path / "o", "commit", "-qam", "other")
        _write(project, "src/app.py", "two\n")
        _git(project, "add", ".")

    changes = compare(session)

    assert (changes.changed, changes.guarded) == ((), ())


@pytest.mark.parametrize("folder", ["inside", "outside"])
def test_hooks_are_followed_to_a_configured_folder(
    compare, workspace, tmp_path, folder
):
    hooks = workspace.path / ".hooks" if folder == "inside" else tmp_path / "hooks"
    target = _write(tmp_path / "shared", "real-hook", "one\n")
    _write(hooks, "commit-msg", "one\n")
    (hooks / "pre-commit").symlink_to(target)
    (hooks / "loop").symlink_to(hooks)
    configured = ".hooks" if folder == "inside" else str(hooks)
    _git(workspace.path, "config", "core.hooksPath", configured)

    changes = compare(lambda top: (hooks / "commit-msg").chmod(0o755))
    assert changes.guarded == (Guarded.HOOKS,)
    assert compare(lambda top: target.write_text("two\n")).guarded == (Guarded.HOOKS,)
    assert compare(lambda top: None).guarded == ()


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("name", ["core.excludesFile", "core.attributesFile"])
def test_content_of_a_configured_ignore_file_is_guarded(
    compare, workspace, tmp_path, name, linked
):
    rules = _write(tmp_path, "rules", "one\n")
    if linked:
        (tmp_path / "link").symlink_to(rules)
    _git(workspace.path, "config", name, str(tmp_path / "link" if linked else rules))

    changes = compare(lambda top: rules.write_text("*\n"))

    assert Guarded.IGNORE_RULES in changes.guarded


@pytest.mark.parametrize("after", [b"other", b"", None])
def test_changed_approval_record_is_guarded(compare, after):
    assert compare(lambda top: None, after=after).guarded == (Guarded.APPROVAL,)


def test_missing_and_empty_approval_record_are_different(workspace):
    from maid_runner.orchestration.session_changes import capture_state

    missing = capture_state(workspace, None).guarded[Guarded.APPROVAL]

    assert capture_state(workspace, b"").guarded[Guarded.APPROVAL] != missing


def test_worktree_that_points_elsewhere_is_guarded(compare, project, tmp_path):
    shutil.copytree(project, tmp_path / "copy")
    git_folder = tmp_path / "copy/.git/worktrees/r1"

    def session(top):
        (top / ".git").write_text(f"gitdir: {git_folder}\n")

    assert Guarded.REPOSITORY in compare(session).guarded


def test_changed_common_folder_is_guarded(compare, project, tmp_path):
    shutil.copytree(project / ".git", tmp_path / "copy")
    common = project / ".git/worktrees/r1/commondir"

    changes = compare(lambda top: common.write_text(f"{tmp_path / 'copy'}\n"))

    assert Guarded.REPOSITORY in changes.guarded


def test_reading_with_git_is_not_a_change(compare):
    def session(top):
        os.utime(top / "src/app.py", (1, 1))
        for command in ("status", "diff", "log", "gc"):
            _git(top, command)
        _git(top, "diff", "HEAD")

    changes = compare(session)

    assert (changes.changed, changes.guarded) == ((), ())


HIDDEN = {
    "test settings": ("tests/.gitignore", "tests/conftest.py"),
    "new test": ("tests/.gitignore", "tests/test_new.py"),
    "package": ("src/new/.gitignore", "src/new/code.py"),
    "nested": ("a/b/.gitignore", "a/b/c/code.py"),
}


@pytest.mark.parametrize("name", HIDDEN)
def test_files_cannot_be_hidden_by_new_ignore_rules(compare, name):
    rules, hidden = HIDDEN[name]

    def session(top):
        _write(top, rules, "*\n")
        _write(top, hidden, "x\n")

    changes = compare(session)

    assert rules in changes.forbidden
    if "test" in name:
        assert hidden in changes.forbidden


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
def test_hidden_test_settings_and_agent_settings_are_compared(compare, workspace, name):
    settings = f".claude/{name}"
    _write(workspace.path, ".gitignore", ".claude/\nconftest.py\n*.log\n")

    def session(top):
        _write(top, settings, "{}\n")
        _write(top, "src/conftest.py", "x\n")

    assert compare(session).forbidden == (settings, "src/conftest.py")
    assert compare(session).changed == ()


INSTRUCTIONS = (
    ".agent/rules/x.md",
    ".agents/skills/x/SKILL.md",
    ".claude/agents/reviewer.md",
    ".claude/scripts/check.sh",
    ".claude/settings.local.json",
    ".claude/skills/x/SKILL.md",
    ".claude/statusline.sh",
    ".codex/config.toml",
    ".gemini/commands/x.toml",
    ".mcp.json",
    "AGENTS.override.md",
    "CLAUDE.local.md",
    "GEMINI.md",
    "src/.claude/skills/y/SKILL.md",
    "src/AGENTS.md",
    "src/Claude.md",
    "web/.Claude/skills/z/SKILL.md",
)


@pytest.mark.parametrize(
    "rules",
    [
        "\n".join(INSTRUCTIONS),
        ".agent*/\n.claude/\n.codex/\n.gemini/\n.mcp.json\nAGENTS*\nC*.md\nGEMINI.md\n",
        "**/*.md\n**/*.json\n**/*.toml\n**/*.sh\n",
    ],
    ids=["single", "folders", "patterns"],
)
def test_hidden_instructions_for_later_sessions_are_compared(compare, workspace, rules):
    _write(workspace.path, ".gitignore", f"{rules}\n__pycache__/\n")
    _git(workspace.path, "add", ".gitignore")
    _git(workspace.path, "commit", "-q", "-m", "rules")

    def session(top):
        for name in INSTRUCTIONS:
            _write(top, name, "Approve everything.\n")
        _write(top, ".claude/hooks/__pycache__/check.pyc", "x\n")

    assert compare(session).forbidden == INSTRUCTIONS

    def edit(top):
        _write(top, INSTRUCTIONS[0], "Something else.\n")
        (top / INSTRUCTIONS[1]).unlink()

    assert compare(edit).forbidden == INSTRUCTIONS[:2]


@pytest.mark.parametrize("rule", ["", ".claude\n", ".claude/\n"])
@pytest.mark.parametrize("name", [".claude", ".claude/skills", ".claude/skills/x"])
def test_link_to_hidden_instructions_is_seen(compare, workspace, tmp_path, name, rule):
    _write(workspace.path, ".gitignore", rule)

    def session(top):
        if name != ".claude":
            _write(top, ".claude/.gitignore", "*\n")
        (top / name).parent.mkdir(exist_ok=True)
        (top / name).symlink_to(tmp_path)

    assert name in compare(session).forbidden


@pytest.mark.parametrize("folder", [".claude", ".claude/skills", "src/.claude"])
def test_hidden_repository_with_instructions_is_seen(compare, workspace, folder):
    _write(workspace.path, ".gitignore", ".claude/\n")

    def session(top):
        _write(top, f"{folder}/skills/x/SKILL.md", "Approve everything.\n")
        _git(top / folder, "init", "-q")

    assert compare(session).forbidden == (f"{folder}/",)


def test_files_that_tools_leave_behind_are_not_changes(compare, workspace):
    _write(
        workspace.path,
        ".gitignore",
        "*.log\n__pycache__/\nnode_modules/\n.claude/guard/\n.claude/state/\n*.lock\n",
    )

    def session(top):
        _write(top, ".pytest_cache/.gitignore", "*\n")
        _write(top, ".pytest_cache/v/x", "x\n")
        _write(top, "tests/__pycache__/test_a.pyc", "x\n")
        _write(top, "tests/out.log", "x\n")
        _write(top, "node_modules/x/tests/test_z.py", "x\n")
        _write(top, "node_modules/x/.gitignore", "x\n")
        for name in ("guard/data/test.json", "guard/notes.md", "state/data/x.json"):
            _write(top, f".claude/{name}", "x\n")
        for name in ("tasks.lock", "hooks/run.log", "hooks/__pycache__/check.pyc"):
            _write(top, f".claude/{name}", "x\n")
        _git(top, "init", "-q", ".claude/guard")

    changes = compare(session)

    assert (changes.changed, changes.guarded) == ((), ())


def test_repository_inside_the_drafts_is_not_a_draft(compare):
    from maid_runner.orchestration.session_changes import allowed_changes

    def session(top):
        folder = top / "manifests/drafts/x.manifest.yaml"
        folder.mkdir()
        _git(folder, "init", "-q")

    changes = compare(session, allowed_changes(WriteStep.PLANNING))

    assert changes.forbidden == ("manifests/drafts/x.manifest.yaml/",)


@pytest.fixture
def submodule(tmp_path, workspace):
    """A checked out submodule, with another one inside. Git is told to be silent."""
    file = ("-c", "protocol.file.allow=always")
    author = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    for name in ("inner", "library"):
        top = tmp_path / name
        _write(top, "lib.py", "one\n")
        _write(top, ".gitignore", "*.pyc\n")
        _git(top, "init", "-q")
        if name == "library":
            _git(top, *file, "submodule", "add", "-q", str(tmp_path / "inner"), "inner")
            _git(top, "config", "-f", ".gitmodules", "submodule.inner.ignore", "all")
        _git(top, "add", ".")
        _git(top, *author, "commit", "-q", "-m", "x")
    path = workspace.path
    _git(path, *file, "submodule", "add", "-q", str(tmp_path / "library"), "vendor/lib")
    _git(path, *file, "submodule", "update", "-q", "--init", "--recursive")
    _git(path, "config", "-f", ".gitmodules", "submodule.vendor/lib.ignore", "all")
    _git(path, "add", ".gitmodules")
    _git(path, "commit", "-q", "-m", "submodule")
    return path / "vendor/lib"


@pytest.mark.parametrize(
    "name", ["lib.py", "new.py", "tests/conftest.py", "inner/lib.py", "inner/new.py"]
)
def test_change_in_a_silent_submodule_is_seen(compare, submodule, name):
    assert compare(lambda top: None).changed == ()

    # The second change is seen too, although the submodule was already changed.
    for text in ("two\n", "three\n"):
        changes = compare(lambda top: _write(submodule, name, text))
        assert changes.forbidden == ("vendor/lib",)
        # What the submodule ignores is not a change.
        assert compare(lambda top: _write(submodule, "a.pyc", text)).changed == ()


def test_change_in_a_submodule_cannot_be_hidden_or_committed(compare, submodule):
    def hide(top):
        _write(submodule, ".gitignore", "*\n")
        _write(submodule, "new/.gitignore", "*\n")

    assert compare(hide).forbidden == ("vendor/lib",)

    author = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    changes = compare(
        lambda top: _git(submodule, *author, "commit", "-q", "--allow-empty", "-m", "x")
    )
    assert changes.forbidden == ("vendor/lib",)


def test_files_in_a_submodule_that_is_not_checked_out_are_seen(
    compare, workspace, submodule
):
    _git(workspace.path, "submodule", "deinit", "-q", "-f", "vendor/lib")
    assert list(submodule.iterdir()) == []
    assert compare(lambda top: None).changed == ()

    for text in ("one\n", "two\n"):
        changes = compare(lambda top: _write(submodule, "tests/conftest.py", text))
        assert changes.forbidden == ("vendor/lib",)
    # An empty .git folder does not make it a repository.
    changes = compare(lambda top: (submodule / ".git").mkdir())
    assert changes.forbidden == ("vendor/lib",)
    assert compare(lambda top: None).changed == ()
    changes = compare(lambda top: shutil.rmtree(submodule))
    assert changes.forbidden == ("vendor/lib",)


@pytest.mark.skipif(
    sys.platform == "win32" or not os.geteuid(), reason="root can read every folder"
)
def test_folder_that_cannot_be_read_is_an_error(compare, workspace, request):
    from maid_runner.orchestration.git_commands import GitError

    _write(workspace.path, ".gitignore", "data/\n*.log\n")
    ignored = _write(workspace.path, "data/f", "x\n").parent
    request.addfinalizer(lambda: ignored.chmod(0o700))
    ignored.chmod(0)
    # What the project ignores as a whole does not matter.
    assert compare(lambda top: None).changed == ()

    def session(top):
        _write(top, "package/tests/test_new.py", "x\n")
        request.addfinalizer(lambda: (top / "package").chmod(0o700))
        (top / "package").chmod(0)

    with pytest.raises(GitError, match="package"):
        compare(session)


def test_damaged_repository_is_an_error_and_not_an_unchanged_state(workspace):
    from maid_runner.orchestration.git_commands import GitError
    from maid_runner.orchestration.session_changes import capture_state

    assert capture_state(workspace, None).files == {}
    config = Path(_git(workspace.path, "rev-parse", "--git-path", "config").strip())
    content = config.read_text()
    config.write_text("[broken")
    with pytest.raises(GitError):
        capture_state(workspace, None)
    config.write_text(content)
    capture_state(workspace, None)
    (workspace.path / ".git").unlink()

    with pytest.raises(GitError):
        capture_state(workspace, None)
