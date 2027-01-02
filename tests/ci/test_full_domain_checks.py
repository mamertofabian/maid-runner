"""The slowest full-size checks run in one CI job of their own, never nowhere."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[2]
LISTED = "tests/support/full_domain_tests.txt"
LOCAL = "tests/support/local_only_tests.txt"
SWITCH = "MAID_FULL_DOMAIN_CHECKS"
COMMAND = f"uv run python -m pytest -v --durations=0 @{LISTED}"
REPOSITORY = "github.repository == 'mamertofabian/maid-runner'"


def _workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def _job(workflow, name):
    return _workflow(workflow)["jobs"][name]


def _run_listed_step():
    job = _job("maid-test.yml", "full-domain-checks")
    [step] = [step for step in job["steps"] if LISTED in step.get("run", "")]
    return step


def _pytest(root, *args, **settings):
    environment = {
        name: value
        for name, value in os.environ.items()
        if name != SWITCH and not name.startswith("PYTEST_")
    }
    environment.update(UV_NO_SYNC="1", PYTHONDONTWRITEBYTECODE="1", **settings)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _sample(root, listed, local=()):
    (root / "tests/support").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    shutil.copy(ROOT / "tests/conftest.py", root / "tests/conftest.py")
    for path, lines in ((LISTED, listed), (LOCAL, local)):
        (root / path).write_text("".join(f"{line}\n" for line in lines))
    (root / "tests/test_sample.py").write_text(
        "import pytest\n\n"
        "def test_full():\n    pass\n\n"
        "def test_full_neighbour():\n    pass\n\n"
        "@pytest.mark.parametrize('n', [1, 2])\ndef test_each(n):\n    pass\n"
    )


def _outcomes(result):
    return dict(
        re.findall(r"^\S+::(\S+) (PASSED|SKIPPED|FAILED|ERROR)", result.stdout, re.M)
    )


def test_listed_checks_are_skipped_only_where_another_job_runs_them(tmp_path):
    _sample(
        tmp_path, ["tests/test_sample.py::test_full", "tests/test_sample.py::test_each"]
    )

    for setting in ({}, {SWITCH: ""}, {SWITCH: "other"}):
        result = _pytest(tmp_path, "-v", "tests", **setting)
        assert result.returncode == 0, result.stdout + result.stderr
        assert set(_outcomes(result).values()) == {"PASSED"}
        assert len(_outcomes(result)) == 4

    result = _pytest(tmp_path, "-v", "-rs", "tests", **{SWITCH: "separate"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _outcomes(result) == {
        "test_full": "SKIPPED",
        "test_full_neighbour": "PASSED",
        "test_each[1]": "SKIPPED",
        "test_each[2]": "SKIPPED",
    }
    assert "separate CI job" in result.stdout


def test_checks_that_no_hosted_job_runs_say_so(tmp_path):
    _sample(
        tmp_path,
        ["tests/test_sample.py::test_full"],
        ["tests/test_sample.py::test_each"],
    )

    result = _pytest(tmp_path, "-v", "tests")
    assert set(_outcomes(result).values()) == {"PASSED"}
    assert len(_outcomes(result)) == 4

    result = _pytest(tmp_path, "-v", "-rs", "tests", **{SWITCH: "separate"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _outcomes(result) == {
        "test_full": "SKIPPED",
        "test_full_neighbour": "PASSED",
        "test_each[1]": "SKIPPED",
        "test_each[2]": "SKIPPED",
    }
    # Nobody may read the skip as a check that another job has done.
    reasons = {
        re.search(r"SKIPPED \[(\d)\]", line)[1]: line
        for line in result.stdout.splitlines()
        if line.startswith("SKIPPED")
    }
    assert "separate CI job" in reasons["1"]
    assert "separate CI job" not in reasons["2"] and "only locally" in reasons["2"]


def test_the_hook_marks_exactly_the_listed_checks(monkeypatch):
    from tests.conftest import pytest_collection_modifyitems

    class Item:
        def __init__(self, nodeid):
            self.nodeid = nodeid
            self.marks = []

        def add_marker(self, mark):
            self.marks.append(mark.name)

    listed = (ROOT / LISTED).read_text().splitlines()
    listed += (ROOT / LOCAL).read_text().splitlines()
    names = [*listed, listed[0] + "[case]", listed[0] + "_more", "tests/other.py::t"]
    for setting, count in (("separate", len(listed) + 1), ("", 0)):
        monkeypatch.setenv(SWITCH, setting)
        items = [Item(name) for name in names]
        pytest_collection_modifyitems(items)
        assert [item.marks for item in items] == [["skip"]] * count + [[]] * (
            len(names) - count
        )


def test_missing_list_hides_nothing(tmp_path):
    # Other tests copy the shared setup into projects of their own.
    full, each = "test_full", "test_each"
    for missing, skipped in (
        ({LISTED}, {"test_each[1]", "test_each[2]"}),
        ({LOCAL}, {"test_full"}),
        ({LISTED, LOCAL}, set()),
    ):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        _sample(root, *([f"tests/test_sample.py::{name}"] for name in (full, each)))
        for path in missing:
            (root / path).unlink()

        result = _pytest(root, "-v", "tests", **{SWITCH: "separate"})

        assert result.returncode == 0, result.stdout + result.stderr
        outcomes = _outcomes(result)
        assert len(outcomes) == 4
        assert {k for k, v in outcomes.items() if v != "PASSED"} == skipped


def test_every_listed_check_exists_once():
    listed = (ROOT / LISTED).read_text().splitlines()
    # A longer list hides more from Python 3.10 and 3.11, a shorter one brings
    # back the timeouts. Change the number together with the list.
    assert len(listed) == 25 and listed == sorted(set(listed))
    # The maintainer decided on this one. Its 16 fields need more than the 30
    # second limit on some hosted processors.
    assert (ROOT / LOCAL).read_text().splitlines() == [
        "tests/core/test_execute_typescript_transitions.py"
        "::test_maximum_product_uses_bounded_ordered_batches"
    ]
    # The resource monitor misses short-lived workers beside parallel tests.
    budgets = "tests/performance/test_typescript_verification_budgets.py"
    names = re.findall(r"^def (test_\w+)\(", (ROOT / budgets).read_text(), re.M)
    assert {f"{budgets}::{name}" for name in names} <= set(listed)

    listed += (ROOT / LOCAL).read_text().splitlines()
    result = _pytest(ROOT, "-q", "--collect-only", f"@{LISTED}", f"@{LOCAL}")

    assert result.returncode == 0, result.stdout + result.stderr
    collected = {
        line.split("[", 1)[0] for line in result.stdout.splitlines() if "::" in line
    }
    # Equal numbers also show that no check is in both lists.
    assert collected == set(listed) and len(collected) == len(listed)


def test_the_separate_job_fails_when_a_check_fails_or_does_not_run(tmp_path):
    script = _run_listed_step()["run"]
    uv = tmp_path / "bin/uv"
    uv.parent.mkdir()
    passed = "tests/a.py::test_a PASSED [ 50%]"
    for second, code, accepted in (
        ("tests/a.py::test_b PASSED [100%]", 0, True),
        ("tests/a.py::test_b SKIPPED (needs Node) [100%]", 0, False),
        ("tests/a.py::test_b XFAIL [100%]", 0, False),
        ("tests/a.py::test_b FAILED [100%]", 1, False),
        ("ERROR: not found: tests/a.py::test_b", 4, False),
    ):
        uv.write_text(f"#!/bin/sh\nprintf '%s\\n' '{passed}' '{second}'\nexit {code}\n")
        uv.chmod(0o755)
        result = subprocess.run(
            # GitHub starts a step without a named shell like this.
            ["bash", "-e", "-c", script],
            cwd=tmp_path,
            env={
                "PATH": f"{uv.parent}:{os.environ['PATH']}",
                "RUNNER_TEMP": str(tmp_path),
            },
            capture_output=True,
            text=True,
        )
        assert (result.returncode == 0) is accepted, (second, result.stdout)
        assert passed in result.stdout and second in result.stdout


def test_one_required_job_runs_the_checks_that_the_other_jobs_skip():
    job = _job("maid-test.yml", "full-domain-checks")

    assert job["if"] == REPOSITORY
    assert job["runs-on"] == "ubuntu-latest"
    assert "continue-on-error" not in job and SWITCH not in str(job)
    assert SWITCH not in str(_workflow("maid-test.yml").get("env"))
    assert job["env"] == {"UV_LINK_MODE": "copy", "UV_PYTHON": "3.12"}
    [python] = [s for s in job["steps"] if "setup-python" in s.get("uses", "")]
    assert python["with"]["python-version"] == "3.12"
    # The runner's own Node 24 needs far more processor time for each case.
    [node] = [s for s in job["steps"] if "setup-node" in s.get("uses", "")]
    assert node["with"] == {"node-version": "26"}
    assert set(node) == {"name", "uses", "with"}
    step = _run_listed_step()
    # One at a time: two of these checks need more than four cores together.
    assert step["run"].count("pytest") == 1 and COMMAND in step["run"]
    assert "if" not in step and "continue-on-error" not in step
    runs = [step.get("run", "") for step in job["steps"]]
    assert job["steps"].index(node) < runs.index("npm ci") < runs.index(step["run"])

    # The caller is already part of the CI gate and of the release gate.
    caller = _job("publish.yml", "maid-tests")
    assert caller["uses"] == "./.github/workflows/maid-test.yml"
    assert "maid-tests" in _job("publish.yml", "ci")["needs"]

    # Forks and callers in other repositories have no such job and skip nothing.
    for workflow, name in (
        ("publish.yml", "test"),
        ("maid-test.yml", "maid-test"),
        ("maid-validation.yml", "maid-validation"),
    ):
        assert _job(workflow, name)["env"][SWITCH] == (
            "${{ " + REPOSITORY + " && 'separate' || '' }}"
        )
    guide = (ROOT / "docs/github-actions.md").read_text()
    assert LISTED in guide and LOCAL in guide and SWITCH in guide


def test_isolated_imports_are_ready_before_parallel_checks(tmp_path):
    import venv

    # Reproduce the isolated wheel process without touching the shared environment.
    commands = set()
    for workflow, job, gate in (
        ("publish.yml", "test", "Run MAID validation"),
        ("maid-test.yml", "maid-test", "Run MAID test contract"),
        ("maid-validation.yml", "maid-validation", "Run MAID validation gate"),
    ):
        steps = _job(workflow, job)["steps"]
        names = [step.get("name") for step in steps]
        index = names.index("Prepare isolated wheel imports")
        assert names.index("Install dependencies") < index < names.index(gate)
        step = steps[index]
        assert step.get("if") == REPOSITORY
        assert "continue-on-error" not in step
        commands.add(step["run"])

    for index, command in enumerate(sorted(commands)):
        root = tmp_path / str(index)
        env = root / ".venv"
        venv.EnvBuilder().create(env)
        python = env / "bin/python"
        site = next(env.glob("lib/python*/site-packages"))
        # A cold environment with just the two imports made by the wheel CLI.
        for name in ("yaml", "jsonschema"):
            (site / f"{name}.py").write_text("VALUE = 1\n")
        settings = dict(
            os.environ, VIRTUAL_ENV=str(env), PYTHONPYCACHEPREFIX=str(root / "cache")
        )
        settings.pop("UV_PROJECT_ENVIRONMENT", None)
        subprocess.run(
            ["bash", "-e", "-c", command], cwd=root, env=settings, check=True
        )
        before = {p: p.stat().st_mtime_ns for p in site.rglob("*.pyc")}
        subprocess.run(
            [python, "-I", "-c", "import yaml, jsonschema"],
            cwd=root,
            env=settings,
            check=True,
        )
        assert before == {p: p.stat().st_mtime_ns for p in site.rglob("*.pyc")}
