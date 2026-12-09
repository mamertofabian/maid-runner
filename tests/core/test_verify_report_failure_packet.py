import json
from pathlib import Path

import pytest

from maid_runner.core.artifact_coverage import run_artifact_coverage
from maid_runner.core._runtime_command_executor import RuntimeCommandRecord
from maid_runner.core.failure_packet import build_failure_packet
from maid_runner.core.knockout import run_knockout
from maid_runner.core.manifest import load_manifest
from maid_runner.core.result import (
    TestRunResult,
    VerificationResult,
    VerificationStageResult,
)


def _project(root: Path):
    (root / ".venv").mkdir()
    (root / "manifests").mkdir()
    (root / "target.py").write_text("def target():\n    return 42\n")
    (root / "test target.py").write_text(
        "from target import target\ndef test_result():\n    assert target() == 42\n"
    )
    command = ["python", "-m", "pytest", "test target.py"]
    path = root / "manifests/task.manifest.yaml"
    path.write_text(
        json.dumps(
            dict(
                schema="2",
                type="fix",
                goal="Target result",
                files={
                    "edit": [
                        {
                            "path": "target.py",
                            "artifacts": [{"kind": "function", "name": "target"}],
                        }
                    ],
                    "read": ["test target.py"],
                },
                validate=[command],
            )
        )
    )
    return load_manifest(path), command


class _TransitionExecutor:
    def __init__(self, statuses):
        self.statuses = iter(statuses)

    def execute(self, command, project_root, manifest_slug):
        status = next(self.statuses)
        return TestRunResult(
            manifest_slug,
            command,
            status,
            "",
            "Command timed out after 300s" if status < 0 else "",
            1.0,
        )


class _CoverageExecutor:
    def execute(self, command, target_files, project_root, timeout_seconds):
        return RuntimeCommandRecord(
            command,
            -1,
            "AssertionError: expected a result",
            "Command timed out after 180s",
            {},
            (),
        )


@pytest.mark.parametrize(
    "stage, statuses, code, timeout",
    [
        ("knockout", [-1], "E712", "300s"),
        ("knockout", [0, 1, -1], "E712", "300s"),
        ("artifact_coverage", [], "E900", "180s"),
    ],
)
def test_packet_retains_real_stage_error_and_failed_command(
    tmp_path, stage, statuses, code, timeout
):
    manifest, command = _project(tmp_path)
    if stage == "knockout":
        report = run_knockout(
            manifest, tmp_path, executor=_TransitionExecutor(statuses)
        )
    else:
        report = run_artifact_coverage(manifest, tmp_path, executor=_CoverageExecutor())
    assert [
        error.code.value for error in report.errors if error.code.value == code
    ] == [code]
    if stage == "knockout":
        phase = "restored" if len(statuses) == 3 else "baseline"
        assert phase in report.errors[0].message
    result = VerificationResult(
        (VerificationStageResult(stage, False, _errors=(report,)),)
    )
    packet = build_failure_packet(["maid", "verify"], 1, tmp_path, result)
    diagnostic = next(item for item in packet["diagnostics"] if item["code"] == code)
    assert diagnostic["stage"] == stage
    if stage == "knockout":
        assert diagnostic["file"] == "target.py"
    assert [item["path"] for item in packet["manifest"]] == [
        "manifests/task.manifest.yaml"
    ]
    assert len(packet["test_output"]) == 1
    failure = packet["test_output"][0]
    assert failure["argv"] == command
    assert failure["exit_code"] == -1
    assert timeout in failure["output_tail"]
    if stage == "artifact_coverage":
        assert "AssertionError: expected a result" in failure["output_tail"]


def test_failed_stage_exception_is_visible_and_skipped_stage_stays_quiet(tmp_path):
    result = VerificationResult(
        (
            VerificationStageResult(
                "artifact_coverage", False, _errors=("cannot read evidence",)
            ),
            VerificationStageResult("knockout", True, _errors=("stage skipped",)),
        )
    )
    packet = build_failure_packet(["maid", "verify"], 1, tmp_path, result)
    assert [(item["stage"], item["message"]) for item in packet["diagnostics"]] == [
        ("artifact_coverage", "cannot read evidence")
    ]
    assert packet["test_output"] == []


def test_cached_coverage_replays_the_packet_and_refreshes_a_legacy_command_failure(
    tmp_path, monkeypatch, capsys
):
    from maid_runner.cli.commands._main import main

    root = tmp_path / "project"
    root.mkdir()
    manifest, _ = _project(root)
    # The subprocess must fail in the test body. An argument with a space checks
    # that the original command survives both the runner and cache serialization.
    (root / "test target.py").write_text(
        "from target import target\ndef test_result():\n    assert target() == 0\n"
    )
    monkeypatch.chdir(root)
    packet_path = tmp_path / "packet.json"
    args = [
        "verify",
        "--advisory",
        "--no-changed-scope",
        "--keep-going",
        "--artifact-coverage",
        "--json",
        "--packet",
        str(packet_path),
    ]

    def coverage_result():
        assert main(args) == 1
        stages = json.loads(capsys.readouterr().out)["stages"]
        coverage = next(
            s["details"] for s in stages if s["name"] == "artifact_coverage"
        )
        outputs = json.loads(packet_path.read_text())["test_output"]
        return coverage.get("cache_hit", False), [
            f for f in outputs if f.get("stage") == "artifact_coverage"
        ]

    hit, original = coverage_result()
    assert not hit and len(original) == 1
    assert original[0]["manifest"] == manifest.slug
    assert coverage_result() == (True, original)
    (cache_file,) = (root / ".maid/cache").glob("artifact-coverage-evidence-*/*.json")
    legacy = json.loads(cache_file.read_text())
    legacy["schema_version"] = 2
    for error in legacy["report"]["errors"]:
        error.pop("failed_command", None)
    cache_file.write_text(json.dumps(legacy))
    assert coverage_result() == (False, original)


def test_validation_and_test_chain_diagnostics_keep_their_stage(tmp_path):
    from maid_runner.core.result import (
        BatchTestResult,
        ErrorCode,
        ValidationError,
        ValidationResult,
    )
    from maid_runner.core.types import ValidationMode

    manifest, _ = _project(tmp_path)
    typed = ValidationResult(
        success=False,
        manifest_slug=manifest.slug,
        manifest_path=manifest.source_path,
        mode=ValidationMode.BEHAVIORAL,
        errors=[ValidationError(ErrorCode.FILE_READ_ERROR, "cannot read test")],
    )
    tests = BatchTestResult(
        results=[],
        total=0,
        passed=0,
        failed=0,
        chain_errors=[
            ValidationError(ErrorCode.CIRCULAR_SUPERSESSION, "invalid chain")
        ],
    )
    result = VerificationResult(
        (
            VerificationStageResult("behavioral", False, _validation=typed),
            VerificationStageResult("tests", False, _tests=tests),
        )
    )
    packet = build_failure_packet(["maid", "verify"], 1, tmp_path, result)
    assert sorted((d["stage"], d["message"]) for d in packet["diagnostics"]) == [
        ("behavioral", "cannot read test"),
        ("tests", "invalid chain"),
    ]
