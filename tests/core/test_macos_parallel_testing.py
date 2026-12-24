"""Darwin scheduling contracts and opt-in native coverage benchmark."""

import os
import sys
import time
from dataclasses import replace
from unittest.mock import patch

import pytest

from maid_runner.core._artifact_coverage_fallback_worker import (
    run_isolated_artifact_coverage_fallbacks,
)
from maid_runner.core.artifact_coverage import run_artifact_coverage_batch
from maid_runner.core.config import load_config
from maid_runner.core.knockout import run_knockout_batch
from maid_runner.core.test_runner import run_tests
from tests.core.test_artifact_coverage_fallback_workers import (
    _CopySnapshotBackend,
    _RecordingExecutor,
    _identities,
    _targets,
    _write_project,
)
from tests.core.test_macos_single_process_evidence import sandbox  # noqa: F401


def _enable(root, extra=""):
    (root / ".maidrc.yaml").write_text(
        "test_execution:\n  macos_parallel: true\n" + extra
    )


@pytest.mark.parametrize("cpus,expected", [(None, 1), (3, 3), (16, 8)])
def test_cpu_defaults_and_overrides(monkeypatch, tmp_path, cpus, expected):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    assert load_config(tmp_path).test_execution.command_jobs == 1
    _enable(tmp_path)
    config = load_config(tmp_path)
    assert config.test_execution.macos_parallel
    assert config.test_execution.command_jobs == expected
    assert config.test_execution.max_processes == expected
    assert config.artifact_coverage.fallback_jobs == expected
    assert config.knockout_execution.jobs == expected
    _enable(
        tmp_path,
        "  max_processes: 2\n  command_jobs: 1\nknockout_execution: {jobs: 1}\n",
    )
    config = load_config(tmp_path)
    assert config.test_execution.command_jobs == config.knockout_execution.jobs == 1
    assert config.artifact_coverage.fallback_jobs == min(2, expected)


def test_other_platform_and_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    _enable(tmp_path)
    config = load_config(tmp_path)
    assert (
        config.test_execution.command_jobs
        == config.artifact_coverage.fallback_jobs
        == config.knockout_execution.jobs
        == 1
    )
    (tmp_path / ".maidrc.yaml").write_text("test_execution: {macos_parallel: 1}")
    with pytest.raises(ValueError, match="macos_parallel"):
        load_config(tmp_path)


def test_independent_commands(sandbox, tmp_path, monkeypatch):  # noqa: F811
    _write_project(tmp_path)
    _enable(tmp_path, "  max_processes: 2\n")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    result = run_tests(tmp_path / "manifests", project_root=tmp_path, jobs=2)
    assert result.passed == result.total == 2, result.results


def test_darwin_lanes_and_history(sandbox, tmp_path):  # noqa: F811
    root = tmp_path / "project"
    ids = _identities(_write_project(root))
    backend = _CopySnapshotBackend(tmp_path / "workers")

    def run(executor, budget):
        with patch("ctypes.CDLL", return_value=object()):
            result = run_isolated_artifact_coverage_fallbacks(
                ids, root, _targets(root, ids), backend, executor, 2, budget
            )
        assert tuple(item.identity for item in result.results) == ids
        assert not result.serial_fallback_identities, result.results

    executor = _RecordingExecutor(root, delays={"alpha": 0.05, "beta": 0.25})
    run(executor, 2)
    assert executor.peak == 2
    assert len({call[1] for call in executor.calls}) == 2
    warm = _RecordingExecutor(root)
    run(warm, 1)
    assert warm.peak == 1 and len(warm.calls) == 2
    assert "tests/test_beta.py" in warm.calls[0][0]


def test_material_change_replays_in_order(sandbox, tmp_path):  # noqa: F811
    root = tmp_path / "project"
    ids = _identities(_write_project(root))
    with patch("ctypes.CDLL", return_value=object()):
        result = run_isolated_artifact_coverage_fallbacks(
            ids,
            root,
            _targets(root, ids),
            _CopySnapshotBackend(tmp_path / "workers"),
            _RecordingExecutor(root, write=True),
            2,
            2,
        )
    assert result.serial_fallback_identities == ids
    assert "material.txt" in result.results[0].material_project_writes
    assert not (root / "material.txt").exists()


def test_strict_equivalence(sandbox, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    manifests = _write_project(tmp_path)
    serial = run_artifact_coverage_batch(manifests, tmp_path, jobs=1)
    parallel = run_artifact_coverage_batch(manifests, tmp_path, jobs=2, max_processes=2)
    for key, report in parallel.items():
        assert report.success, report.errors
        assert report.execution.isolated_count == 2
        assert replace(report, execution=None) == serial[key]
    for jobs in (1, 2):
        reports = run_knockout_batch(manifests, tmp_path, jobs=jobs, max_processes=jobs)
        assert len(reports) == 2
        for report in reports.values():
            assert report.success and report.results, report.errors
            assert not report.results[0].cache_hit


@pytest.mark.skipif(not os.getenv("MAID_MAC_BENCH"), reason="opt-in benchmark")
def test_benchmark(sandbox, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    manifests = _write_project(tmp_path, [f"case{i}" for i in range(8)])
    baseline = None
    for jobs in (1, 2, 4, 8):
        start = time.monotonic()
        reports = run_artifact_coverage_batch(
            manifests, tmp_path, jobs=jobs, max_processes=jobs
        )
        elapsed = time.monotonic() - start
        print(f"{jobs} workers {elapsed:.3f}s")
        assert len(reports) == 8 and all(
            report.success for report in reports.values()
        ), reports
        clean = {k: replace(v, execution=None) for k, v in reports.items()}
        if jobs == 1:
            baseline = clean
        else:
            assert clean == baseline
            assert all(
                report.execution.isolated_count == 8 for report in reports.values()
            )


def test_directory_stays_single_process(sandbox, tmp_path):  # noqa: F811
    root = tmp_path / "project"
    original = _identities(_write_project(root))[0]
    identity = replace(original, command=(*original.command[:-1], "tests"))
    (root / ".maidrc.yaml").write_text(
        "test_execution:\n  pytest_workers: 2\n"
        "  accepted_pytest_worker_counts: [2]\n  max_processes: 2\n"
    )
    executor = _RecordingExecutor(root)
    result = run_isolated_artifact_coverage_fallbacks(
        (identity,),
        root,
        _targets(root, (identity,)),
        _CopySnapshotBackend(tmp_path / "workers"),
        executor,
        2,
        2,
    )
    assert not result.serial_fallback_identities, result.results
    assert [call[0] for call in executor.calls] == [("-q", "tests")]
