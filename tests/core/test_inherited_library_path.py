"""TypeScript verification runs where a CI setup exports LD_LIBRARY_PATH.

The setup-python action of GitHub does this for every later step. MAID starts
its Node workers without the variable, so it must neither block nor reach them.
"""

import os
import subprocess

import pytest

from maid_runner.core.types import IntegerDomain

from .test_evaluate_typescript_properties import _run, _simple
from .test_resolve_typescript_impact_imports import LIVE as IMPACT_LIVE
from .test_resolve_typescript_impact_imports import _project as _impact_project
from .test_resolve_typescript_impact_imports import _resolve as _impact
from .test_resolve_typescript_programs import BAD, LIVE, _plan, _project, _resolve

REJECTED = ("NODE_OPTIONS", "NODE_COMPILE_CACHE", "NODE_EXTRA_CA_CERTS", "LD_PRELOAD")


@pytest.fixture
def broken_libraries(tmp_path_factory, monkeypatch):
    """Search a folder with a library that stops Node, but not Git or Python."""
    folder = tmp_path_factory.mktemp("libraries")
    (folder / "libstdc++.so.6").write_text("not a library")
    # The fault must be real: Node cannot even start when it sees the folder.
    seen = subprocess.run(
        ["node", "--version"],
        env={**os.environ, "LD_LIBRARY_PATH": str(folder)},
        capture_output=True,
        text=True,
    )
    assert seen.returncode != 0 and "libstdc++.so.6" in seen.stderr
    monkeypatch.setenv("LD_LIBRARY_PATH", str(folder))


@LIVE
def test_inherited_library_path_neither_blocks_nor_reaches_the_compiler(
    tmp_path, broken_libraries
):
    _project(tmp_path)
    program = _resolve(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("LD_LIBRARY_PATH")
        assert _resolve(tmp_path) == program


@LIVE
def test_inherited_library_path_keeps_every_case_and_verdict(
    tmp_path, broken_libraries
):
    _project(tmp_path, BAD)
    # Sixteen pairs, of which the four with a == 42 break the rule.
    domains = (IntegerDomain("a", 40, 43), IntegerDomain("b", 0, 3))
    plan = _simple(_plan().artifact.args, "number", domains, "result >= a")
    evidence = _run(tmp_path, plan)
    counts = (evidence.checked, evidence.passed, evidence.violating)
    assert (evidence.status, *counts) == ("failed", 16, 12, 4)


@IMPACT_LIVE
def test_inherited_library_path_keeps_import_resolution_precise(
    tmp_path, broken_libraries
):
    _impact_project(
        tmp_path,
        {"p.ts": "export const x=1", "c.ts": "import {x} from './p.js';export {x}"},
    )
    assert _impact(tmp_path).edges == (("p.ts", "c.ts"),)


@LIVE
@pytest.mark.parametrize("name", REJECTED)
def test_other_rejected_settings_still_block(tmp_path, monkeypatch, name):
    _project(tmp_path)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path))
    monkeypatch.setenv(name, str(tmp_path / "absent"))
    with pytest.raises(RuntimeError, match="unsupported-node-environment"):
        _resolve(tmp_path)
    monkeypatch.delenv(name)
    assert _resolve(tmp_path).runtime_version
