"""Compare a trusted, preinstalled uv environment to a local candidate wheel."""

from __future__ import annotations

import argparse
import base64
import configparser
from collections.abc import Sequence
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import zlib
from urllib.parse import urlsplit, unquote_to_bytes
from zipfile import BadZipFile, ZipFile

_ROOT = Path(__file__).resolve().parents[1]
_PROFILES = {
    "base": [],
    "typescript": ["typescript"],
    "full": ["generated", "quality", "svelte", "typescript"],
}
_REQUIRED = {
    "maid_runner/schemas/manifest.v2.schema.json",
    "maid_runner/core/ts_semantic_compiler.cjs",
    "maid_runner/core/ts_semantic_worker.cjs",
    "maid_runner/core/ts_compiler_resolver.cjs",
}
_TARGET = "maid_runner.cli.commands._main:main"

# Use only the selected interpreter's metadata and import machinery.
_DISCOVER = """
from importlib import metadata, util
import json, sys, sysconfig
from pathlib import Path
# Ordinary -c prepends the working directory, whereas the real script
# prepends its own directory. Preserve the launcher's ordinary site state.
if not sys.flags.isolated:
    sys.path[0] = sysconfig.get_path("scripts")
d=metadata.distribution('maid-runner')
capabilities={
    'hypothesis': ('given','settings','seed'),
    'coverage': ('Coverage',),
    'watchdog': (),
    'tree_sitter': ('Parser','Language'),
    'tree_sitter_typescript': ('language_typescript','language_tsx'),
    'tree_sitter_svelte': ('language',),
}
available=[]
broken=[]
site=Path(sysconfig.get_path('purelib')).resolve()
for name,symbols in capabilities.items():
    if util.find_spec(name) is None:
        continue
    available.append(name)
    try:
        module=__import__(name)
        if not Path(module.__file__).resolve().is_relative_to(site) or not all(callable(getattr(module,key)) for key in symbols):
            broken.append(name)
    except Exception:
        broken.append(name)
print(json.dumps(dict(
 python='.'.join(map(str,sys.version_info[:3])),prefix=sys.prefix,
 executable=sys.executable,scripts=sysconfig.get_path('scripts'),
 site=sysconfig.get_path('purelib'),version=d.version,
 origin=util.find_spec('maid_runner').origin,
 cli=util.find_spec('maid_runner.cli.commands._main').origin,
 entries=[ep.value for ep in d.entry_points if ep.group=='console_scripts' and ep.name=='maid'],
 available=available,broken=broken,
 url=json.loads(d.read_text('direct_url.json') or '{}')
)))
"""


class _Mismatch(Exception):
    pass


def _require(condition, reason):
    if not condition:
        raise _Mismatch(reason)


def _run(args, cwd):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTHON", "VIRTUAL_ENV", "UV_"))
    }
    env["PATH"] = os.pathsep.join(
        entry
        for entry in os.get_exec_path()
        if entry and not Path(entry).resolve().is_relative_to(_ROOT)
    )
    proc = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, timeout=15, check=True
    )
    if len(proc.stdout) > 65536:
        raise ValueError("unexpected response")
    return proc.stdout.decode().strip()


def _members(base):
    return {
        p.relative_to(base).as_posix()
        for p in (base / "maid_runner").rglob("*")
        if p.is_file() and not (p.parent.name == "__pycache__" and p.suffix == ".pyc")
    }


def _checksum(data):
    return "sha256=" + base64.urlsafe_b64encode(
        hashlib.sha256(data).digest()
    ).decode().rstrip("=")


def _records(data):
    rows = {}
    for name, digest, size in csv.reader(io.StringIO(data), strict=True):
        if name in rows:
            raise ValueError("ambiguous record")
        rows[name] = (digest, size)
    return rows


def _inventory(archive):
    names = archive.namelist()
    if (
        not names
        or len(set(names)) != len(names)
        or any(
            PurePosixPath(n).is_absolute()
            or ".." in PurePosixPath(n).parts
            or "\\" in n
            for n in names
        )
    ):
        raise ValueError("invalid wheel")
    [entry] = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
    dist = PurePosixPath(entry).parent
    required = {
        str(dist / name) for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt")
    }
    if not required <= set(names) or any(
        PurePosixPath(n).parts[0] not in ("maid_runner", str(dist)) for n in names if n
    ):
        raise ValueError("missing or ambiguous wheel metadata")
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(archive.read(entry).decode())
    _require(
        config.get("console_scripts", "maid", fallback="") == _TARGET, "entry-point"
    )
    runtime = _members(_ROOT)
    packaged = {
        n for n in names if n.startswith("maid_runner/") and not n.endswith("/")
    }
    # Claude assets may only exist in the distribution staging tree.
    # Compare every candidate file present, and require exact installed contents.
    _require(
        runtime <= packaged
        and all(n.startswith("maid_runner/claude/") for n in packaged - runtime),
        "runtime-inventory",
    )
    _require((_REQUIRED | runtime) <= set(names), "missing-resource")
    _require(
        not any(
            set(PurePosixPath(n).parts) & {"tools", "tests", "node_modules"}
            for n in names
        ),
        "unexpected-package",
    )
    return entry, runtime | _REQUIRED


def _check(args):
    python = args.python.absolute()
    wheel = args.wheel.resolve(strict=True)
    with ZipFile(wheel) as archive, tempfile.TemporaryDirectory() as tmp:
        entry, runtime = _inventory(archive)
        info = json.loads(_run([python, "-I", "-c", _DISCOVER], tmp))
        prefix = Path(info["prefix"]).resolve()
        site = Path(info["site"]).resolve()
        launcher = Path(info["scripts"]) / "maid"
        _require(
            Path(info["executable"]) == python
            and launcher.parent == python.parent
            and site.is_relative_to(prefix)
            and launcher.resolve().is_relative_to(prefix),
            "interpreter",
        )
        _require(
            Path(info["origin"]).resolve() == site / "maid_runner/__init__.py"
            and info["entries"] == [_TARGET],
            "package-origin",
        )
        # The launcher uses regular startup. A .pth can change its import
        # order even when the isolated interpreter sees the right wheel.
        regular = json.loads(_run([python, "-c", _DISCOVER], tmp))
        _require(
            regular == info
            and Path(regular["cli"]).resolve()
            == site / "maid_runner/cli/commands/_main.py",
            "launcher-origin",
        )
        _require(
            _members(site)
            == {
                n
                for n in archive.namelist()
                if n.startswith("maid_runner/") and not n.endswith("/")
            },
            "installed-inventory",
        )
        dist = PurePosixPath(entry).parent
        record = str(dist / "RECORD")
        wheel_rows = _records(archive.read(record).decode())
        installed_rows = _records((site / record).read_text())
        if set(wheel_rows) != {
            n for n in archive.namelist() if not n.endswith("/")
        } or wheel_rows[record] != ("", ""):
            raise ValueError("invalid wheel inventory")
        for name in archive.namelist():
            if name.endswith("/") or name == str(dist / "RECORD"):
                continue
            expected = archive.read(name)
            path = site / name
            _require(
                path.resolve() == path
                and path.is_file()
                and path.read_bytes() == expected,
                "installed-bytes",
            )
            expected_row = (_checksum(expected), str(len(expected)))
            if wheel_rows[name] != expected_row:
                raise ValueError("invalid wheel record")
            _require(installed_rows.get(name) == expected_row, "installed-record")
            if name in runtime:
                _require((_ROOT / name).read_bytes() == expected, "candidate-bytes")
        if not isinstance(info["url"], dict) or not isinstance(
            info["url"].get("archive_info", {}), dict
        ):
            raise ValueError("invalid distribution metadata")
        raw_url = info["url"].get("url", "")
        origin = urlsplit(raw_url)
        _require(
            origin.scheme == "file"
            and not origin.netloc
            and "?" not in raw_url
            and "#" not in raw_url
            and unquote_to_bytes(origin.path) == os.fsencode(wheel)
            and "archive_info" in info["url"],
            "wheel-origin",
        )
        # uv quotes the interpreter in a three-line shell/Python launcher
        # if the direct shebang would contain spaces or exceed the OS limit.
        script = launcher.read_bytes()
        lines = script.decode().splitlines()
        allowed = (python, python.parent / "python")
        if lines[0] == "#!/bin/sh":
            quoted = [str(p).replace("'", "'\"'\"'") for p in allowed]
            matches = any(
                lines[1:3] == ["'" * 3 + "exec' '" + p + '\' "$0" "$@"', "' " + "'" * 3]
                for p in quoted
            )
        else:
            matches = lines[0] in ("#!" + str(p) for p in allowed)
        _require(matches, "launcher-interpreter")
        entries = [
            v for k, v in installed_rows.items() if (site / k).resolve() == launcher
        ]
        _require(entries == [(_checksum(script), str(len(script)))], "launcher-bytes")
        _require(
            _run([launcher, "--version"], tmp) == "maid " + info["version"],
            "launcher-version",
        )
        available = set(info["available"])
        expected = set()
        if args.profile != "base":
            expected.update(("tree_sitter", "tree_sitter_typescript"))
        if args.profile == "full":
            expected.update(("tree_sitter_svelte", "hypothesis", "coverage"))
        _require(available == expected and not info["broken"], "extras")
        return dict(
            version=info["version"],
            python=info["python"],
            resources=sorted(_REQUIRED),
            extras=_PROFILES[args.profile],
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Inspect a regular local wheel installation. Never install or execute a project."""
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--profile", choices=_PROFILES, required=True)
    data = {}
    try:
        args = parser.parse_args(argv)
        data["profile"] = args.profile
        data.update(_check(args))
        code, reason = 0, None
    except _Mismatch as exc:
        code, reason = 1, str(exc)
    except SystemExit as exc:
        if not exc.code:
            return 0
        code, reason = 2, "invalid-arguments"
    except (
        OSError,
        ValueError,
        RuntimeError,
        BadZipFile,
        zlib.error,
        EOFError,
        KeyError,
        TypeError,
        IndexError,
        configparser.Error,
        csv.Error,
        subprocess.SubprocessError,
    ):
        code, reason = 2, "unavailable-provenance"
    print(json.dumps(dict(data, success=code == 0, diagnostic=reason), sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
