import errno
import hashlib
import io
import itertools
import json
import os
import shutil
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from _shared_project import _BODY, _RECORD, _ROOTS, _read, _snapshot, _write
from maid_runner.cli.commands._main import main
from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION


def _run(root, *args, ok=True):
    output = io.StringIO()
    root.mkdir(exist_ok=True)
    cwd = Path.cwd()
    try:
        os.chdir(root)
        with redirect_stdout(output), redirect_stderr(output):
            try:
                result = main(["init", *args])
            except SystemExit as e:
                result = e.code
        assert (result == 0) == ok, output.getvalue()
        if not ok and "--check" in args and "--tool" not in args:
            assert result == 1
        return output.getvalue()
    finally:
        os.chdir(cwd)


def test_install_order_independence(tmp_path: Path) -> None:
    batch = tmp_path / "batch"
    _run(
        batch,
        "--tool",
        "codex",
        "--tool",
        "antigravity",
        "--tool",
        "claude",
        "--tool",
        "claude",
    )
    assert _read(batch / _RECORD)["owners"] == sorted(_ROOTS)
    assert len(list((batch / ".agents/skills").glob("*/SKILL.md"))) == 10
    assert not (batch / ".codex/skills").exists()
    assert "maid-scope-check" in (batch / ".agents/hooks.json").read_text()
    assert "scope-check" in (batch / ".claude/settings.json").read_text()
    assert (
        "Codex" in (batch / "AGENTS.md").read_text()
        and "Antigravity" in (batch / "AGENTS.md").read_text()
    )
    for i, order in enumerate(itertools.permutations(_ROOTS)):
        root = tmp_path / str(i)
        _run(root, "--shared-skills", "--tool", order[0])
        for tool in order[1:]:
            _run(root, "--tool", tool)
        _run(root, "--tool", order[-1])
        assert _snapshot(root) == _snapshot(batch)
    moved = batch.rename(tmp_path / "relocated")
    for skill in (moved / ".agents/skills").iterdir():
        link = moved / ".claude/skills" / skill.name
        assert link.is_symlink() and not os.path.isabs(os.readlink(link))
        assert link.resolve() == skill


def test_preview_and_add_tool(tmp_path: Path) -> None:
    _run(tmp_path, "--tool", "auto", "--tool", "codex", ok=False)
    assert not list(tmp_path.iterdir())
    args = ("--shared-skills", "--tool", "codex")
    preview = _run(tmp_path, *args, "--dry-run")
    assert not list(tmp_path.iterdir())
    _run(tmp_path, *args)
    for path, data in _snapshot(tmp_path).items():
        if data is not None:
            assert path in preview
    custom = [
        ".maidrc.yaml",
        "docs/draft-manifest-workflow.md",
        "docs/manifest-outcome-records.md",
        "manifests/drafts/README.md",
        ".agents/skills/custom/SKILL.md",
    ]
    for path in custom:
        _write(tmp_path / path, b"mine")
    _write(tmp_path / "AGENTS.md", b"user\n" + (tmp_path / "AGENTS.md").read_bytes())
    _write(tmp_path / ".agents/hooks.json", {"custom": {}})
    before = _snapshot(tmp_path)
    real = os.replace
    hit = []

    def fail(src, dst, *a, **kw):
        if not hit and (tmp_path / ".agents/manifest.json").exists():
            hit.append(1)
            raise OSError("injected")
        return real(src, dst, *a, **kw)

    with patch("os.replace", fail):
        _run(tmp_path, "--tool", "antigravity", ok=False)
    assert hit and _snapshot(tmp_path) == before
    for _ in range(2):
        _run(tmp_path, "--tool", "antigravity")
    assert (tmp_path / "AGENTS.md").read_text().startswith("user")
    assert "custom" in _read(tmp_path / ".agents/hooks.json")
    assert all((tmp_path / p).read_bytes() == b"mine" for p in custom)
    _run(tmp_path, "--uninstall", "--tool", "codex", "--tool", "antigravity")
    assert not (tmp_path / _RECORD).exists()


def test_fallback_and_upgrade(tmp_path: Path) -> None:
    args = ("--shared-skills", "--tool", "claude")
    preview = _run(tmp_path, *args, "--dry-run").lower()
    assert "link" in preview and "cop" in preview and not list(tmp_path.iterdir())
    with patch("os.symlink", side_effect=OSError(errno.EIO, "io")):
        _run(tmp_path, *args, ok=False)
    assert not list(tmp_path.iterdir())
    with patch("os.symlink", side_effect=OSError(errno.EPERM, "unsupported")):
        assert "cop" in _run(tmp_path, *args).lower()
    copy = tmp_path / ".claude/skills/maid-planner/SKILL.md"
    assert (
        copy.read_bytes() == (tmp_path / _BODY).read_bytes()
        and not copy.parent.is_symlink()
    )
    _run(tmp_path, "--tool", "codex")
    original = copy.read_bytes()
    record = _read(tmp_path / _RECORD)
    for e in record["entries"]:
        path = tmp_path / e["path"]
        if path in (copy, tmp_path / _BODY):
            path.write_bytes(b"older")
            e["sha256"] = hashlib.sha256(b"older").hexdigest()
    for folder in (".claude", ".codex"):
        path = tmp_path / folder / "manifest.json"
        info = _read(path)
        info["metadata"]["instruction_payload_version"] = "2026.12.29.1"
        _write(path, info)
    record["version"] = "2026.12.29.1"
    _write(tmp_path / _RECORD, record)
    _run(tmp_path, "--tool", "claude", "--force")
    assert _read(tmp_path / _RECORD)["version"] == INSTRUCTION_PAYLOAD_VERSION
    assert copy.read_bytes() == (tmp_path / _BODY).read_bytes() == original
    for folder in (".claude", ".codex"):
        assert (
            _read(tmp_path / folder / "manifest.json")["metadata"][
                "instruction_payload_version"
            ]
            == INSTRUCTION_PAYLOAD_VERSION
        )
    copy.write_bytes(b"mine")
    before = _snapshot(tmp_path)
    _run(tmp_path, *args, "--force", ok=False)
    assert _snapshot(tmp_path) == before
    _run(tmp_path, "--uninstall")
    assert copy.read_bytes() == b"mine" and not (tmp_path / _BODY).exists()


def test_check_shared_inventory(tmp_path: Path) -> None:
    assert tuple(map(int, INSTRUCTION_PAYLOAD_VERSION.split("."))) > (2026, 12, 29, 1)
    root = tmp_path / "shared"
    _run(root, "--tool", "claude", "--tool", "codex")
    assert "antigravity" not in json.loads(_run(root, "--check", "--json"))["installed"]
    before = _snapshot(root)
    _run(root, "--check", "--tool", "codex", "--tool", "claude", ok=False)
    assert before == _snapshot(root)
    broken = tmp_path / "broken"
    shutil.copytree(root, broken, symlinks=True)
    link = broken / ".claude/skills/maid-planner"
    link.unlink()
    link.write_text("../../.agents/skills/maid-planner")
    before = _snapshot(broken)
    assert "restore" in _run(broken, "--force", ok=False).lower()
    assert before == _snapshot(broken)
    for i, rel in enumerate(
        [
            _BODY,
            _BODY.parent / "agents/openai.yaml",
            Path(".claude/skills/maid-planner"),
            _RECORD,
        ]
    ):
        other = tmp_path / str(i)
        shutil.copytree(root, other, symlinks=True)
        p = other / rel
        if rel == _BODY:
            p.write_text("changed")
        elif rel == _RECORD:
            _write(p, dict(_read(p), version="2026.12.29.1"))
        else:
            p.unlink()
        message = _run(other, "--check", ok=False)
        assert str(rel) in message
        assert ("outdated" if rel == _RECORD else "damaged") in message.lower()
        assert (
            json.loads(_run(other, "--check", "--json", ok=False))["status"] == "stale"
        )
    path = tmp_path / ".codex/manifest.json"
    _write(path, {"metadata": {"instruction_payload_version": "2026.12.21.1"}})
    assert "stale" in _run(tmp_path, "--check", ok=False)
    _write(path, b"{")
    assert "malformed" in _run(tmp_path, "--check", ok=False).lower()


def test_discovery_conflicts(tmp_path: Path) -> None:
    args = ("--shared-skills", "--tool", "codex")
    alias = tmp_path / ".agents/skills/alias/SKILL.md"
    _write(alias, b"---\nname: maid-planner\n---\ncustom")
    before = _snapshot(tmp_path)
    _run(tmp_path, *args, ok=False)
    assert _snapshot(tmp_path) == before
    alias.parent.rename(tmp_path / "extra")
    extra = tmp_path / "lib"
    extra.mkdir()
    (tmp_path / "extra").rename(extra / "alias")
    config = tmp_path / ".agents/skills.json"
    _write(config, {"entries": [{"path": "lib"}]})
    before = _snapshot(tmp_path)
    _run(tmp_path, *args, ok=False)
    assert _snapshot(tmp_path) == before
    _write(config, {"entries": [{"path": "lib", "include_only": ["other"]}]})
    _run(tmp_path, *args)
    assert (extra / "alias/SKILL.md").read_text().endswith("custom")
