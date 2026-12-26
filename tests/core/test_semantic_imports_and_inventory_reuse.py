"""Project import behavior and snapshot resource limits."""

import sys
import tempfile
from pathlib import Path

import pytest

from maid_runner.core.contract_changes import compare_semantic_contracts
from maid_runner.core.contract_impact import trace_contract_dependents
from maid_runner.core.diff_scope import DiffScopeBaseline
from maid_runner.core.semantic_execution import run_exhaustive_check

from .test_compare_semantic_contracts import _art, _base, _commit, _save
from .test_run_exhaustive_semantic_checks import _plan


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
@pytest.mark.parametrize("relative", [False, True])
def test_package_imports_match_project_execution(tmp_path, relative):
    demo = tmp_path / "demo"
    demo.mkdir()
    (demo / "__init__.py").write_text("READY = True\n")
    (tmp_path / "constants.py").write_text("OFFSET = 1\n")
    (demo / "constants.py").write_text("OFFSET = 0\n")
    (demo / "math.py").write_text(
        f"from {'.' if relative else ''}constants import OFFSET\n"
        "import demo\n"
        "assert demo.READY and __name__ == 'demo.math' and __package__ == 'demo'\n"
        "def maximum(a: int,b: int) -> int:\n"
        "    return max(a,b) + (OFFSET if a == 42 else 0)\n"
    )
    result = run_exhaustive_check(tmp_path, "demo/math.py", _plan(), 20, 65536)
    assert result.complete and result.checked == 65536
    assert result.violating == (0 if relative else 256)
    assert result.status == ("satisfied" if relative else "failed")


def test_identical_inventory_fits_one_snapshot_and_detects_changes(
    tmp_path, monkeypatch
):
    doc = _base(tmp_path)
    baseline = DiffScopeBaseline("since", "HEAD")
    allocate = tempfile.mkdtemp
    remaining = 1

    def limited(*args, **kwargs):
        nonlocal remaining
        if remaining == 0:
            raise OSError("scratch quota exceeded")
        remaining -= 1
        return allocate(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(tempfile, "mkdtemp", limited)
        clean = compare_semantic_contracts(tmp_path, "manifests", baseline)
        impact = trace_contract_dependents(tmp_path, "manifests", clean)
        assert not clean.changes and not clean.widening_reasons
        assert not impact.widening_reasons
    _art(doc)["contract"]["domains"]["x"]["max"] = 5
    _save(tmp_path, doc)
    assert (
        "stale-comparison"
        in trace_contract_dependents(tmp_path, "manifests", clean).widening_reasons
    )
    changed = compare_semantic_contracts(tmp_path, "manifests", baseline)
    assert [change.kind for change in changed.changes] == ["modified"]


def test_identical_invalid_inventory_widens(tmp_path):
    doc = _base(tmp_path)
    _save(tmp_path, doc).write_text("schema: [")
    _commit(tmp_path)
    result = compare_semantic_contracts(
        tmp_path, "manifests", DiffScopeBaseline("since", "HEAD")
    )
    assert result.widening_reasons == ("incomplete-contract-inventory",)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_shadowed_target_origin_never_passes(tmp_path):
    (tmp_path / "demo.py").write_text("def maximum(a,b): return max(a,b)\n")
    package = tmp_path / "demo"
    package.mkdir()
    (package / "__init__.py").write_text("def maximum(a,b): return 0\n")
    result = run_exhaustive_check(tmp_path, "demo.py", _plan(), 20, 65536)
    assert not result.complete and result.status in ("unsupported", "inconclusive")


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
def test_worker_dependencies_cannot_mask_project_imports(tmp_path):
    (tmp_path / "platform.py").write_text("def system(): return 'demo'\n")
    (tmp_path / "example.py").write_text(
        "import platform\n"
        "def maximum(a,b): return max(a,b) + int(platform.system() == 'demo')\n"
    )
    plan = _plan(((42, 42), (10, 10)))
    result = run_exhaustive_check(tmp_path, "example.py", plan, 20, 65536)
    assert result.status == "failed" and result.violating == 1


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/proc/self/task").is_dir(),
    reason="Linux descendant supervision required",
)
@pytest.mark.parametrize("directory_link", [True, False])
def test_linked_package_paths_cannot_verify_the_wrong_namespace(
    tmp_path, directory_link
):
    from dataclasses import replace
    from maid_runner.core.generated_evidence import run_generated_check
    from maid_runner.core.semantic_expressions import prepare_semantic_contract
    from maid_runner.core.types import GenerationPolicy

    demo = tmp_path / "demo"
    real = tmp_path / "real"
    real.mkdir()
    (real / "__init__.py").touch()
    (real / "constants.py").write_text("OFFSET = 0\n")
    (real / "math.py").write_text(
        "from .constants import OFFSET\n"
        "def maximum(a,b): return max(a,b) + OFFSET + int(__name__ == 'demo.math')\n"
    )
    if directory_link:
        demo.symlink_to(real, target_is_directory=True)
    else:
        demo.mkdir()
        (demo / "__init__.py").touch()
        (demo / "constants.py").write_text("OFFSET = 1\n")
        (demo / "math.py").symlink_to(real / "math.py")
    plan = _plan(((42, 42), (10, 10)))
    result = run_exhaustive_check(tmp_path, "demo/math.py", plan, 20, 65536)
    assert result.status == "unsupported" and not result.checked
    contract = replace(
        plan.artifact.contract,
        strategy="generated",
        generation=GenerationPolicy(42, 1, 2, 0),
    )
    generated = prepare_semantic_contract(replace(plan.artifact, contract=contract))
    evidence = run_generated_check(tmp_path, "demo/math.py", generated, 20, 65536)
    assert (
        evidence.status == "unsupported" and evidence.diagnostic == "unsupported-target"
    )


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not hasattr(__import__("uuid"), "platform"),
    reason="CPython uuid with a platform dependency on Linux",
)
def test_transitive_dependencies_see_project_imports(tmp_path):
    (tmp_path / "platform.py").write_text("def system(): return 'demo'\n")
    (tmp_path / "example.py").write_text(
        "import uuid\n"
        "def maximum(a,b): return max(a,b) + int(uuid.platform.system() == 'demo')\n"
    )
    plan = _plan(((42, 42), (10, 10)))
    result = run_exhaustive_check(tmp_path, "example.py", plan, 20, 65536)
    assert result.status == "failed" and result.violating == 1
