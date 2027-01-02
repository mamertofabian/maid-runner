"""Bind immutable TypeScript impact graphs to an independently pinned tool."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import json
import platform
import re

from .contract_changes import _digest, _ERRORS
from ._tsconfig_paths import strip_jsonc_trivia
from ._js_ts_imports import collect_import_modules
from .ts_compiler_resolver import _impact_request
from .typescript_program import _node, _read_json
from .typescript_impact_snapshot import TypeScriptImpactSnapshot, _snapshot

# SHA256 of package/lib/typescript.js from the npm 5.9.3 distribution.
_TS = "3ae902c92cc44dace175c0e69e13a4b0899f6983c6121d76b9ab8dd5795e7675"
_LIBRARY = "c430d44666289dae81f30fa7b2edebf186ecc91a2d4c71266ea6ae76388792e1"
_INTEGRITY = "sha512-jl1vZzPDinLr9eUt3J/t7V6FgNEw9QjvBPdysz9KfQDD41fQrC2Y4vKQdiaUpFT4bXlb1RHhLpp8wtm6M5TgSw=="
_VERSION = "ts-impact-v1"


@dataclass(frozen=True)
class TypeScriptImpactResolution:
    snapshot_digest: str | None
    resolver_digest: str | None
    edges: tuple[tuple[str, str], ...]
    widening_reasons: tuple[str, ...]


def _check(ok):
    if not ok:
        raise ValueError("Incomplete TypeScript resolution")


def _bytes(path, limit):
    _check(path.resolve() == path and path.is_file() and path.stat().st_size <= limit)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _check(len(raw) <= limit)
    return raw


# Offline npm install of typescript@5.9.3 + vitest@4.1.7, Linux GNU.
# Only the following flat runner closure is trusted. Its two identities
# cover the canonical npm v3 lock rows and relative installed file hashes.
# Unknown toolchains widen, without running package code to inspect it.
_COMMON = tuple(
    """
@jridgewell/sourcemap-codec @oxc-project/types
@rolldown/pluginutils @standard-schema/spec @types/chai @types/deep-eql
@types/estree @vitest/expect @vitest/mocker @vitest/pretty-format @vitest/runner
@vitest/snapshot @vitest/spy @vitest/utils assertion-error chai convert-source-map
detect-libc es-module-lexer estree-walker expect-type fdir lightningcss
magic-string nanoid obug pathe picocolors picomatch
postcss rolldown siginfo source-map-js stackback std-env tinybench tinyexec
tinyglobby tinyrainbow vite vitest why-is-node-running
""".split()
)
# Each machine adds two native packages: name suffix, lock and install identity.
_MACHINES = {
    "x86_64": (
        "x64",
        "4b5b85e7fc6a989fc194a893059411106b4bb47eca6d2a57fdfbdd6a168a2d8a",
        "89a43cad673f49ec4ea39186104f1724f5dcee3d6d6a2998745278801d2f83cd",
    ),
    "aarch64": (
        "arm64",
        "cfeedea9d30c6793eb50a6a7049a640219bb315f01fae814a9987cf8dd07e41c",
        "a4f2182d8f727fed207f294f074aa21686581ce217f96e708c7f5200766006b1",
    ),
}


def _runner_closure() -> tuple[tuple[str, ...], str | None, str | None]:
    """Return the trusted package names, lock identity and install identity.

    An unknown machine has no identity, so nothing authenticates there. Its
    widened runs still watch the common packages.
    """
    arch, lock, install = _MACHINES.get(platform.machine(), (None, None, None))
    native = (
        (f"@rolldown/binding-linux-{arch}-gnu", f"lightningcss-linux-{arch}-gnu")
        if arch
        else ()
    )
    return _COMMON + native, lock, install


def _harness(root):
    names, _, identity = _runner_closure()
    modules = root / "node_modules"
    bin_dir = modules / ".bin"
    _check(bin_dir.resolve() == bin_dir and os.access(bin_dir / "vitest", os.X_OK))
    # npm prepends .bin to PATH. The Vitest shebang must still select
    # the same Node that performed the analysis.
    for candidate in (
        bin_dir / "node",
        bin_dir / "env",
        modules / "node_modules",
        modules / "node",
    ):
        _check(not os.path.lexists(candidate))
    for scope in {name.split("/")[0] for name in names if name.startswith("@")}:
        _check(not os.path.lexists(modules / scope / "node_modules"))
    _check(
        (modules / ".bin/vitest").resolve(strict=True) == modules / "vitest/vitest.mjs"
    )
    hashes = _runner_files(root, pinned=True)
    _check(
        hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        == identity
    )
    return identity


def _runner_files(root, *, pinned):
    """Hash the flat runner closure without executing an installed package."""
    modules = root / "node_modules"
    hashes = {}
    remaining = (80 if pinned else 192) << 20
    for tool in _runner_closure()[0]:
        base = modules / tool
        if not pinned and not os.path.lexists(base):
            continue
        _check(base.is_dir() and (not pinned or base.resolve() == base))
        canonical = base.resolve(strict=True)
        if not pinned:
            hashes[tool] = str(canonical)
        for path in canonical.rglob("*"):
            if pinned:
                _check(not path.is_symlink() and path.name != "node_modules")
            if not path.is_dir():
                _check(len(hashes) < (670 if pinned else 10000))
                data = _bytes(
                    path if pinned else path.resolve(strict=True),
                    min(32 << 20, remaining),
                )
                remaining -= len(data)
                name = (base / path.relative_to(canonical)).relative_to(root).as_posix()
                hashes[name] = hashlib.sha256(data).hexdigest()
    return hashes


def _verification_tools(root, widened):
    """Guard launchers and environment independently of graph reuse.

    Precise graphs already validate their pinned compiler and runner before
    release. A fallback must observe the same files even if tools are
    missing or unsupported. It cannot demand a working installation.
    """
    import shutil

    try:
        root = root.resolve()
        modules = root / "node_modules"
        paths = [modules / ".bin/vitest", modules / ".bin/node"]
        names = ["npx", "vitest"]
        runner = None
        if widened:
            names.append("node")
            paths.extend(
                modules / "typescript" / rel
                for rel in ("package.json", "lib/typescript.js", "lib/lib.es5.d.ts")
            )
            runner = _runner_files(root, pinned=False)
        paths.extend(Path(p) for name in names if (p := shutil.which(name)))
        inputs = []
        for path in paths:
            if not os.path.lexists(path):
                inputs.append((str(path), None))
                continue
            canonical = path.resolve(strict=True)
            data = _bytes(canonical, 256 << 20)
            inputs.append(
                (
                    str(path),
                    str(canonical),
                    canonical.stat().st_mode,
                    hashlib.sha256(data).hexdigest(),
                )
            )
        return _digest([inputs, runner, sorted(os.environ.items())])
    except _ERRORS:
        return None


def _tools(root, files):
    node = _node()
    _check(not node.is_relative_to(root))
    base = root / "node_modules/typescript"
    metadata = _bytes(base / "package.json", 1 << 20)
    _check(
        hashlib.sha256(metadata).hexdigest()
        == "822ef7ca6452205657b6288b066481ecf508bfbf43455d715cf7d3ec457561e6"
    )
    pkg = _read_json(metadata)
    _check(
        pkg.get("name") == "typescript"
        and pkg.get("version") == "5.9.3"
        and pkg.get("main") == "./lib/typescript.js"
    )
    compiler = _bytes(base / "lib/typescript.js", 16 << 20)
    _check(hashlib.sha256(compiler).hexdigest() == _TS)
    library = _bytes(base / "lib/lib.es5.d.ts", 1 << 20)
    _check(hashlib.sha256(library).hexdigest() == _LIBRARY)
    bridge = _bytes(Path(__file__).with_name("ts_compiler_resolver.cjs"), 1 << 20)
    tool = _digest(
        [
            _VERSION,
            (
                _harness(root)
                if "vitest"
                in _read_json(files["package.json"].encode())["devDependencies"]
                else None
            ),
            _TS,
            _LIBRARY,
            str(node),
            hashlib.sha256(_bytes(node, 256 << 20)).hexdigest(),
            hashlib.sha256(bridge).hexdigest(),
            hashlib.sha256(metadata).hexdigest(),
        ]
    )
    return node, compiler, library, bridge, tool


def _boundaries(root, snap, files, packages):
    runner = _runner_closure()[0]
    names = {"typescript", "vitest"}
    for name, text in files.items():
        if name.endswith("/package.json") or (
            name == "package.json" and "name" in _read_json(text.encode())
        ):
            pkg = _read_json(text.encode())
            _check(
                isinstance(pkg.get("name"), str)
                and re.fullmatch(r"(?:@[a-z0-9_-]+/)?[a-z0-9][a-z0-9_.-]*", pkg["name"])
            )
            _check(pkg["name"] not in {"typescript", *runner})
            names.add(pkg["name"])
    # Bare aliases can also resolve to installed packages. The historical
    # side uses only its lock. Check actual search locations for live inputs.
    for source in snap.source_paths:
        for spec in collect_import_modules(files[source], source):
            if spec.startswith(".") or spec == "vitest":
                continue
            _check(
                re.fullmatch(
                    r"(?:@[a-zA-Z0-9_.-]+/)?[a-zA-Z0-9_@-][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_@-][a-zA-Z0-9_.-]*)*",
                    spec,
                )
            )
            name = "/".join(spec.split("/")[: 2 if spec.startswith("@") else 1])
            _check(name not in {"typescript", *runner})
            names.add(name)
    for name, text in files.items():
        if (
            name == "package-lock.json"
            or name == "package.json"
            or name.endswith("/package.json")
        ):
            pkg = (
                packages[""]
                if name == "package-lock.json"
                else _read_json(text.encode())
            )
            for key in (
                "dependencies",
                "optionalDependencies",
                "peerDependencies",
                "devDependencies",
            ):
                deps = pkg.get(key, {})
                allowed = (
                    {"vitest", "typescript"}
                    if name in ("package.json", "package-lock.json")
                    and key == "devDependencies"
                    else set()
                )
                _check(
                    type(deps) is dict and not names.intersection(set(deps) - allowed)
                )
    for key, entry in packages.items():
        _check(type(entry) is dict and entry.get("link", False) is False)
        if key != "node_modules/vitest" and "vitest" in entry.get("bin", {}):
            raise ValueError("Ambiguous test launcher")
        if "node" in entry.get("bin", {}):
            raise ValueError("Ambiguous runtime")
        if "node_modules/" in key:
            _check(key.startswith("node_modules/"))
            _check(
                key.removeprefix("node_modules/")
                not in names - {"vitest", "typescript"}
            )
    if snap.commit is None:
        # Check only the live side for competing installation boundaries.
        # No package under a historical node_modules is ever consulted.
        for parent in {
            p
            for name in snap.source_paths
            for p in Path(name).parents
            if p != Path(".")
        }:
            candidate = root / parent / "node_modules"
            _check(not candidate.is_symlink() and not candidate.exists())
        for name in names - {"vitest", "typescript"}:
            for directory in (root, *root.parents):
                path = directory / "node_modules" / name
                _check(not os.path.lexists(path))


def _inputs(root, snap):
    _check(
        type(snap) is TypeScriptImpactSnapshot
        and snap.digest
        and not snap.widening_reasons
    )
    _check(_snapshot(root, snap.commit, snap.files) == snap and snap.source_paths)
    files = {}
    sources = set(snap.source_paths)
    for name, raw in snap.files:
        base = Path(name).name
        # npm shrinkwrap takes precedence over package-lock. Only one
        # root lock is supported, with no nested package installations.
        _check(
            base != "npm-shrinkwrap.json"
            and (base != "package-lock.json" or name == base)
        )
        if name in sources:
            _check(
                name.endswith(".ts")
                and not name.endswith((".svelte.ts", ".d.ts"))
                and not base.startswith(
                    ("vitest.config.", "vite.config.", "vitest.workspace.")
                )
            )
        elif base in {
            ".gitignore",
            ".gitattributes",
            ".editorconfig",
            "LICENSE",
            "README",
            "uv.lock",
        } or name.endswith((".txt", ".md", ".rst")):
            continue
        else:
            _check(name.endswith((".json", ".jsonc")))
        files[name] = raw.decode("utf-8")
    for path, text in files.items():
        if path.endswith((".json", ".jsonc")) and path != "package-lock.json":
            obj = _read_json(strip_jsonc_trivia(text).encode())
            if path.endswith("/package.json"):
                _check(
                    not {
                        "scripts",
                        "overrides",
                        "resolutions",
                        "workspaces",
                    }.intersection(obj)
                )
                for key in (
                    "dependencies",
                    "devDependencies",
                    "optionalDependencies",
                    "peerDependencies",
                ):
                    _check(not {"typescript", "vitest"}.intersection(obj.get(key, {})))
    package = _read_json(files["package.json"].encode())
    lock = _read_json(files["package-lock.json"].encode())
    _check(
        package["type"] == "module"
        and package["devDependencies"]["typescript"] == "5.9.3"
    )
    packages = lock["packages"]
    _boundaries(root, snap, files, packages)
    _check(lock.get("lockfileVersion") == 3)
    for declaration in (package, packages[""]):
        _check(
            isinstance(declaration, dict)
            and not {"overrides", "resolutions", "pnpm"}.intersection(declaration)
        )
        for section in ("dependencies", "optionalDependencies", "peerDependencies"):
            deps = declaration.get(section, {})
            _check(
                isinstance(deps, dict)
                and "typescript" not in deps
                and "vitest" not in deps
            )
    entry = packages["node_modules/typescript"]
    _check(
        packages[""]["devDependencies"]["typescript"] == "5.9.3"
        and entry["version"] == "5.9.3"
        and entry["integrity"] == _INTEGRITY
        and entry.get("name", "typescript") == "typescript"
        and entry.get("link", False) is False
        and entry.get("bin") == {"tsc": "bin/tsc", "tsserver": "bin/tsserver"}
        and entry["resolved"]
        == "https://registry.npmjs.org/typescript/-/typescript-5.9.3.tgz"
        and not any(k.endswith("/node_modules/typescript") for k in packages)
    )
    harness = package["devDependencies"].get("vitest")
    _check(harness == packages[""]["devDependencies"].get("vitest"))
    if harness is not None:
        _check(harness == "4.1.7")
        runner, identity, _ = _runner_closure()
        pinned = {
            "node_modules/" + name: packages["node_modules/" + name] for name in runner
        }
        _check(
            hashlib.sha256(json.dumps(pinned, sort_keys=True).encode()).hexdigest()
            == identity
        )
        for key in packages:
            if "/node_modules/" in key:
                _check(key.rsplit("/node_modules/", 1)[1] not in runner)
        for declaration in (package, packages[""]):
            for group in (
                "devDependencies",
                "dependencies",
                "peerDependencies",
                "optionalDependencies",
            ):
                for name, version in declaration.get(group, {}).items():
                    if name in runner:
                        _check(
                            group == "devDependencies"
                            and version == pinned["node_modules/" + name]["version"]
                        )
    return files


def _checked_edges(snap, edges):
    sources = set(snap.source_paths)
    _check(
        type(edges) is tuple
        and len(edges) <= 100000
        and all(
            type(edge) is tuple
            and len(edge) == 2
            and all(type(p) is str and p in sources for p in edge)
            for edge in edges
        )
    )
    _check(tuple(sorted(set(edges))) == edges)


def _analyze(root, snapshot, files, tools):
    node, compiler, library, bridge, tool = tools
    reply = _impact_request(node, compiler, library, bridge, files)
    _check(
        reply["covered"] == list(snapshot.source_paths) and reply["compiler"] == "5.9.3"
    )
    runtime = reply["runtime"]
    _check(re.fullmatch(r"(?:22|24|26)\.[0-9]+\.[0-9]+", runtime))
    edges = []
    rows = reply["imports"]
    _check(type(rows) is list and len(rows) == len(snapshot.source_paths))
    for name, row in zip(snapshot.source_paths, rows, strict=True):
        _check(type(row) is list)
        known = set()
        for pair in row:
            if pair == ["vitest", None]:
                _check(
                    name.endswith((".test.ts", ".spec.ts"))
                    and _read_json(files["package.json"].encode())[
                        "devDependencies"
                    ].get("vitest")
                    == "4.1.7"
                )
                known.add("vitest")
                continue
            _check(
                type(pair) is list
                and len(pair) == 2
                and all(type(v) is str and v for v in pair)
            )
            specifier, provider = pair
            known.add(specifier)
            edges.append((provider, name))
        # Only certify a graph when every compiler specifier also underwent
        # the independent package-shadow checks (including fallback parsing).
        _check(collect_import_modules(files[name], name) == known)
    _check(len(edges) <= 100000)
    ordered = tuple(sorted(set(edges)))
    _checked_edges(snapshot, ordered)
    _check(_tools(root, files)[-1] == tool)
    return TypeScriptImpactResolution(
        snapshot.digest,
        runtime + ":" + _digest([tool, runtime, snapshot.digest, ordered]),
        ordered,
        (),
    )


def resolve_typescript_impact_imports(
    project_root: Path, snapshot: TypeScriptImpactSnapshot
) -> TypeScriptImpactResolution:
    """Return direct reverse edges or explicit uncertainty, never a partial graph."""
    reason = "incomplete-typescript-inventory"
    try:
        root = project_root.resolve(strict=True)
        files = _inputs(root, snapshot)
        reason = "unavailable-typescript-toolchain"
        tools = _tools(root, files)
        reason = "incomplete-typescript-resolution"
        return _analyze(root, snapshot, files, tools)
    except (*_ERRORS, AttributeError, IndexError):
        return TypeScriptImpactResolution(
            getattr(snapshot, "digest", None), None, (), (reason,)
        )
