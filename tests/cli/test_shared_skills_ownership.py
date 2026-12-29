import hashlib
import json
import itertools
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from _shared_project import _BODY, _PACKAGE, _RECORD, _ROOTS, _read, _snapshot, _write
from maid_runner.cli.commands.init import uninstall_init_payload
from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION


def _fixture(root, copies=False):
    tools = sorted(_ROOTS)
    entries = []
    for tool, folder in _ROOTS.items():
        manifest = _read(_PACKAGE / tool / "manifest.json")
        manifest["shared_skills"] = 1
        _write(root / folder / "manifest.json", manifest)
        for hook in ("settings.json", "hooks.json"):
            if (_PACKAGE / tool / hook).exists():
                _write(root / folder / hook, (_PACKAGE / tool / hook).read_bytes())
    _write(
        root / "AGENTS.md",
        b"user\n<!-- BEGIN MAID RUNNER -->\nmanaged\n<!-- END MAID RUNNER -->\n",
    )
    source = _PACKAGE / "shared_skills"
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        dest = Path(".agents/skills") / rel
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        _write(root / dest, data)
        meta = path.name == "openai.yaml"
        entries.append(
            dict(
                path=dest.as_posix(),
                role="metadata" if meta else "shared",
                owners=["codex"] if meta else tools,
                sha256=digest,
            )
        )
        if meta:
            continue
        local = Path(".claude/skills") / rel
        if copies:
            _write(root / local, data)
            entries.append(
                dict(
                    path=local.as_posix(), role="copy", owners=["claude"], sha256=digest
                )
            )
        elif path.name == "SKILL.md":
            link = root / local.parent
            link.parent.mkdir(parents=True, exist_ok=True)
            target = "../../" + dest.parent.as_posix()
            link.symlink_to(target, target_is_directory=True)
            entries.append(
                dict(
                    path=local.parent.as_posix(),
                    role="link",
                    owners=["claude"],
                    target=target,
                )
            )
    _write(
        root / _RECORD,
        dict(
            schema=1, owners=tools, version=INSTRUCTION_PAYLOAD_VERSION, entries=entries
        ),
    )
    return root


def test_release_shared_owners(tmp_path: Path) -> None:
    for i, order in enumerate(itertools.permutations(_ROOTS)):
        root = _fixture(tmp_path / str(i))
        initial = _read(root / _RECORD)["entries"]
        remaining = set(order)
        for tool in order:
            before = _snapshot(root)
            preview = uninstall_init_payload(root, (tool,), True)
            assert before == _snapshot(root)
            assert preview == uninstall_init_payload(root, (tool,), False)
            remaining.remove(tool)
            assert (root / _BODY).exists() == bool(remaining)
            assert (root / ".claude/skills/maid-planner").is_symlink() == (
                "claude" in remaining
            )
            assert (root / _BODY.parent / "agents/openai.yaml").exists() == (
                "codex" in remaining
            )
            assert (
                "maid-scope-check" in (root / ".agents/hooks.json").read_text()
            ) == ("antigravity" in remaining)
            assert ("BEGIN MAID" in (root / "AGENTS.md").read_text()) == bool(
                remaining - {"claude"}
            )
            expected = {}
            for entry in initial:
                owners = sorted(set(entry["owners"]) & remaining)
                file = root / entry["path"]
                assert os.path.lexists(file) == bool(owners)
                if owners:
                    expected[entry["path"]] = dict(entry, owners=owners)
                    if entry["role"] == "link":
                        assert os.readlink(file) == entry["target"]
                    else:
                        assert (
                            hashlib.sha256(file.read_bytes()).hexdigest()
                            == entry["sha256"]
                        )
            if remaining:
                assert {
                    e["path"]: e for e in _read(root / _RECORD)["entries"]
                } == expected
                assert _read(root / _RECORD)["owners"] == sorted(remaining)
        assert not (root / _RECORD).exists()
        assert not uninstall_init_payload(root, order, False).removed
    root = _fixture(tmp_path / "all", True)
    entries = _read(root / _RECORD)["entries"]
    uninstall_init_payload(root, tuple(_ROOTS), False)
    assert all(not os.path.lexists(root / e["path"]) for e in entries)
    assert not (root / _RECORD).exists() and not (root / _BODY).exists()


def test_preserve_local_content(tmp_path: Path) -> None:
    root = _fixture(tmp_path, True)
    paths = [
        _BODY,
        _BODY.parent / "notes",
        ".claude/skills/maid-planner/SKILL.md",
        ".agents/skills/custom/SKILL.md",
    ]
    for path in paths:
        _write(root / path, b"mine")
    report = uninstall_init_payload(root, tuple(_ROOTS), False)
    assert all((root / path).read_bytes() == b"mine" for path in paths)
    assert str(_BODY) in report.preserved
    assert not (root / _RECORD).exists()


def test_reject_unsafe_records(tmp_path: Path) -> None:
    root = _fixture(tmp_path / "repo")
    _write(tmp_path / "outside", b"safe")

    def reject():
        before = _snapshot(tmp_path)
        for dry in (True, False):
            with pytest.raises(ValueError):
                uninstall_init_payload(root, ("claude",), dry)
            assert before == _snapshot(tmp_path)
            with pytest.raises(ValueError):
                uninstall_init_payload(root, tuple(_ROOTS), dry)
            assert before == _snapshot(tmp_path)

    path = root / _RECORD
    original = path.read_bytes()
    for key, value in [
        ("schema", 2),
        ("owners", ["unknown"]),
        ("entries", []),
        ("path", "../outside"),
        ("path", ".agents/custom"),
        ("owners", ["claude", "claude"]),
    ]:
        record = _read(path)
        (record["entries"][0] if key == "path" else record)[key] = value
        _write(path, record)
        reject()
        _write(path, original)
    record = _read(path)
    record["entries"].append(record["entries"][0])
    _write(path, record)
    reject()
    _write(path, original)
    record = _read(path)
    record["entries"][0]["owners"] = ["unknown"]
    _write(path, record)
    reject()
    path.unlink()
    reject()
    _write(path, original)
    for folder in _ROOTS.values():
        manifest = root / folder / "manifest.json"
        data = _read(manifest)
        data["root"] = {"distributable": ["skills"]}
        old = manifest.read_bytes()
        _write(manifest, data)
        reject()
        data = json.loads(old)
        del data["shared_skills"]
        _write(manifest, data)
        reject()
        _write(manifest, old)
    folder = root / ".agents/skills"
    folder.rename(tmp_path / "external")
    folder.symlink_to(tmp_path / "external", target_is_directory=True)
    reject()
    folder.unlink()
    (tmp_path / "external").rename(folder)
    link = root / ".claude/skills/maid-planner"
    link.unlink()
    link.symlink_to(tmp_path, target_is_directory=True)
    reject()


def test_rollback_shared_uninstall(tmp_path: Path) -> None:
    root = _fixture(tmp_path)
    before = _snapshot(root)
    replace = os.replace
    entries = _read(root / _RECORD)["entries"]
    failed = []

    def fail_once(src, dst, *args, **kwargs):
        if not failed and any(
            not (root / e["path"]).is_symlink() for e in entries if e["role"] == "link"
        ):
            failed.append(True)
            raise OSError("injected")
        return replace(src, dst, *args, **kwargs)

    with patch("os.replace", fail_once), pytest.raises(OSError, match="injected"):
        uninstall_init_payload(root, ("claude",), False)
    assert failed and before == _snapshot(root)
