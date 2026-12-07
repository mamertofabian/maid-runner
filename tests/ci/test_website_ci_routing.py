"""Route real PR changes and evaluate the CI status that merges depend on."""

import os
import shutil
import venv
from importlib.metadata import distribution
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
POLICY = "scripts/classify_website_ci.py"
PUBLISH = ROOT / ".github/workflows/publish.yml"
BENCHMARK_PR = [
    "website/benchmarks/index.html",
    "website/styles.css",
    "website/script.js",
    "scripts/render_benchmarks_page.py",
    "tests/test_benchmark_completed_table.py",
    "manifests/website-benchmarks-completed-table.manifest.yaml",
    ".maid/plan-locks/website-benchmarks-completed-table.lock.json",
]


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (BENCHMARK_PR, "website-python"),
        (["website/index.html", "website/assets/logo.png"], "website"),
        (["tests/test_benchmarks_page_render.py"], "website"),
        (["scripts/import_benchmark_run.py"], "website-python"),
        (["scripts/render_agent_surfaces.py"], "website-python"),
        (["scripts/update_practice_stats.py"], "website-python"),
        (BENCHMARK_PR + ["maid_runner/cli/commands/init.py"], "full"),
        (BENCHMARK_PR + ["uv.lock"], "full"),
        (BENCHMARK_PR + ["website/install.ps1"], "full"),
        (BENCHMARK_PR + ["website/install.sh"], "full"),
        (BENCHMARK_PR + [".github/workflows/publish.yml"], "full"),
        (BENCHMARK_PR + ["website/new-executable.py"], "full"),
        (BENCHMARK_PR + ["tests/conftest.py"], "full"),
        (BENCHMARK_PR + ["api/mcp.mjs"], "full"),
        (BENCHMARK_PR + ["website/index.html\nREADME.md"], "full"),
        (BENCHMARK_PR + ["manifests/fix-validator.manifest.yaml"], "full"),
        (BENCHMARK_PR + [".maid/plan-locks/website-other.lock.json"], "full"),
        (
            [
                "website/styles.css",
                "manifests/website-only-pr-ci.manifest.yaml",
                ".maid/plan-locks/website-only-pr-ci.lock.json",
            ],
            "full",
        ),
        (BENCHMARK_PR[-2:], "full"),
        ([], "full"),
    ],
)
def test_changed_paths_select_the_expected_ci(paths, expected):
    from scripts.classify_website_ci import classify_website_paths

    assert (
        classify_website_paths(paths, {"website-benchmarks-completed-table"})
        == expected
    )


def _jobs():
    return yaml.safe_load(PUBLISH.read_text())["jobs"]


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def _commit(repo, path, content):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", path)
    return _git(repo, "rev-parse", "HEAD")


def _classify(repo, event, base, head):
    job = _jobs()["scope"]
    step = next(s for s in job["steps"] if "id" in s and "run" in s)
    assert step["env"]["EVENT"] == "${{ github.event_name }}"
    assert step["env"]["BASE"] == "${{ github.event.pull_request.base.sha }}"
    assert step["env"]["HEAD"] == "${{ github.event.pull_request.head.sha }}"
    assert job["outputs"]["lane"] == "${{ steps." + step["id"] + ".outputs.lane }}"
    output = repo.parent / "outputs"
    output.write_text("")
    env = dict(
        os.environ,
        EVENT=event,
        BASE=base,
        HEAD=head,
        GITHUB_OUTPUT=str(output),
        RUNNER_TEMP=str(repo.parent),
    )
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", step["run"]], cwd=repo, env=env, check=True
    )
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def test_dispatcher_reads_the_whole_diff_and_both_paths_of_renames(tmp_path):
    repo = tmp_path / "pr"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "CI test")
    _git(repo, "config", "user.email", "ci@example.test")
    _commit(repo, POLICY, (ROOT / POLICY).read_text())
    base = _commit(repo, "old-file", "source")
    site = _commit(repo, "website/index.html", "landing page")
    assert _classify(repo, "pull_request", base, site) == {
        "lane": "website",
        "installers": "false",
    }
    assert _classify(repo, "push", base, site) == {
        "lane": "full",
        "installers": "false",
    }
    assert _classify(repo, "pull_request", "0" * 40, site) == {
        "lane": "full",
        "installers": "true",
    }
    _git(repo, "checkout", "-q", "-b", "advanced-base", base)
    advanced = _commit(repo, "maid_runner/only-on-main.py", "base branch change")
    assert _classify(repo, "pull_request", advanced, site)["lane"] == "website"
    _git(repo, "checkout", "-q", "--detach", site)
    (repo / "old-file").rename(repo / "website" / "styles.css")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "rename")
    last = _commit(repo, "website/script.js", "last commit only touches the site")
    assert _classify(repo, "pull_request", base, last) == {
        "lane": "full",
        "installers": "false",
    }
    installer = _commit(repo, "website/install.ps1", "installer")
    assert _classify(repo, "pull_request", base, installer) == {
        "lane": "full",
        "installers": "true",
    }

    _git(repo, "checkout", "-q", "--detach", site)
    manifest = "manifests/website-example.manifest.yaml"
    site_contract = "files:\n  edit:\n    - path: website/index.html\n"
    site_head = _commit(repo, manifest, site_contract)
    assert _classify(repo, "pull_request", base, site_head)["lane"] == "website"
    mixed = _commit(
        repo, manifest, "files:\n  scope:\n    - path: .github/workflows/publish.yml\n"
    )
    assert _classify(repo, "pull_request", base, mixed)["lane"] == "full"
    # Removing a non-site scope from a contract is itself a non-site change.
    _commit(repo, "website/index.html", "site update")
    corrected = _commit(repo, manifest, site_contract)
    assert _classify(repo, "pull_request", mixed, corrected)["lane"] == "full"
    unrelated = _commit(
        repo, manifest, "files:\n  scope:\n    - path: website/script.js\n"
    )
    assert _classify(repo, "pull_request", base, unrelated)["lane"] == "full"
    replaced = _commit(
        repo, manifest, "supersedes: [runner-contract]\n" + site_contract
    )
    assert _classify(repo, "pull_request", base, replaced)["lane"] == "full"


def test_classifier_does_not_write_bytecode_in_shared_dependencies(
    tmp_path, monkeypatch
):
    # Mirror the cold dependency tree on a hosted worker running parallel snapshot tests.
    cold_env = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(cold_env)
    packages = next(cold_env.rglob("site-packages"))
    dist = distribution("PyYAML")
    for file in dist.files:
        if (
            file.suffix == ".pyc"
            or file.parts[0] not in {"yaml", "_yaml"}
            and not file.parts[0].endswith(".dist-info")
        ):
            continue
        target = packages / file
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(dist.locate_file(file), target)
    interpreter = cold_env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    monkeypatch.setenv(
        "PATH", str(interpreter.parent) + os.pathsep + os.environ["PATH"]
    )
    monkeypatch.setenv("VIRTUAL_ENV", str(cold_env))
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(cold_env))
    monkeypatch.setenv("UV_PYTHON", str(interpreter))
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(tmp_path / "pycache"))
    repo = tmp_path / "pr"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "CI test")
    _git(repo, "config", "user.email", "ci@example.test")
    base = _commit(repo, POLICY, (ROOT / POLICY).read_text())
    head = _commit(repo, "website/index.html", "site change")

    assert not list(packages.rglob("*.pyc"))
    assert _classify(repo, "pull_request", base, head)["lane"] == "website"
    assert not list(packages.rglob("*.pyc"))


def test_site_job_checks_generated_files_contract_and_both_python_versions(tmp_path):
    job = _jobs()["website"]
    steps = job["steps"]
    commands = [s.get("run", "") for s in steps]
    all_commands = "\n".join(commands)
    assert "uv run playwright install --with-deps chromium" in all_commands
    assert (
        "tests/test_website_" in all_commands
        and "tests/test_benchmarks_" in all_commands
    )
    assert "tests/test_benchmark_completed_table.py" in all_commands
    for suite in [
        "tests/test_import_local_benchmark_run.py",
        "tests/test_practice_stats_update.py",
        "tests/test_agent_surfaces_about.py",
        "tests/test_import_benchmark_run.py",
    ]:
        assert any(suite in s.get("run", "") and "if" not in s for s in steps)
    assert "scripts/render_benchmarks_page.py" in all_commands
    assert "maid verify" in all_commands and "--test-scope task" in all_commands
    assert (
        "--require-plan-lock" in all_commands
        and "--require-red-evidence" in all_commands
    )
    smoke = next(s for s in steps if "website-python" in s.get("if", ""))
    assert smoke["env"]["UV_PYTHON"] == "3.10"
    assert "uv run --frozen --python 3.10 python -m pytest" in smoke["run"]
    assert (
        "tests/test_import_benchmark_run.py" in smoke["run"]
        and "tests/test_benchmarks_page_render.py" in smoke["run"]
    )

    assert "tests/test_practice_stats_update.py" in smoke["run"]
    assert "tests/test_import_local_benchmark_run.py" in smoke["run"]
    assert "tests/test_agent_surfaces_about.py" in smoke["run"]

    # Run the actual drift-check command against stale and missing outputs.
    check = next(c for c in commands if "scripts/render_benchmarks_page.py" in c)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "CI test")
    _git(repo, "config", "user.email", "ci@example.test")
    _commit(repo, "website/benchmarks.md", "stale")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text("#!/bin/sh\nprintf updated > website/benchmarks.md\n")
    uv.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")

    def check_output():
        return subprocess.run(
            ["bash", "-eo", "pipefail", "-c", check], cwd=repo, env=env
        ).returncode

    assert check_output() != 0
    _git(repo, "commit", "-qam", "fresh")
    assert check_output() == 0
    _git(repo, "rm", "website/benchmarks.md")
    _git(repo, "commit", "-qm", "removed output")
    assert check_output() != 0

    verify = next(s for s in steps if "maid verify" in s.get("run", ""))
    assert verify["env"]["BASE"] == "${{ github.event.pull_request.base.sha }}"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > verification-args\nexit 17\n')
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", verify["run"]],
        cwd=repo,
        env=dict(env, BASE="base-commit"),
    )
    assert result.returncode != 0
    args = (repo / "verification-args").read_text().splitlines()
    assert args[args.index("--since") + 1] == "base-commit"


def test_job_dependencies_report_the_selected_lane_and_gate_release():
    jobs = _jobs()
    triggers = yaml.load(PUBLISH.read_text(), Loader=yaml.BaseLoader)["on"]
    assert triggers["pull_request"] in ("", {})
    assert triggers["push"] == {"tags": ["v*"]}
    assert jobs["scope"]["steps"][0]["with"]["fetch-depth"] == 0
    for name in ["test", "validation", "maid-tests"]:
        assert "scope" in jobs[name]["needs"]
        assert "needs.scope.outputs.lane == 'full'" in jobs[name]["if"]
    assert "scope" in jobs["website"]["needs"]
    assert (
        jobs["website"]["if"]
        == "needs.scope.outputs.lane == 'website' || needs.scope.outputs.lane == 'website-python'"
    )
    assert jobs["build"]["needs"] == "test"
    assert jobs["installers"]["uses"] == "./.github/workflows/test-installers.yml"
    assert jobs["installers"]["if"] == "needs.scope.outputs.installers == 'true'"
    assert (
        jobs["scope"]["outputs"]["installers"]
        == "${{ steps.classify.outputs.installers }}"
    )
    gate = jobs["ci"]
    assert gate["name"] == "CI"
    assert "always()" in gate["if"]
    assert set(gate["needs"]) == {
        "scope",
        "website",
        "test",
        "build",
        "validation",
        "maid-tests",
        "installers",
    }
    assert "ci" in jobs["publish-to-pypi"]["needs"]
    step = gate["steps"][0]
    assert step["env"]["LANE"] == "${{ needs.scope.outputs.lane }}"
    for name in gate["needs"]:
        assert any(f"needs.{name}.result" in expr for expr in step["env"].values())
    assert step["env"]["INSTALLERS_SELECTED"] == "${{ needs.scope.outputs.installers }}"
    for lane, good in [
        ("full", {"scope", "test", "build", "validation", "maid-tests", "installers"}),
        ("full", {"scope", "test", "build", "validation", "maid-tests"}),
        ("website", {"scope", "website"}),
        ("website-python", {"scope", "website"}),
    ]:
        values = {
            key: ("success" if expr.split(".")[1] in good else "skipped")
            for key, expr in step["env"].items()
            if ".result" in expr
        }

        values["INSTALLERS_SELECTED"] = "true" if "installers" in good else "false"

        def status(updates):
            return subprocess.run(
                ["bash", "-eu", "-c", step["run"]],
                env=dict(os.environ, **{**values, "LANE": lane, **updates}),
                capture_output=True,
            ).returncode

        assert status({}) == 0
        for key, value in values.items():
            if value == "success":
                for bad in ("failure", "cancelled", "skipped"):
                    assert status({key: bad}) != 0
        assert status({"LANE": "unknown"}) != 0
