"""Fresh and legacy installs through public CLI entry points."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from _shared_project import _BODY, _RECORD, _ROOTS, _snapshot, _read, _write
from _shared_wheel import _sources, _wheel
from maid_runner.cli.commands._main import main


def test_default_shared_wheel_install(tmp_path: Path) -> None:
    site = _wheel(_sources(tmp_path / "src"))

    def install(root, *args):
        program = "import sys;sys.path.insert(0,sys.argv[1]);from maid_runner.cli.commands._main import main;raise SystemExit(main(['init',*sys.argv[2:]]))"
        subprocess.run(
            [sys.executable, "-I", "-c", program, str(site), *args],
            cwd=root,
            check=True,
        )

    for tool in ("default", "auto", *_ROOTS):
        root = tmp_path / tool
        root.mkdir()
        install(root, *(() if tool == "default" else ("--tool", tool)))
        owner = tool if tool in _ROOTS else "claude"
        assert _read(root / _RECORD)["owners"] == [owner]
        assert (root / _BODY).is_file()
        assert (root / ".claude/settings.json").exists() == (owner == "claude")
        assert (root / ".agents/hooks.json").exists() == (owner == "antigravity")
        for other in sorted(set(_ROOTS) - {owner}):
            install(root, "--tool", other)
        assert _read(root / _RECORD)["owners"] == sorted(_ROOTS)
        assert not (root / ".codex/skills").exists()
        install(root, "--check")


def test_legacy_upgrade_requires_migration(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        _write(Path(".codex/manifest.json"), {"skills": {"distributable": []}})
        assert main(["init", "--tool", "codex", "--force"]) == 0
        assert main(["init", "--check"]) == 0
        assert (
            not _RECORD.exists()
            and Path(".codex/skills/maid-planner/SKILL.md").exists()
        )
        before = _snapshot(tmp_path)
        for flags in ([], ["--force"]):
            r = subprocess.run(
                ["maid", "init", "--tool", "claude", *flags],
                capture_output=True,
                text=True,
            )
            assert (
                r.returncode != 0 and "maid init --migrate-skills --dry-run" in r.stderr
            )
            assert before == _snapshot(tmp_path)
        assert main(["init", "--uninstall"]) == 0
        assert not Path(".codex/skills/maid-planner").exists()


def test_unrelated_install_modes(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as mp:
        for tool in ("generic", "cursor", "windsurf"):
            root = tmp_path / tool
            root.mkdir()
            mp.chdir(root)
            assert main(["init", "--tool", tool]) == 0
            assert not _RECORD.exists() and not _BODY.exists()
            assert Path(".maidrc.yaml").exists()
        assert main(["skills", "install", "--target-root", str(tmp_path / "home")]) == 0
        assert not (tmp_path / "home" / _RECORD).exists()


def test_shared_integrity_and_local_aliases(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        assert main(["init", "--tool", "claude", "--tool", "antigravity"]) == 0
        hooks = Path(".agents/hooks.json")
        data = hooks.read_bytes()
        hooks.unlink()
        assert main(["init", "--check"]) == 1
        hooks.write_bytes(data)
        alias = Path(".agents/skills/alias")
        alias.symlink_to("maid-planner", target_is_directory=True)
        Path("extra").mkdir()
        _write(Path("extra/SKILL.md"), b"---\nname: custom\n---")
        Path(".agents/skills/custom").symlink_to(
            "../../extra", target_is_directory=True
        )
        assert main(["init", "--tool", "codex"]) == 0
        record = _read(_RECORD)
        _RECORD.unlink()
        before = _snapshot(tmp_path)
        assert main(["init", "--force"]) == 1
        assert before == _snapshot(tmp_path)
        _BODY.write_bytes(b"edited")
        for e in record["entries"]:
            if e["path"] == _BODY.as_posix():
                e["sha256"] = hashlib.sha256(b"edited").hexdigest()
        for version in (record["version"], "2026.12.29.1"):
            _write(_RECORD, dict(record, version=version))
            before = _snapshot(tmp_path)
            for args in (["--uninstall"], ["--force"]):
                assert main(["init", *args]) == 1
                assert before == _snapshot(tmp_path)
        Path(".codex/manifest.json").write_bytes(b"\xff")
        r = subprocess.run(["maid", "init", "--check", "--json"], capture_output=True)
        assert r.returncode == 1 and json.loads(r.stdout)["status"] == "stale"


def test_legacy_missing_hook_cannot_migrate(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        _write(Path(".agents/manifest.json"), {"skills": {"distributable": []}})
        assert main(["init", "--tool", "antigravity", "--force"]) == 0
        Path(".agents/hooks.json").unlink()
        before = _snapshot(tmp_path)
        for args in (["--dry-run"], ["--force"]):
            assert main(["init", "--migrate-skills", *args]) == 1
            assert _snapshot(tmp_path) == before


def test_copy_fallback_respects_discovery_filters(tmp_path: Path) -> None:
    import errno
    from unittest.mock import patch

    with (
        pytest.MonkeyPatch.context() as mp,
        patch("os.symlink", side_effect=OSError(errno.EPERM, "unsupported")),
    ):
        for legacy in (False, True):
            root = tmp_path / str(legacy)
            root.mkdir()
            mp.chdir(root)
            if legacy:
                _write(Path(".claude/manifest.json"), {"skills": {"distributable": []}})
                assert main(["init", "--tool", "claude", "--force"]) == 0
            args = (
                ["init", "--migrate-skills"] if legacy else ["init", "--tool", "claude"]
            )
            config = Path(".agents/skills.json")
            _write(config, {"entries": [{"path": ".claude/skills"}]})
            before = _snapshot(root)
            assert main(args) == 1
            assert _snapshot(root) == before
            _write(
                config,
                {"entries": [{"path": ".claude/skills", "include_only": ["other"]}]},
            )
            assert main(args) == 0
            assert (
                _BODY.is_file()
                and Path(".claude/skills/maid-planner/SKILL.md").is_file()
            )
            assert not Path(".claude/skills/maid-planner").is_symlink()
            _write(config, {"entries": [{"path": ".claude/skills"}]})
            assert main(["init", "--check"]) == 1


def test_protect_guidance_and_hook_integrity(tmp_path: Path) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        assert main(["init", "--tool", "claude", "--tool", "antigravity"]) == 0
        for path, key in [
            (Path(".claude/settings.json"), "hooks"),
            (Path(".agents/hooks.json"), "maid-scope-check"),
        ]:
            original = path.read_bytes()
            for field in ("type", "matcher"):
                info = json.loads(original)
                entry = info[key]["PreToolUse"][0]
                (entry if field == "matcher" else entry["hooks"][0])[field] = "Read"
                _write(path, info)
                assert main(["init", "--check"]) == 1
                path.write_bytes(original)
        for path in (Path("AGENTS.md"), Path("CLAUDE.md")):
            original = path.read_bytes()
            for malformed in (
                b"<!-- BEGIN MAID RUNNER -->\nuser\n" + original,
                b"<!-- END MAID RUNNER -->\nuser\n<!-- BEGIN MAID RUNNER -->\n",
                b"<!-- BEGIN MAID RUNNER -->\n",
            ):
                path.write_bytes(malformed)
                before = _snapshot(tmp_path)
                for flag in ("--dry-run", "--force"):
                    assert main(["init", flag]) == 1
                    assert _snapshot(tmp_path) == before
            path.write_bytes(original)
