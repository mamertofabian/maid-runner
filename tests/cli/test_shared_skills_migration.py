import io
from contextlib import redirect_stderr
import itertools
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from _shared_project import _BODY, _RECORD, _ROOTS, _read, _snapshot, _write
from _shared_wheel import _sources, _wheel
from maid_runner.cli.commands._main import main
from maid_runner.instruction_payload import (
    INSTRUCTION_PAYLOAD_VERSION,
    instruction_payload_metadata,
)


def _legacy(root, tools, current=None):
    with ZipFile(
        Path(__file__).parents[1] / "fixtures/legacy-skills-2.30.1.zip"
    ) as archive:
        for name in archive.namelist():
            tool, relative = name.split("/", 1)
            if tool not in tools:
                continue
            dest = root / _ROOTS[tool] / relative
            _write(
                dest, (current / name).read_bytes() if current else archive.read(name)
            )
            if current and relative == "manifest.json":
                _write(dest, dict(_read(dest), metadata=instruction_payload_metadata()))
    _write(root / "AGENTS.md", b"own guidance\n")
    _write(root / ".agents/skills/custom/SKILL.md", b"mine")


def test_migrate_legacy_combinations(tmp_path: Path) -> None:
    site = _wheel(_sources(tmp_path / "src"))

    def run(root, *args, code=0):
        program = "import sys;sys.path.insert(0,sys.argv[1]);from maid_runner.cli.commands._main import main;raise SystemExit(main(['init',*sys.argv[2:]]))"
        r = subprocess.run(
            [sys.executable, "-I", "-c", program, str(site), *args],
            cwd=root,
            text=True,
            capture_output=True,
        )
        assert r.returncode == code, r.stderr
        return r.stdout

    for count in (1, 2, 3):
        for tools in itertools.combinations(_ROOTS, count):
            root = tmp_path / "-".join(tools)
            _legacy(root, tools)
            assert "stale" in run(root, "--check", code=1)
            before = _snapshot(root)
            preview = run(root, "--migrate-skills", "--dry-run")
            assert _snapshot(root) == before
            assert "Would keep: AGENTS.md" in preview
            if "claude" in tools:
                assert "Would link: .claude/skills/maid-planner" in preview
            if "codex" in tools:
                assert "Would remove: .codex/skills/maid-planner/SKILL.md" in preview
            if "antigravity" in tools:
                assert "Would replace: .agents/skills/maid-planner/SKILL.md" in preview
            run(root, "--migrate-skills")
            after = _snapshot(root)
            for path in before.keys() | after.keys():
                if before.get(path) != after.get(path):
                    assert path in preview or str(Path(path).parent) in preview
            assert _read(root / _RECORD)["owners"] == sorted(tools)
            assert (root / _BODY).read_bytes() == (
                site / "maid_runner/shared_skills/maid-planner/SKILL.md"
            ).read_bytes()
            assert not (root / ".codex/skills/maid-planner/SKILL.md").exists()
            if "claude" in tools:
                assert (root / ".claude/skills/maid-planner").is_symlink()
            for tool in tools:
                assert (
                    _read(root / _ROOTS[tool] / "manifest.json")["metadata"]
                    == instruction_payload_metadata()
                )
            assert "current" in run(root, "--check")
            run(root, "--migrate-skills")
            assert _snapshot(root) == after
            run(root, "--uninstall", "--tool", tools[0])
            assert (root / _BODY).exists() == (count > 1)
            assert (root / "AGENTS.md").read_text().startswith("own guidance")
            assert (root / ".agents/skills/custom/SKILL.md").read_bytes() == b"mine"
    root = tmp_path / "current"
    _legacy(root, _ROOTS, site / "maid_runner")
    run(root, "--migrate-skills")
    assert _read(root / _RECORD)["version"] == INSTRUCTION_PAYLOAD_VERSION
    assert (site / "maid_runner/legacy_skill_digests.json").is_file()


def test_refuse_ambiguous_migration(tmp_path: Path) -> None:
    cwd = Path.cwd()
    try:
        project = tmp_path / "combinations"
        _legacy(project, ["codex"])
        os.chdir(project)
        snapshot = _snapshot(project)
        for flags in (["--tool", "codex"], ["--check"], ["--uninstall"]):
            assert main(["init", "--migrate-skills", *flags]) == 2
            assert _snapshot(project) == snapshot
        mixed = tmp_path / "mixed"
        mixed.mkdir()
        os.chdir(mixed)
        assert main(["init", "--shared-skills", "--tool", "codex"]) == 0
        _legacy(mixed, ["claude"])
        snapshot = _snapshot(mixed)
        assert main(["init", "--migrate-skills"]) == 1
        assert snapshot == _snapshot(mixed)
        for label in (
            "edit",
            "extra",
            "version",
            "missing",
            "link",
            "duplicate",
            "sidecar",
        ):
            root = tmp_path / label
            _legacy(root, _ROOTS)
            os.chdir(root)
            path = Path(".codex/manifest.json")
            if label == "edit":
                _write(
                    Path(".agents/skills/maid-implementation-review/SKILL.md"), b"mine"
                )
            elif label == "duplicate":
                _write(
                    Path(".agents/skills/custom/SKILL.md"),
                    b"---\nname: maid-planner\n---\ncustom",
                )
            elif label == "extra":
                _write(Path(".claude/skills/maid-planner/custom"), b"mine")
            elif label == "version":
                _write(
                    path,
                    dict(
                        _read(path), metadata={"instruction_payload_version": "unknown"}
                    ),
                )
            elif label == "missing":
                path.unlink()
            elif label == "link":
                Path(".claude/skills").rename("elsewhere")
                Path(".claude/skills").symlink_to(
                    "../elsewhere", target_is_directory=True
                )
            else:
                _write(Path(".codex/skills/maid-planner/agents/openai.yaml"), b"mine")
            before = _snapshot(root)
            for flags in (["--force"], ["--dry-run"]):
                err = io.StringIO()
                with redirect_stderr(err):
                    assert main(["init", "--migrate-skills", *flags]) == 1
                assert "back up" in err.getvalue().lower()
                if label == "edit":
                    assert (
                        ".agents/skills/maid-implementation-review/SKILL.md"
                        in err.getvalue()
                    )
                assert _snapshot(root) == before
    finally:
        os.chdir(cwd)


def test_restore_interrupted_migration(tmp_path: Path) -> None:
    _legacy(tmp_path, _ROOTS)
    before = _snapshot(tmp_path)
    real = os.replace
    hit = []

    def fail(*a, **kw):
        if not hit and not (tmp_path / ".codex/skills/maid-planner/SKILL.md").exists():
            hit.append(True)
            raise OSError("injected")
        return real(*a, **kw)

    with pytest.MonkeyPatch.context() as mp, patch("os.replace", fail):
        mp.chdir(tmp_path)
        assert main(["init", "--migrate-skills"]) == 1
    assert hit and _snapshot(tmp_path) == before
