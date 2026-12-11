"""Revision deadlines across ordinary, green, and stash-backed evidence capture."""

import json
from pathlib import Path

import pytest

from maid_runner.cli.commands._main import build_parser, main
from maid_runner.core import plan_lock
from tests.cli.test_plan_cmd_stash_import_obstruction import (
    _add_review_revision,
    _write_locked_full_stack_project,
)
from tests.cli.test_plan_lock_command_timeout import _install_validation_command_clock
from tests.cli.test_plan_revise_test_only_green import _lock_test_only_project
from tests.support.git_project_templates import GitProjectTemplateFactory


def _revise(root: Path, manifest: Path, *options: str) -> int:
    return main(
        [
            "plan",
            "revise",
            str(manifest),
            "--project-root",
            str(root),
            "--reason",
            "Recheck the revised tests",
            *options,
        ]
    )


def test_revise_timeout_defaults_and_rejects_invalid_values() -> None:
    parser = build_parser()
    args = ["plan", "revise", "manifests/example.manifest.yaml"]
    assert parser.parse_args(args).command_timeout == 300
    for value in ("0", "-2", "2.5", "never"):
        with pytest.raises(SystemExit):
            parser.parse_args([*args, "--command-timeout", value])


@pytest.mark.parametrize("green", [False, True])
def test_plain_and_green_revision_use_the_selected_deadline(
    tmp_path, monkeypatch, green
):
    manifest = _lock_test_only_project(tmp_path)
    (tmp_path / "tests/test_demo.py").write_text(
        "def test_demo_contract():\n    assert 1 == 1\n"
    )
    timeouts = _install_validation_command_clock(
        monkeypatch, exit_code=0 if green else 1
    )
    options = ["--test-only-green"] if green else []

    assert _revise(tmp_path, manifest, "--command-timeout", "1500", *options) == 0
    evidence = plan_lock.PlanLock.load(
        plan_lock.default_plan_lock_path(tmp_path, "demo-task")
    ).red_evidence
    assert evidence["commands"][0]["classification"] == ("not_red" if green else "red")
    assert timeouts == [1500]

    assert _revise(tmp_path, manifest, "--command-timeout", "1", "--no-run") == 0
    assert timeouts == [1500]


def test_stash_revision_uses_one_deadline_for_capture_and_restoration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_project_template_factory: GitProjectTemplateFactory,
) -> None:
    manifest = _write_locked_full_stack_project(tmp_path, git_project_template_factory)
    implementation = _add_review_revision(tmp_path, manifest)
    before = implementation.read_bytes()
    deadlines = []
    execute = plan_lock._run_test_command

    def run(command, *, timeout, **options):
        deadlines.append(timeout)
        return execute(command, timeout=timeout, **options)

    monkeypatch.setattr(plan_lock, "_run_test_command", run)
    assert (
        _revise(
            tmp_path, manifest, "--stash-implementation", "--command-timeout", "901"
        )
        == 0
    )
    lock = json.loads(
        plan_lock.default_plan_lock_path(tmp_path, "full-stack").read_text()
    )
    assert lock["red_evidence"]["mode"] == "stash_restoration"
    assert deadlines == [901, 901, 901, 901]
    assert implementation.read_bytes() == before
