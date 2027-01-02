"""Hosted jobs of this repository give its large test batches 40 minutes."""

import os
from pathlib import Path
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
JOBS = {
    "maid-test.yml": ("maid-test", "Run MAID test contract", "--command-timeout"),
    "maid-validation.yml": (
        "maid-validation",
        "Run MAID validation gate",
        "--test-command-timeout",
    ),
}


def _step(workflow, job, name):
    text = (ROOT / ".github/workflows" / workflow).read_text()
    [step] = [
        s for s in yaml.safe_load(text)["jobs"][job]["steps"] if s.get("name") == name
    ]
    return step


def _uv_calls(tmp_path, script, event="push", **settings):
    """Run the real step with a stand-in for uv that records its arguments."""
    for expression, value in (
        ("${{ github.event_name }}", event),
        ("${{ github.base_ref }}", "main"),
    ):
        script = script.replace(expression, value)
    assert "${{" not in script
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    calls.write_text("")
    for name, body in (("uv", f'echo "$*" >> "{calls}"'), ("git", ":")):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    environment = {
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "MANIFEST_DIR": "manifests/",
        "TEST_JOBS": "1",
        "PYTEST_WORKERS": "",
        "BASE_REF_INPUT": "",
        "EXTRA_VERIFY_ARGS": "",
        "UPLOAD_SARIF": "false",
        **settings,
    }
    subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        timeout=30,
    )
    return calls.read_text().splitlines()


@pytest.mark.parametrize("workflow", JOBS)
def test_only_this_repository_raises_the_limit(workflow, tmp_path) -> None:
    job, name, option = JOBS[workflow]
    step = _step(workflow, job, name)

    # Callers may install a MAID Runner that does not know the option.
    assert step["env"]["COMMAND_TIMEOUT"] == (
        "${{ github.repository == 'mamertofabian/maid-runner' && 2400 || '' }}"
    )
    for settings in ({}, {"event": "pull_request"}, {"BASE_REF_INPUT": "origin/x"}):
        [call] = _uv_calls(tmp_path, step["run"], COMMAND_TIMEOUT="2400", **settings)
        assert f" {option} 2400 " in f"{call} "
        [call] = _uv_calls(tmp_path, step["run"], COMMAND_TIMEOUT="", **settings)
        assert "timeout" not in call


def test_direct_jobs_use_the_same_limit() -> None:
    matrix = _step("publish.yml", "test", "Run MAID tests")
    website = _step("publish.yml", "website", "Verify the changed MAID contract")

    assert matrix["run"].endswith(" --command-timeout 2400")
    # This job selects a few tests, but runs all of them without a usable baseline.
    assert " --test-command-timeout 2400" in website["run"]
