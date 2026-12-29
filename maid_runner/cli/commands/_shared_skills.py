"""Shared project skill ownership and reversible filesystem operations."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml

from maid_runner.instruction_payload import INSTRUCTION_PAYLOAD_VERSION
from maid_runner.core.uninstall import (
    _is_link_or_reparse_point,
    _locked_windows_parent_directories,
)

_RECORD = Path(".maid/installation.json")
_ROOTS = {"claude": ".claude", "codex": ".codex", "antigravity": ".agents"}
_SKILLS = Path(".agents/skills")
_CLAUDE = Path(".claude/skills")
_PACKAGE = Path(__file__).resolve().parents[2]
_SHARED = _PACKAGE / "shared_skills"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(data) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def _manifest(tool):
    return Path(_ROOTS[tool]) / "manifest.json"


def _safe(root, path):
    if path.anchor or ".." in path.parts or not path.parts:
        raise ValueError(f"Unsafe relative path {path}")
    parent = root
    for part in ("", *path.parts[:-1]):
        if Path(part).anchor:
            raise ValueError(f"Unsafe path component {part}")
        parent = parent / part
        if os.path.lexists(parent) and _is_link_or_reparse_point(parent):
            raise ValueError(f"Unsafe symlink boundary at {parent}")


def _advisory_metadata(root, path):
    """Only inspect small, local metadata files on the command hot path."""
    try:
        _safe(root, path)
        source = root / path
        if not stat.S_ISREG(source.lstat().st_mode) or _is_link_or_reparse_point(
            source
        ):
            return {}
        with source.open("rb") as stream:
            data = stream.read(262145)
        if len(data) <= 262144:
            info = json.loads(data)
            if isinstance(info, dict):
                return info
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _warn_outdated_skills(project_root):
    from datetime import date
    from maid_runner.__version__ import __version__

    if sys.stderr is None:
        return
    root = Path(project_root or ".")
    current = tuple(map(int, INSTRUCTION_PAYLOAD_VERSION.split(".")))
    older = {}

    def consider(tool, stamp):
        if not isinstance(stamp, str) or not re.fullmatch(
            r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]{1,6}", stamp
        ):
            return
        parts = tuple(map(int, stamp.split(".")))
        try:
            date(*parts[:3])
        except ValueError:
            return
        if parts < current:
            older[tool] = stamp

    record = _advisory_metadata(root, _RECORD)
    owners = record.get("owners")
    if (
        type(record.get("schema")) is not int
        or record["schema"] != 1
        or not isinstance(owners, list)
        or not all(isinstance(tool, str) and tool in _ROOTS for tool in owners)
        or owners != sorted(set(owners))
        or not isinstance(record.get("entries"), list)
    ):
        owners = []
    for tool in _ROOTS:
        if tool in owners:
            consider(tool, record.get("version"))
        metadata = _advisory_metadata(root, _manifest(tool)).get("metadata")
        if isinstance(metadata, dict):
            consider(tool, metadata.get("instruction_payload_version"))
    if older:
        installed = ", ".join(f"{tool} {stamp}" for tool, stamp in older.items())
        try:
            sys.stderr.write(
                f"Warning: outdated MAID skills ({installed}). MAID Runner {__version__} "
                f"includes {INSTRUCTION_PAYLOAD_VERSION}. Run 'maid init --check' from the project root.\n"
            )
        except (OSError, ValueError):
            # An unavailable diagnostic stream must not prevent dispatch.
            pass


def _state(root, path, directory=False):
    _safe(root, path)
    target = root / path
    try:
        info = target.lstat()
    except FileNotFoundError:
        return None, None
    if directory:
        if (
            not stat.S_ISDIR(info.st_mode)
            or _is_link_or_reparse_point(target)
            or set(target.iterdir()) != {target / "SKILL.md"}
        ):
            raise ValueError(f"Unsafe or extra entries in {path}")
        value = (_state(root, path / "SKILL.md"),)
    elif stat.S_ISLNK(info.st_mode):
        value = os.readlink(target).replace(os.sep, "/")
    elif stat.S_ISREG(info.st_mode) and not _is_link_or_reparse_point(target):
        value = target.read_bytes()
    else:
        raise ValueError(f"Expected managed file at {path}")
    return (info.st_dev, info.st_ino, info.st_mode), value


class _Transaction:
    """Preflight relative paths and retain originals until every change succeeds."""

    def __init__(self, root):
        self.root = root
        self.directories = set()
        self.before = {}
        self.changes = {}

    def read(self, path):
        if path not in self.before:
            self.before[path] = _state(self.root, path, path in self.directories)
        return self.before[path][1]

    def file(self, path):
        value = self.read(path)
        if isinstance(value, str):
            raise ValueError(f"Unexpected symlink at {path}")
        return value

    def put(self, path, value):
        if self.read(path) != value:
            self.changes[path] = value

    def verify(self, path):
        if self.before[path] != _state(self.root, path, path in self.directories):
            raise ValueError(f"{path} changed after preflight")

    def apply(self):
        if not self.changes:
            return
        stage = Path(tempfile.mkdtemp(prefix=".maid-install-", dir=self.root))
        retain = False
        try:
            prepared = {}
            for i, (path, value) in enumerate(self.changes.items()):
                if value is None:
                    continue
                temp = stage / f"new-{i}"
                if isinstance(value, str):
                    try:
                        temp.symlink_to(value, target_is_directory=True)
                    except OSError as exc:
                        if (
                            exc.errno in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS)
                            or getattr(exc, "winerror", None) == 1314
                        ):
                            raise _LinksUnavailable from exc
                        raise
                else:
                    temp.write_bytes(value)
                    if temp.read_bytes() != value:
                        raise OSError(f"Staging failed for {path}")
                    if self.before[path][0]:
                        temp.chmod(stat.S_IMODE(self.before[path][0][2]))
                prepared[path] = temp
            for path in self.before:
                self.verify(path)
            parents = []
            done = []
            published = {}
            try:
                for i, path in enumerate(self.changes):
                    self.verify(path)
                    for parent in reversed(path.parents):
                        if parent.parts and not os.path.lexists(self.root / parent):
                            with _anchor(self.root, parent) as (name, fd):
                                os.mkdir(name, dir_fd=fd)
                            parents.append(parent)
                    backup = None
                    with _anchor(self.root, path) as (name, fd):
                        if self.before[path][0]:
                            backup = stage / f"old-{i}"
                            os.replace(name, backup, src_dir_fd=fd)
                        done.append((path, backup))
                        if (
                            backup
                            and _state(
                                stage, Path(backup.name), path in self.directories
                            )
                            != self.before[path]
                        ):
                            raise ValueError(f"{path} changed during installation")
                        if path in prepared:
                            temp = prepared[path]
                            state = _state(stage, Path(temp.name))
                            _publish(temp, name, fd)
                            published[path] = state
                for path, state in published.items():
                    if _state(self.root, path) != state:
                        raise ValueError(f"{path} changed during installation")
            except BaseException:
                try:
                    for i, (path, backup) in reversed(list(enumerate(done))):
                        with _anchor(self.root, path) as (name, fd):
                            if path in published:
                                undone = stage / f"undo-{i}"
                                os.replace(name, undone, src_dir_fd=fd)
                                if _state(stage, Path(undone.name)) != published[path]:
                                    _publish(undone, name, fd)
                                    raise ValueError(f"Concurrent change at {path}")
                            if backup:
                                if path in self.directories:
                                    os.rename(backup, name, dst_dir_fd=fd)
                                else:
                                    _publish(backup, name, fd)
                    for parent in reversed(parents):
                        with _anchor(self.root, parent) as (name, fd):
                            os.rmdir(name, dir_fd=fd)
                except BaseException as error:
                    retain = True
                    (stage / "paths.json").write_bytes(
                        _json([str(p) for p in self.changes])
                    )
                    raise OSError(
                        f"Incomplete rollback. Recovery files retained at {stage}"
                    ) from error
                raise
        finally:
            if not retain:
                shutil.rmtree(stage)
        for path, value in self.changes.items():
            if value is None and path.parts[:2] in (_CLAUDE.parts, _SKILLS.parts):
                for parent in path.parents:
                    if len(parent.parts) < 3:
                        break
                    try:
                        with _anchor(self.root, parent) as (name, fd):
                            os.rmdir(name, dir_fd=fd)
                    except OSError:
                        break


@contextmanager
def _anchor(root, path):
    if os.name == "nt":
        with _locked_windows_parent_directories(root, root / path):
            yield root / path, None
        return
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(root, flags)
    try:
        for part in path.parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield path.name, fd
    finally:
        os.close(fd)


def _publish(source, name, fd):
    # Publish without replacing a file that appeared after preflight.
    if os.name == "nt":
        os.rename(source, name)
    else:
        os.link(source, name, dst_dir_fd=fd, follow_symlinks=False)


def _assets():
    files = {
        p.relative_to(_SHARED): p.read_bytes()
        for p in sorted(_SHARED.rglob("*"))
        if p.is_file()
    }
    if not files:
        raise ValueError(
            "Missing shared skill package. Run make sync-agent-payloads in a source checkout."
        )
    return files


def _layout(owners, copies=False):
    for rel, data in _assets().items():
        if rel.name == "openai.yaml":
            if "codex" in owners:
                yield _SKILLS / rel, "metadata", ["codex"], data
            continue
        yield _SKILLS / rel, "shared", sorted(owners), data
        if "claude" in owners:
            if copies:
                yield _CLAUDE / rel, "copy", ["claude"], data
            elif rel.name == "SKILL.md":
                yield _CLAUDE / rel.parent, "link", ["claude"], "../../" + (
                    _SKILLS / rel.parent
                ).as_posix()


def _load(tx, selected=None):
    raw = tx.file(_RECORD)
    installed = {}
    for tool in _ROOTS:
        # A surviving marker prevents destructive fallback if the selected
        # manifest lost its marker along with the central ownership file.
        try:
            data = tx.file(_manifest(tool))
        except (OSError, ValueError):
            if raw is None and selected is not None and tool not in selected:
                continue
            raise
        if data is not None:
            try:
                info = json.loads(data)
            except ValueError:
                if raw is not None:
                    raise
                continue
            if isinstance(info, dict) and "shared_skills" in info:
                installed[tool] = info
            elif raw is not None:
                raise ValueError(f"Unexpected legacy manifest for {tool}")
    if raw is None and not installed:
        return None
    if not raw or not installed:
        raise ValueError("Missing shared skill ownership or tool manifest")
    record = json.loads(raw)
    if (
        not isinstance(record, dict)
        or type(record.get("schema")) is not int
        or record["schema"] != 1
        or record.get("owners") != sorted(installed)
        or not isinstance(record.get("version"), str)
        or not re.fullmatch(
            r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]{1,6}", record["version"]
        )
        or tuple(map(int, record["version"].split(".")))
        > tuple(map(int, INSTRUCTION_PAYLOAD_VERSION.split(".")))
        or not isinstance(record.get("entries"), list)
    ):
        raise ValueError("Invalid shared skill ownership")
    for tool, info in installed.items():
        if record["version"] != INSTRUCTION_PAYLOAD_VERSION:
            metadata = info.get("metadata")
            if (
                not isinstance(metadata, dict)
                or metadata.get("instruction_payload_version") != record["version"]
            ):
                raise ValueError(f"Outdated {_RECORD} disagrees with {_manifest(tool)}")
        expected = json.loads((_PACKAGE / tool / "manifest.json").read_bytes())
        if (
            type(info["shared_skills"]) is not int
            or info["shared_skills"] != 1
            or any(
                info.get(section, {}).get("distributable", [])
                != expected.get(section, {}).get("distributable", [])
                for section in ("skills", "skill_agents", "agents", "commands", "root")
                if isinstance(info.get(section, {}), dict)
            )
            or any(
                not isinstance(info.get(section, {}), dict)
                for section in ("skills", "skill_agents", "agents", "commands", "root")
            )
        ):
            raise ValueError(f"Invalid shared tool manifest for {tool}")
    entries = record["entries"]
    if not all(isinstance(e, dict) and isinstance(e.get("path"), str) for e in entries):
        raise ValueError("Malformed shared entries")
    by_path = {e["path"]: e for e in entries}
    if len(by_path) != len(entries):
        raise ValueError("Duplicate shared skill entries")
    copies = any(e.get("role") == "copy" for e in entries)
    for path, role, owners, value in _layout(installed, copies):
        entry = by_path.pop(path.as_posix(), {})
        if entry.get("role") != role or entry.get("owners") != owners:
            raise ValueError(f"Wrong ownership at {path}")
        if role == "link":
            if entry.get("target") != value or tx.read(path) not in (value, None):
                raise ValueError(
                    f"Unexpected link at {path}. Restore the tracked relative link."
                )
        elif not isinstance(entry.get("sha256"), str) or not re.fullmatch(
            "[0-9a-f]{64}", entry["sha256"]
        ):
            raise ValueError(f"Missing digest at {path}")
        else:
            if record["version"] == INSTRUCTION_PAYLOAD_VERSION and entry[
                "sha256"
            ] != _digest(value):
                raise ValueError(f"Untrusted digest at {path}")
            tx.file(path)
    if by_path:
        raise ValueError("Unknown shared skill path")
    return record


def _release(tx, record, selected, removed, preserved, missing):
    remaining = sorted(set(record["owners"]) - selected)
    if record["owners"] == remaining:
        return
    # Previous releases have no authenticated shared-layout digest catalog.
    # Preserve files whose original content we cannot independently confirm.
    known = {
        p: data
        for p, _, _, data in _layout(
            record["owners"], any(e["role"] == "copy" for e in record["entries"])
        )
    }
    keep = []
    for entry in record["entries"]:
        owners = sorted(set(entry["owners"]) - selected)
        if owners:
            keep.append(dict(entry, owners=owners))
            continue
        label = entry["path"]
        path = Path(label)
        value = tx.read(path)
        if value is None:
            missing.append(label)
        elif isinstance(value, bytes) and (
            _digest(value) != entry["sha256"] or value != known[path]
        ):
            preserved.append(label)
        else:
            tx.put(path, None)
            removed.append(label)
    if remaining:
        tx.put(_RECORD, _json(dict(record, owners=remaining, entries=keep)))
    else:
        tx.put(_RECORD, None)
        removed.append(_RECORD.as_posix())


class _LinksUnavailable(Exception):
    pass


def _skill_name(data):
    """Only the YAML frontmatter name participates in discovery."""
    if not data or not data.startswith(b"---"):
        return None
    lines = data.decode("utf-8").splitlines()
    try:
        end = lines.index("---", 1)
    except ValueError:
        return None
    try:
        info = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError:
        return None
    return info.get("name") if isinstance(info, dict) else None


def _discover(tx, owned, *, copies=False):
    names = {path.parts[0] for path in _assets()}
    roots = [{"path": str(path)} for path in (_SKILLS, _CLAUDE, Path(".codex/skills"))]
    claude_root = roots[1]
    config = tx.file(Path(".agents/skills.json"))
    if config:
        info = json.loads(config)
        if not isinstance(info, dict) or not isinstance(info.get("entries"), list):
            raise ValueError("Invalid .agents/skills.json")
        # Antigravity always sees the canonical tree. Registering the Claude
        # root too is safe only for links or filters excluding every MAID copy.
        if copies:
            for item in info["entries"]:
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    raise ValueError("Invalid skill discovery entry")
                if item.get("enabled") is False or Path(item["path"]) != _CLAUDE:
                    continue
                visible = names.intersection(item.get("include_only", names))
                visible.difference_update(item.get("exclude", []))
                if visible:
                    raise ValueError(
                        f"Duplicate Claude copies visible via .agents/skills.json: {', '.join(sorted(visible))}"
                    )
        roots.extend(info["entries"])
    for item in roots:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError("Invalid skill discovery entry")
        if item.get("enabled") is False:
            continue
        base = Path(item["path"])
        if base.anchor or ".." in base.parts or item["path"].startswith("~"):
            raise ValueError(f"Cannot verify external skill location {base}")
        _safe(tx.root, base / "entry")
        folder = tx.root / base
        if not folder.is_dir():
            continue
        for child in folder.iterdir():
            relative = child.relative_to(tx.root)
            if relative in owned or relative / "SKILL.md" in owned:
                continue
            if _is_link_or_reparse_point(child):
                if not child.is_symlink():
                    raise ValueError(f"Cannot verify redirected skill {relative}")
                target = Path(os.path.abspath(child.parent / os.readlink(child)))
                if not target.is_relative_to(tx.root):
                    raise ValueError(f"Cannot verify external skill {relative}")
                relative = target.relative_to(tx.root)
                # A dangling alias may become visible when we install. Claude
                # alone sees the copy by default, even when Antigravity also
                # registers the Claude directory as a custom discovery root.
                if copies and relative.parent in (_CLAUDE, _SKILLS):
                    name = relative.name
                    expected = _CLAUDE if item is claude_root else _SKILLS
                    if (
                        relative.parent != expected
                        and name in names
                        and name in item.get("include_only", names)
                        and name not in item.get("exclude", [])
                    ):
                        raise ValueError(f"Duplicate skill {name} via {child.name}")
                if relative in owned or relative / "SKILL.md" in owned:
                    continue
                _safe(tx.root, relative / "SKILL.md")
                child = target
            if not child.is_dir():
                continue
            name = _skill_name(tx.file(relative / "SKILL.md"))
            if not isinstance(name, str):
                continue
            if "include_only" in item and name not in item["include_only"]:
                continue
            if name in item.get("exclude", []):
                continue
            if name in names:
                raise ValueError(f"Duplicate skill {name} in {relative}")


def _hook_present(tx, tool, path, key, commands):
    packaged = json.loads((_PACKAGE / tool / path.name).read_bytes())
    matcher = packaged[key]["PreToolUse"][0]["matcher"]
    data = json.loads(tx.file(path) or b"{}")
    spec = data.get(key) if isinstance(data, dict) else None
    entries = spec.get("PreToolUse") if isinstance(spec, dict) else None
    return isinstance(entries, list) and any(
        isinstance(entry, dict)
        and entry.get("matcher") == matcher
        and isinstance(entry.get("hooks"), list)
        and any(
            isinstance(h, dict)
            and h.get("type") == "command"
            and h.get("command") in commands
            for h in entry["hooks"]
        )
        for entry in entries
    )


def _issues(tx, record):
    hooks = {
        "claude": (
            ".claude/settings.json",
            "hooks",
            (
                "maid hook scope-check --stdin --format claude",
                '"$CLAUDE_PROJECT_DIR"/scripts/maid hook scope-check --stdin --format claude',
            ),
        ),
        "antigravity": (
            ".agents/hooks.json",
            "maid-scope-check",
            (
                "maid hook scope-check --stdin --format antigravity",
                "../scripts/maid hook scope-check --stdin --format antigravity",
            ),
        ),
    }
    for tool in record["owners"]:
        if tool in hooks:
            path, key, commands = hooks[tool]
            if not _hook_present(tx, tool, Path(path), key, commands):
                yield f"Damaged hook {path}"
    if "claude" in record["owners"]:
        for asset in (_PACKAGE / "claude/agents").glob("*.md"):
            path = Path(".claude/agents") / asset.name
            if tx.file(path) != asset.read_bytes():
                yield f"Damaged agent {path}"
    if record["version"] != INSTRUCTION_PAYLOAD_VERSION:
        yield f"Outdated {_RECORD}"
    for entry in record["entries"]:
        path = Path(entry["path"])
        data = tx.read(path)
        if data is None or (
            isinstance(data, bytes) and _digest(data) != entry["sha256"]
        ):
            yield f"Damaged skill {path}"


def _plan_skills(tx, owners, copies, owned):
    entries = []
    for path, role, users, value in _layout(owners, copies):
        if path not in owned and tx.read(path) is not None:
            raise ValueError(f"Unmanaged skill conflict at {path}")
        if (
            path not in owned
            and path.name == "SKILL.md"
            and (tx.root / path.parent).exists()
        ):
            raise ValueError(f"Occupied skill directory {path.parent}")
        entry = dict(path=path.as_posix(), role=role, owners=users)
        if role == "link":
            entry["target"] = value
        else:
            entry["sha256"] = _digest(value)
        entries.append(entry)
        tx.put(path, value)
    tx.put(
        _RECORD,
        _json(
            dict(
                schema=1,
                owners=sorted(owners),
                version=INSTRUCTION_PAYLOAD_VERSION,
                entries=entries,
            )
        ),
    )


def _legacy_inventory(tx, copies):
    """Authenticate old payloads independently of the editable local manifests."""
    from maid_runner.instruction_payload import instruction_payload_metadata

    released = json.loads((_PACKAGE / "legacy_skill_digests.json").read_bytes())
    owners = set()
    verified = set()
    for tool, folder in _ROOTS.items():
        label = _manifest(tool)
        raw = tx.file(label)
        source = _PACKAGE / tool
        expected = json.loads((source / "manifest.json").read_bytes())
        names = expected["skills"]["distributable"]
        if raw is None:
            for name in names:
                candidate = Path(folder) / "skills" / name
                _safe(tx.root, candidate)
                if os.path.lexists(tx.root / candidate):
                    raise ValueError(f"Missing {label} for {candidate}")
            continue
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise ValueError(f"Invalid {label}")
        metadata = manifest.pop("metadata", None)
        if manifest != expected or not isinstance(metadata, dict):
            raise ValueError(f"Unrecognized legacy manifest {label}")
        if metadata == instruction_payload_metadata():
            assets = {
                p.relative_to(source).as_posix(): _digest(p.read_bytes())
                for name in names
                for p in (source / "skills" / name).rglob("*")
                if p.is_file()
            }
        else:
            assets = (
                released.get(metadata.get("maid_runner_version"), {})
                .get(metadata.get("instruction_payload_version"), {})
                .get(tool)
            )
        if not assets:
            raise ValueError(f"Unknown payload version in {label}")
        owners.add(tool)
        for relative, digest in assets.items():
            path = Path(folder) / relative
            value = tx.file(path)
            if value is None or _digest(value) != digest:
                raise ValueError(f"Missing or edited legacy skill {path}")
            verified.add(path)
            if tool == "claude":
                # A link replaces this whole directory. Even an empty extra
                # subdirectory belongs to the user.
                tx.directories.add(path.parent)
                tx.read(path.parent)
                verified.add(path.parent)
        for asset in (source / "agents").glob("*.md"):
            path = Path(folder) / "agents" / asset.name
            if tx.file(path) != asset.read_bytes():
                raise ValueError(f"Missing or edited agent {path}")
    if not owners:
        raise ValueError("No legacy project skills found")
    problems = list(
        _issues(
            tx, dict(owners=owners, version=INSTRUCTION_PAYLOAD_VERSION, entries=[])
        )
    )
    if problems:
        raise ValueError(", ".join(problems))
    _discover(tx, verified, copies=copies and "claude" in owners)
    _plan_skills(tx, owners, copies, verified)
    for path in sorted(verified):
        if path.parts[:2] == (".codex", "skills"):
            tx.put(path, None)
    for tool in sorted(owners):
        manifest = json.loads(tx.file(_manifest(tool)))
        manifest.update(shared_skills=1, metadata=instruction_payload_metadata())
        tx.put(_manifest(tool), _json(manifest))
    return owners


def _migrate(root, dry_run, copies=False):
    tx = _Transaction(root)
    current = _load(tx)
    if current:
        problems = list(_issues(tx, current))
        if problems:
            raise ValueError(", ".join(problems))
        _discover(
            tx,
            {Path(e["path"]) for e in current["entries"]},
            copies=any(e["role"] == "copy" for e in current["entries"]),
        )
        print("Already using shared skills")
        return
    owners = _legacy_inventory(tx, copies)
    if dry_run:
        for path, value in tx.changes.items():
            action = (
                "remove"
                if value is None
                else (
                    "link"
                    if isinstance(value, str)
                    else "replace" if tx.read(path) is not None else "create"
                )
            )
            print(f"Would {action}: {path.as_posix()}")
        for path in (Path("AGENTS.md"), Path("CLAUDE.md"), *tx.before):
            if path not in tx.changes and os.path.lexists(root / path):
                print(f"Would keep: {path.as_posix()}")
        if "claude" in owners:
            print("If links are unavailable Claude will use managed copies.")
        return
    try:
        tx.apply()
    except _LinksUnavailable:
        return _migrate(root, False, True)
    print(
        "Migrated "
        + ", ".join(sorted(owners))
        + (" with managed Claude copies" if copies else " to shared skills")
    )
