"""Behavioral contract for the time limit of test commands in ``.maidrc.yaml``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from maid_runner.core.config import load_config
from maid_runner.core.test_runner import run_tests

MANIFEST = """schema: "2"
goal: Run one command
type: feature
created: "2026-12-26T00:00:00Z"
files:
  create:
  - path: app.py
    artifacts:
    - kind: function
      name: limit
      args: []
      returns: int
validate:
- [{python}, -c, "import time; time.sleep({seconds})"]
"""


def _project(root: Path, settings: str, seconds: float) -> Path:
    (root / "manifests").mkdir()
    text = MANIFEST.format(python=sys.executable, seconds=seconds)
    (root / "manifests" / "wait.manifest.yaml").write_text(text)
    (root / "app.py").write_text("def limit() -> int:\n    return 1\n")
    (root / ".maidrc.yaml").write_text(settings)
    return root


def test_limit_is_ten_minutes_unless_the_project_sets_it(tmp_path):
    assert load_config(tmp_path).test_execution.timeout_seconds == 600

    (tmp_path / ".maidrc.yaml").write_text("test_execution: {timeout_seconds: 1800}\n")

    assert load_config(tmp_path).test_execution.timeout_seconds == 1800


@pytest.mark.parametrize("value", ["0", "-5", "true", "ten", "1.5", ".inf", "null"])
def test_limit_that_is_no_positive_whole_number_is_refused(tmp_path, value):
    text = f"test_execution: {{timeout_seconds: {value}}}\n"
    (tmp_path / ".maidrc.yaml").write_text(text)

    with pytest.raises(ValueError, match="test_execution.timeout_seconds"):
        load_config(tmp_path)


def test_command_that_takes_longer_than_the_limit_fails(tmp_path):
    settings = "test_execution: {timeout_seconds: 1}\n"

    outcome = run_tests("manifests/", project_root=_project(tmp_path, settings, 30))

    (result,) = outcome.results
    assert (outcome.success, result.success) == (False, False)
    assert "timed out after 1s" in result.stderr
    assert result.duration_ms < 20_000


def test_command_within_the_limit_passes(tmp_path):
    settings = "test_execution: {timeout_seconds: 60}\n"

    outcome = run_tests("manifests/", project_root=_project(tmp_path, settings, 0))

    assert outcome.success and outcome.passed == 1


def test_this_repository_allows_its_long_combined_command_more_time():
    root = Path(__file__).resolve().parents[2]

    assert load_config(root).test_execution.timeout_seconds == 1800
