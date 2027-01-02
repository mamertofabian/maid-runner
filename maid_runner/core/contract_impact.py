"""Conservative reverse reachability over two independent project inventories."""

from __future__ import annotations

import ast
import hashlib
import os
import re
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from .contract_changes import (
    ContractComparison,
    ContractEndpoint,
    _ERRORS,
    _active,
    _git,
    _endpoint_changes,
    _endpoints,
    _digest,
    _fail_read,
    _historical,
    _identity,
    _manifest_blobs,
    _materialize,
    _safe,
)
from ._dependency_index import (
    _imports_for_path,
    _module_for_path,
)
from .runtime_evidence import _excluded_content_path
from maid_runner.validators.registry import ValidatorRegistry
from maid_runner.validators.python import PythonValidator


@dataclass(frozen=True)
class ImpactReason:
    seed: ContractEndpoint
    owner: str
    nodes: tuple[str, ...]
    edge_kinds: tuple[str, ...]
    snapshots: tuple[str, ...]


@dataclass(frozen=True)
class ContractImpact:
    comparison: ContractComparison
    owners: tuple[str, ...]
    reasons: tuple[ImpactReason, ...]
    observed_calls: tuple[ImpactReason, ...]
    graph_digest: str | None
    full_scope: bool
    widening_reasons: tuple[str, ...]


def _source(name):
    if _excluded_content_path(Path(name)):
        return False
    if Path(name).name in {
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "tox.ini",
        "setup.cfg",
    }:
        raise ValueError("Unresolved pytest configuration")
    if name.endswith(".py") or Path(name).name == "pyproject.toml":
        return True
    # Only exclude known non-source inputs. Unknown languages must not look
    # like an empty dependency set.
    path = Path(name)
    if path.name in {
        ".gitignore",
        ".gitattributes",
        ".editorconfig",
        "LICENSE",
        "README",
        "uv.lock",
    } or path.suffix.lower() in {
        ".yaml",
        ".yml",
        ".json",
        ".toml",
        ".md",
        ".rst",
        ".txt",
        ".ini",
        ".cfg",
    }:
        return False
    raise ValueError("Unsupported dependency language")


def _local_serve_socket(relative, path):
    import stat

    return relative.as_posix() == ".maid/serve.sock" and stat.S_ISSOCK(
        path.lstat().st_mode
    )


def _fallback_identity(root):
    """Full selection still requires stable inputs, including Git-ignored sources."""
    try:
        files = []
        for parent, dirs, names in os.walk(root, onerror=_fail_read):
            here = Path(parent)
            dirs[:] = [
                d
                for d in dirs
                if not _excluded_content_path((here / d).relative_to(root))
            ]
            if any((here / d).is_symlink() for d in dirs):
                return None
            for name in names:
                path = here / name
                relative = path.relative_to(root)
                if _excluded_content_path(relative) or _local_serve_socket(
                    relative, path
                ):
                    continue
                if path.is_symlink() or not path.is_file():
                    return None
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                files.append((relative.as_posix(), digest.hexdigest()))
        return _digest(
            ["full-scope-v1", os.environ.get("PYTEST_PLUGINS"), sorted(files)]
        )
    except _ERRORS:
        return None


def _sources(root):
    blobs = {}
    size = 0
    for parent, dirs, names in os.walk(root, onerror=_fail_read):
        here = Path(parent)
        dirs[:] = [
            d for d in dirs if not _excluded_content_path((here / d).relative_to(root))
        ]
        if any((here / d).is_symlink() for d in dirs):
            raise ValueError("Linked directory")
        for name in names:
            path = here / name
            rel = path.relative_to(root).as_posix()
            if not _source(rel):
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unsafe source")
            size += path.stat().st_size
            if size > 128 * 1024 * 1024 or len(blobs) >= 10000:
                raise ValueError("Source limit")
            blobs[rel] = path.read_bytes()
    return blobs


def _uncertain(source, name):
    # A syntax-only warning signal, never a call graph or control-flow proof.
    dynamic = {
        "__import__",
        "__builtins__",
        "__globals__",
        "__dict__",
        "globals",
        "locals",
        "vars",
        "getattr",
        "pytest_plugins",
        "exec",
        "eval",
        "import_module",
        "exec_module",
        "run_module",
        "run_path",
    }
    depth = len(Path(name).parts)
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.level >= depth or any(a.name == "*" for a in node.names):
                return True
        elif isinstance(node, ast.Name) and node.id in dynamic:
            return True
        elif isinstance(node, ast.Attribute) and node.attr in dynamic:
            return True
    return False


def _imports(blobs):
    if len(blobs) > 10000:
        raise ValueError("Source limit")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _materialize(root, blobs)
        registry = ValidatorRegistry()
        registry.register(PythonValidator)
        modules = {}
        # A different source root can expose a nested module under a shorter
        # name. Do not guess which absolute import a runtime will choose.
        aliases = set()
        for name in sorted(blobs):
            module = _module_for_path(name, root, registry)
            if not module or module in modules:
                raise ValueError("Ambiguous module")
            modules[module] = name
            parts = module.split(".")
            aliases.update(".".join(parts[i:]) for i in range(1, len(parts)))
        for name, source in sorted(blobs.items()):
            if _uncertain(source, name):
                raise ValueError("Dynamic import")
            deps, unresolved, failed = _imports_for_path(name, root, registry)
            if unresolved or failed:
                raise ValueError("Collector incomplete")
            for dep in sorted(deps):
                parts = dep.split(".")
                if dep in aliases or parts[0] in aliases:
                    raise ValueError("Ambiguous import root")
                # An external module (including a standard-library loader) can
                # resolve project modules by name. Never import it to find out.
                if dep not in modules and dep != "__future__":
                    raise ValueError("Unresolved import")
                for i in range(1, len(parts) + 1):
                    path = modules.get(".".join(parts[:i]))
                    if path and path != name:
                        yield path, name


def _pytest_pins(command):
    """Narrow only for direct pytest commands with explicit, literal targets."""
    args = tuple(command)
    if args[:2] == ("uv", "run"):
        args = args[2:]
    if args[:2] in (("python", "-m"), ("python3", "-m")):
        args = args[2:]
    if not args or args[0] != "pytest":
        raise ValueError("Unsupported test command")
    targets = []
    for token in args[1:]:
        if token in (
            "-q",
            "-v",
            "-vv",
            "-s",
            "-x",
            "--quiet",
            "--verbose",
            "--no-header",
            "--disable-warnings",
        ):
            continue
        if token.startswith("-") or any(c in token for c in "*?$;|&"):
            raise ValueError("Unresolved test selector")
        targets.append(token.split("::", 1)[0])
    if not targets:
        raise ValueError("Implicit test discovery")
    return targets


def _python_snapshot(blobs):
    # Explicit configuration can change discovery, import roots or plugin
    # loading. Do not invoke pytest or execute configuration to resolve it.
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    sources = {}
    for name, content in blobs.items():
        if Path(name).name == "pyproject.toml":
            settings = tomllib.loads(content.decode()).get("tool", {})
            if not isinstance(settings, dict) or "pytest" in settings:
                raise ValueError("Unresolved pytest configuration")
        else:
            sources[name] = content
    return sources


def _edges(graph, side, manifests, blobs):
    def edge(src, dst, kind):
        graph[side, src].add((side, dst, kind))

    directories = defaultdict(set)
    for path in blobs:
        for parent in Path(path).parents:
            directories[parent.as_posix()].add(path)
            initializer = (parent / "__init__.py").as_posix()
            if initializer in blobs and initializer != path:
                edge(initializer, path, "package")

    def connect(name, owner, kind):
        # Expand against each side's inventory, never the live checkout
        # when considering historical pytest selectors.
        path = _safe(name) if name != "." else name
        files = (path,) if path in blobs else directories.get(path)
        if not files:
            raise ValueError("Dependency outside the source inventory")
        for child in files:
            edge(child, owner, kind)
            if kind == "test":
                for parent in Path(child).parents:
                    hook = (parent / "conftest.py").as_posix()
                    if hook in blobs:
                        edge(hook, owner, "pytest-collection")

    for provider, consumer in _imports(blobs):
        edge(provider, consumer, "import")
    for m in manifests:
        owner = m.source_path
        for f in m.all_file_specs:
            if f.status != "present":
                continue
            path = _safe(f.path)
            if path not in blobs:
                raise ValueError("Missing source")
            edge(path, owner, "owner")
            edge(owner, path, "provides")
        for name in m.files_read:
            connect(name, owner, "read")
        for command in m.validate_commands:
            for pin in _pytest_pins(command):
                connect(pin, owner, "test")


def _walk(graph, side, seed, owners, retired):
    # Breadth-first search with a single predecessor per node bounds cycles
    # and gives a deterministic shortest explanation even in a diamond.
    start = side, seed.file_path
    queue = deque([start])
    previous = {start: None}
    while queue:
        node = queue.popleft()
        version, path = node
        if version == "baseline" and path in retired:
            raise ValueError("Unresolved historical owner")
        if version == "current" and path in owners:
            labels = [path]
            kinds = []
            snapshots = []
            step = node
            while previous[step]:
                parent, kind = previous[step]
                labels.append(parent[1])
                snapshots.append(step[0])
                kinds.append(kind)
                step = parent
            yield ImpactReason(
                seed,
                path,
                tuple(reversed(labels)),
                tuple(reversed(kinds)),
                tuple(reversed(snapshots)),
            )
        for version, path, kind in sorted(graph.get(node, ())):
            nxt = version, path
            if nxt not in previous:
                previous[nxt] = node, kind
                queue.append(nxt)


def trace_contract_dependents(
    project_root: Path, manifest_dir: str, comparison: ContractComparison
) -> ContractImpact:
    """Return candidate owners only. No import edge establishes a runtime call."""
    return _trace(project_root, manifest_dir, comparison)


def _ts_edges(graph, root, side, manifests, snapshot, resolve):
    from .typescript_impact_owners import typescript_impact_owner_edges
    from .typescript_impact_resolution import resolve_typescript_impact_imports
    from .typescript_program import _read_json

    if (
        _read_json(dict(snapshot.files)["package.json"])["devDependencies"]["vitest"]
        != "4.1.7"
    ):
        raise ValueError("Unsupported test environment")
    links = typescript_impact_owner_edges(snapshot, manifests)
    for start, end, kind in links:
        graph[side, start].add((side, end, kind))
    resolution = (resolve or resolve_typescript_impact_imports)(root, snapshot)
    if (
        resolution.widening_reasons
        or not resolution.resolver_digest
        or resolution.snapshot_digest != snapshot.digest
    ):
        raise ValueError("Unresolved TypeScript graph")
    for provider, consumer in resolution.edges:
        graph[side, provider].add((side, consumer, "import"))
    return resolution


def _project_tools(root, files):
    """Check installed inputs without invoking Node or selecting an override."""
    from .typescript_impact_resolution import _tools

    # TS searches ancestor scopes for @typescript/lib-* packages even
    # with types: []. The isolated compiler uses the bundled library.
    for directory in (root, *root.parents):
        modules = directory / "node_modules"
        try:
            (modules / "@typescript").lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("Possible TypeScript library override")
        types = modules / "@types"
        if types.is_symlink() or (
            types.is_dir()
            and any(
                entry.name.startswith("typescript__lib-") for entry in types.iterdir()
            )
        ):
            raise ValueError("Possible ambient library declaration")
    return _tools(root, files)[-1]


def _check_ts_inputs(root, snapshot, result):
    from .typescript_impact_resolution import _checked_edges, _inputs

    _checked_edges(snapshot, result.edges)
    files = _inputs(root, snapshot)
    tool = _project_tools(root, files)
    runtime, _, digest = result.resolver_digest.partition(":")
    if not re.fullmatch(r"(?:22|24|26)\.[0-9]+\.[0-9]+", runtime) or digest != _digest(
        [tool, runtime, snapshot.digest, result.edges]
    ):
        raise ValueError("Stale resolution")


def _compiler_configs(snapshot):
    """Follow explicit references and inheritance, leaving application JSON alone."""
    from ._tsconfig_paths import strip_jsonc_trivia
    from .typescript_program import _read_json

    inventory = dict(snapshot.files)
    configs = {}
    pending = [n for n in inventory if Path(n).name == "tsconfig.json"]
    while pending:
        name = pending.pop()
        if name in configs:
            continue
        text = inventory[name].decode()
        if any(ch in text for ch in ("\u2028", "\u2029")):
            raise ValueError("Unknown config syntax")
        config = _read_json(strip_jsonc_trivia(text).encode())
        configs[name] = config

        def follow(target):
            if (
                not isinstance(target, str)
                or not target
                or "$" in target
                or "\\" in target
            ):
                raise ValueError("Invalid configuration reference")
            path = Path(os.path.normpath(Path(name).parent / target))
            if not target.endswith((".json", ".jsonc")):
                path = path / "tsconfig.json"
            pending.append(_safe(path.as_posix()))

        if "extends" in config:
            base = config["extends"]
            if (
                not isinstance(base, str)
                or not base.startswith(("./", "../"))
                or not base.endswith((".json", ".jsonc"))
            ):
                raise ValueError("Untracked config inheritance")
            follow(base)
        refs = config.get("references", [])
        if not isinstance(refs, list):
            raise ValueError("Invalid project references")
        for ref in refs:
            follow(ref["path"])
    return configs


def _resolution_inputs(snapshot):
    """Keep resolution signals separate from ordinary implementation edits."""
    import json
    from .typescript_program import _read_json

    configs = _compiler_configs(snapshot)
    signals = []
    executable_config = any(
        Path(path).name.startswith(
            ("vite.config.", "vitest.config.", "vitest.workspace.")
        )
        for path, _ in snapshot.files
    )
    if executable_config:
        # Even unchanged executable configuration can import changed files
        # or consume environment data. Do not run it to infer equivalence.
        raise ValueError("Unresolved executable configuration")
    for name, content in snapshot.files:
        path = Path(name)
        if path.name in {"README", "LICENSE", ".editorconfig"} or path.suffix == ".txt":
            continue
        if name.endswith(".ts") and not name.endswith(".d.ts"):
            # Existing TS modules keep their ordinary changed-file gates.
            # Only new or removed paths can shadow another candidate.
            content = b""
        elif name in configs or path.name in ("package.json", "package-lock.json"):
            parsed = configs[name] if name in configs else _read_json(content)
            content = json.dumps(parsed, separators=(",", ":")).encode()
        signals.append((name, content))
    return signals


def _static_specifiers(parser, text):
    # A syntax-only filter. An import call, directive or unknown loader
    # prevents the empty-graph shortcut regardless of reachability.
    raw = text.encode()
    tree = parser.parse(raw)
    if tree.root_node.has_error or re.search(
        r"@(?:vitest|jest)-environment|@jsx|///\s*<reference", text, re.I
    ):
        raise ValueError("Unclassified module lookup")
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        if node.type in (
            "import",
            "import_alias",
            "import_require_clause",
            "meta_property",
            "ambient_declaration",
        ):
            raise ValueError("Dynamic module syntax")
        if node.type == "identifier" and node.text in (
            b"require",
            b"eval",
            b"Function",
            b"globalThis",
            b"module",
        ):
            raise ValueError("Dynamic module access")
        if node.type in ("import_statement", "export_statement"):
            source = node.child_by_field_name("source")
            if source is not None:
                if source.type != "string" or b"\\" in source.text:
                    raise ValueError("Indirect module name")
                spec = source.text.decode()[1:-1]
                if spec == "vitest":
                    clauses = [
                        n for n in node.named_children if n.type == "import_clause"
                    ]
                    if node.type != "import_statement" or len(clauses) != 1:
                        raise ValueError("Unresolved harness import")
                    bindings = [
                        n for n in clauses[0].named_children if n.type != "comment"
                    ]
                    if len(bindings) != 1 or bindings[0].type != "named_imports":
                        raise ValueError("Unresolved harness namespace")
                    for member in bindings[0].named_children:
                        if member.type == "comment":
                            continue
                        symbol = member.child_by_field_name("name")
                        if symbol is None:
                            raise ValueError("Missing harness operation")
                        label = symbol.text
                        if symbol.type == "string":
                            label = label[1:-1]
                        if label not in (
                            b"it",
                            b"describe",
                            b"test",
                            b"expect",
                        ):
                            raise ValueError("Unresolved harness operation")
                yield spec
        pending.extend(node.named_children)


def _closed_imports(files, sources):
    """Without a compiler, certify only direct targets with no omitted lookup."""
    from .typescript_program import _read_json

    try:
        from tree_sitter import Language, Parser
        import tree_sitter_typescript
    except ImportError:
        raise ValueError("Unavailable TypeScript parser") from None
    parser = Parser(Language(tree_sitter_typescript.language_typescript()))

    ports = defaultdict(dict)
    package = _read_json(files["package.json"].encode())
    for name, text in files.items():
        if Path(name).name != "package.json":
            continue
        meta = _read_json(text.encode())
        if any(
            k in meta
            for k in (
                "imports",
                "browser",
                "main",
                "types",
                "typesVersions",
                "module",
                "typings",
            )
        ):
            raise ValueError("Open package lookup")
        exports = meta.get("exports", {})
        if not isinstance(exports, dict):
            raise ValueError("Unknown export strategy")
        for key, value in exports.items():
            if not re.fullmatch(r"\.(?:/[a-zA-Z0-9_-]+)*(?:/\*)?", key):
                raise ValueError("Ambiguous export key")
            if value is None:
                targets = ()
            elif isinstance(value, dict):
                if set(value) - {"import", "default", "require"} or (
                    "import" in value
                ) == ("default" in value):
                    raise ValueError("Ambiguous package conditions")
                targets = tuple(value.values())
            else:
                targets = (value,)
            for target in targets:
                if (
                    not isinstance(target, str)
                    or not target.startswith("./")
                    or not target.endswith(".ts")
                    or ".." in Path(target).parts
                    or (
                        "*" in target
                        and not (
                            key.endswith("/*")
                            and target.endswith("/*.ts")
                            and target.count("*") == 1
                        )
                    )
                ):
                    raise ValueError("Untracked export target")
                if _excluded_content_path(Path(target)):
                    raise ValueError("Excluded export target")
            ports[Path(name).parent][meta["name"] + key[1:]] = targets
    for name in sources:
        text = files[name]
        package_dir = next(
            base
            for base in Path(name).parents
            if (base / "package.json").as_posix() in files
        )
        exports = ports[package_dir]
        for spec in _static_specifiers(parser, text):
            if (
                spec == "vitest"
                and name.endswith((".test.ts", ".spec.ts"))
                and package["devDependencies"].get("vitest") == "4.1.7"
            ):
                continue
            if spec.startswith(("./", "../")) and spec.endswith((".ts", ".js")):
                parts = list(Path(name).parent.parts)
                for segment in Path(spec).parts:
                    if segment == ".." and parts:
                        parts.pop()
                    elif segment.startswith(".") or segment == "node_modules":
                        raise ValueError("Outside static resolution")
                    else:
                        parts.append(segment)
                if Path(*parts).with_suffix(".ts").as_posix() in sources:
                    continue
            # An alias may redirect a self-export only to another
            # inventoried path. Bound every substituted component even
            # when no alias currently shadows this import.
            if _excluded_content_path(Path(spec)) or not re.fullmatch(
                r"[a-zA-Z0-9_@-][a-zA-Z0-9_@.-]*(?:/[a-zA-Z0-9_@-][a-zA-Z0-9_@.-]*)*",
                spec,
            ):
                raise ValueError("Untracked bare import")
            # The bridge only permits whole trailing wildcards. Exact
            # keys mask them, including an explicitly blocked subpath.
            key = (
                spec
                if spec in exports
                else max(
                    (
                        p
                        for p in exports
                        if p.endswith("/*") and spec.startswith(p[:-1])
                    ),
                    key=len,
                    default=None,
                )
            )
            if not key or not exports[key]:
                raise ValueError("Untracked module target")
            suffix = "" if key == spec else spec[len(key) - 1 :]
            if not any(
                (package_dir / target[2:].replace("*", suffix)).as_posix() in sources
                for target in exports[key]
            ):
                raise ValueError("Missing export candidate")


def _check_empty_resolution(root, snapshot):
    """Reject open-ended searches before skipping compiler work on equal inputs."""
    from .typescript_impact_resolution import _inputs

    if not snapshot.source_paths:
        return
    # Reuse the snapshot-side package and live shadow checks even when
    # no contract changed. These checks never start the compiler.
    files = _inputs(root, snapshot)
    tool_digest = _project_tools(root, files)
    _closed_imports(files, set(snapshot.source_paths))
    configs = _compiler_configs(snapshot)
    if "tsconfig.json" not in configs:
        raise ValueError("No project configuration")
    for name, config in configs.items():
        options = config.get("compilerOptions", {})
        if not isinstance(options, dict) or not isinstance(
            options.get("paths", {}), dict
        ):
            raise ValueError("Incomplete resolution metadata")
        selectors = [options.get("baseUrl", ".")]
        for group in (
            config.get("include", []),
            config.get("files", []),
        ):
            if not isinstance(group, list):
                raise ValueError("Ambiguous compiler discovery")
            selectors.extend(group)
        # Whole-component path substitutions cannot synthesize
        # excluded directories from otherwise bounded components.
        direct = len(selectors)
        for key, values in options.get("paths", {}).items():
            if not isinstance(values, list):
                raise ValueError("Invalid path entries")
            selectors.extend(values)
            for pattern in (key, *values):
                if not isinstance(pattern, str) or (
                    "*" in pattern
                    and pattern != "*"
                    and not (pattern.endswith("/*") and pattern.count("*") == 1)
                ):
                    raise ValueError("Unbounded path substitution")
        allowed = {
            "paths",
            "baseUrl",
            "target",
            "module",
            "moduleResolution",
            "strict",
            "types",
            "noEmit",
            "skipLibCheck",
            "allowImportingTsExtensions",
            "esModuleInterop",
            "verbatimModuleSyntax",
            "composite",
        }
        if (
            set(options) - allowed
            or options.get("types", []) != []
            or set(config)
            - {"files", "include", "compilerOptions", "extends", "references"}
        ):
            raise ValueError("Untracked compiler configuration")
        for index, pattern in enumerate(selectors):
            if (
                not isinstance(pattern, str)
                or not pattern
                or "$" in pattern
                or Path(pattern).is_absolute()
                or _excluded_content_path(Path(pattern))
                or "\\" in pattern
                or any(
                    (part.startswith(".") and part != "..")
                    or part in ("node_modules", "venv", "__pycache__")
                    or ("*" in part and part not in ("*", "**", "*.ts"))
                    for part in Path(pattern).parts
                )
            ):
                raise ValueError("Untracked compiler lookup")
            if (
                index < direct
                and ".." in Path(os.path.normpath(Path(name).parent / pattern)).parts
            ):
                raise ValueError("Lookup outside project")

    # Validate each extended config, even after finding a leaf types
    # declaration. An inherited option can still redirect a source.
    roots = {n for n in configs if Path(n).name == "tsconfig.json"}
    for name, config in configs.items():
        for ref in config.get("references", []):
            path = Path(name).parent / ref["path"]
            if not ref["path"].endswith(".json"):
                path = path / "tsconfig.json"
            roots.add(os.path.normpath(path))
    for name in roots:
        leaf = configs[name]
        closed = bool(
            leaf.get("files") == [] and leaf.get("references") and "include" not in leaf
        )
        base = None
        paths = None
        for _ in range(16):
            current = configs[name]
            options = current.get("compilerOptions", {})
            if base is None and "baseUrl" in options:
                base = Path(name).parent / options["baseUrl"]
            if paths is None and "paths" in options:
                paths = (Path(name).parent, options["paths"])
            if current.get("compilerOptions", {}).get("types") == []:
                closed = True
            if "extends" not in current:
                break
            name = os.path.normpath(Path(name).parent / current["extends"])
        else:
            raise ValueError("Unbounded config inheritance")
        if not closed:
            raise ValueError("Unbound type lookup")
        if paths:
            # TS applies the effective baseUrl, or the declaring
            # directory when the consuming project has no baseUrl.
            path_root, aliases = paths
            for targets in aliases.values():
                for target in targets:
                    candidate = os.path.normpath((base or path_root) / target)
                    if ".." in Path(candidate).parts:
                        raise ValueError("Alias outside project")
    return tool_digest


def _covers_retargets(graph, past, now, old, new, owners, selected, retired):
    # A second independent config edit must not disappear merely because
    # the contract walk found at least one owner. Include bare imports even
    # if two aliases exchanged providers and the set of edges did not change.
    from ._js_ts_imports import collect_import_modules

    if _resolution_inputs(past) == _resolution_inputs(now):
        return True
    touched = {consumer for _, consumer in set(old.edges) ^ set(new.edges)}
    queue = deque()
    for side, snapshot in (("baseline", past), ("current", now)):
        files = dict(snapshot.files)
        for path in snapshot.source_paths:
            if path in touched or any(
                not spec.startswith(".") and spec != "vitest"
                for spec in collect_import_modules(files[path].decode(), path)
            ):
                queue.append((side, path))
    visited = set(queue)
    outside = set(owners) - selected
    while queue:
        node = queue.popleft()
        side, path = node
        if path in (retired if side == "baseline" else outside):
            return False
        for version, name, _ in graph.get(node, ()):
            other = (version, name)
            if other not in visited:
                visited.add(other)
                queue.append(other)
    return True


class _ImpactRun:
    """Hold at most one complete snapshot pair for a verification recheck."""

    def __init__(self):
        self.saved = None

    def clear(self):
        self.saved = None

    def retain(self, key, past, now, old, current):
        # Keep one complete pair. Bound raw inventory retention separately
        # from results (already bounded by two 8 MiB bridge replies and
        # the per-snapshot edge limit). Large trees use verified digests.
        if self.saved is not None:
            return
        size = sum(
            len(path.encode()) + len(raw)
            for snap in (past, now)
            for path, raw in snap.files
        )
        inventories = (past, now) if size <= 32 * 1024 * 1024 else None
        self.saved = (key, inventories, old, current)

    def match(self, root, key, past, now):
        previous, inventories, old, current = self.saved
        if (
            previous != key
            or old.snapshot_digest != past.digest
            or current.snapshot_digest != now.digest
        ):
            raise ValueError("Verification inputs changed")
        if inventories is not None:
            if inventories != (past, now):
                raise ValueError("Verification inputs changed")
            past, now = inventories
        prior, live = past, now
        # Re-establish live negative lookups and installed tools before
        # using the immutable results. The ordinary release check still
        # runs after a fresh ownership map and traversal.
        _check_ts_inputs(root, prior, old)
        _check_ts_inputs(root, live, current)

        def replay(project, snapshot):
            if root != project or (snapshot is not prior and snapshot is not live):
                raise ValueError("Unknown resolution input")
            return old if snapshot is prior else current

        return prior, live, replay


def _trace(project_root, manifest_dir, comparison, *, resolve=None, reuse=None):
    """Share traversal with passive, independently validated report reconstruction."""
    owners = ()
    root = project_root.absolute()

    def full(reason):
        # Do not pair the new worktree digest with owners enumerated before
        # the drift. If the active set cannot stabilize, block at handoff.
        try:
            folder = _safe(manifest_dir)
            blobs = _manifest_blobs(root, folder)
            selected = tuple(sorted(m.source_path for m in _active(folder, blobs)))
            fingerprint = _fallback_identity(root)
            if blobs != _manifest_blobs(root, folder):
                selected, fingerprint = (), None
        except _ERRORS:
            selected, fingerprint = (), None
        return ContractImpact(
            comparison,
            selected,
            (),
            (),
            fingerprint,
            True,
            tuple(sorted(set((*comparison.widening_reasons, reason)))),
        )

    try:
        root = project_root.resolve(strict=True)
        folder = _safe(manifest_dir)
        live = _manifest_blobs(root, folder)
        current = _active(folder, live)
        owners = tuple(sorted(m.source_path for m in current))
        if comparison.widening_reasons or not comparison.baseline_commit:
            return full("incomplete-comparison")
        if comparison.current_digest != _identity(root, folder, live):
            return full("stale-comparison")
        commit = comparison.baseline_commit
        if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit):
            return full("invalid-baseline")
        if (
            _git(root, "rev-parse", "--show-prefix").strip()
            or _git(root, "cat-file", "-t", commit).strip() != b"commit"
        ):
            return full("invalid-baseline")
        prior_manifests = _manifest_blobs(root, folder, commit)
        old = current if prior_manifests == live else _active(folder, prior_manifests)
        before = _endpoints(old)
        after = before if old is current else _endpoints(current)
        if tuple(_endpoint_changes(before, after)) != comparison.changes:
            return full("stale-comparison")
        native = any(
            e.file_path.lower().endswith(
                (
                    ".ts",
                    ".tsx",
                    ".mts",
                    ".cts",
                    ".svelte",
                    ".js",
                    ".mjs",
                    ".cjs",
                    ".jsx",
                )
            )
            for e in (*before.values(), *after.values())
        )
        graph = defaultdict(set)
        if native:
            from .typescript_impact_snapshot import read_typescript_impact_snapshot

            past = read_typescript_impact_snapshot(root, commit)
            now = read_typescript_impact_snapshot(root, None)
            if not past.digest or not now.digest:
                return full("incomplete-typescript-inventory")
            if not comparison.changes:
                old_tools = _check_empty_resolution(root, past)
                if _resolution_inputs(past) != _resolution_inputs(now):
                    return full("typescript-resolution-input-change")
                # The source snapshot excludes installed packages. Check
                # live tools and negative lookups after metadata comparison.
                if now != read_typescript_impact_snapshot(root, None):
                    return full("graph-input-drift")
                live_tools = _check_empty_resolution(root, now)
                if live != _manifest_blobs(root, folder):
                    return full("contract-input-drift")
                # No consumers to add. Still compare both input identities
                # when verify checks for drift after running ordinary tests.
                fingerprint = _digest(
                    [
                        "typescript-empty-v1",
                        past.digest,
                        now.digest,
                        old_tools,
                        live_tools,
                    ]
                )
                return ContractImpact(comparison, (), (), (), fingerprint, False, ())
            # A graph-only compiler mapping cannot authorize a test run
            # without a supported runner present on both sides.
            if reuse is not None:
                pair_key = (
                    root,
                    folder,
                    commit,
                    _identity(root, folder, prior_manifests),
                    comparison.current_digest,
                    _digest(sorted(os.environ.items())),
                )
                if reuse.saved is not None:
                    past, now, resolve = reuse.match(root, pair_key, past, now)
            resolved_old = _ts_edges(graph, root, "baseline", old, past, resolve)
            resolved_new = _ts_edges(graph, root, "current", current, now, resolve)
            prior = set(past.source_paths)
            sources = set(now.source_paths)
            for path in prior & sources:
                graph["baseline", path].add(("current", path, "continuation"))
                graph["current", path].add(("baseline", path, "continuation"))
        else:
            if not comparison.changes:
                if live != _manifest_blobs(root, folder):
                    return full("contract-input-drift")
                return ContractImpact(comparison, (), (), (), None, False, ())
            prior = _historical(root, commit, _source)
            sources = _sources(root)
            if os.environ.get("PYTEST_PLUGINS"):
                return full("unresolved-pytest-plugins")
            _edges(graph, "baseline", old, _python_snapshot(prior))
            _edges(graph, "current", current, _python_snapshot(sources))
        retired = set()
        for m in old:
            targets = [
                new.source_path
                for new in current
                if m.slug == new.slug or m.slug in new.supersedes
            ]
            if len(targets) != 1:
                retired.add(m.source_path)
            else:
                graph["baseline", m.source_path].add(
                    ("current", targets[0], "successor")
                )
        reasons = {}
        selected = set()
        for change in comparison.changes:
            # Contract presence and file presence are independent. The first
            # contract on an existing module must still reach deleted edges.
            for side, seed, inventory in (
                ("baseline", change.before or change.after, prior),
                ("current", change.after or change.before, sources),
            ):
                if seed is None or seed.file_path not in inventory:
                    continue
                for reason in _walk(graph, side, seed, owners, retired):
                    key = (reason.seed, reason.owner)
                    previous = reasons.get(key)
                    if previous is None or len(reason.nodes) < len(previous.nodes):
                        reasons[key] = reason
                    selected.add(reason.owner)
        if not selected:
            return full("unresolved-ownership")
        if native:
            if not _covers_retargets(
                graph, past, now, resolved_old, resolved_new, owners, selected, retired
            ):
                return full("typescript-resolution-input-change")
            if now != read_typescript_impact_snapshot(root, None):
                return full("graph-input-drift")
            _check_ts_inputs(root, past, resolved_old)
            _check_ts_inputs(root, now, resolved_new)
            identity = [
                "typescript-impact-v1",
                commit,
                _identity(root, folder, prior_manifests),
                comparison.current_digest,
                past.digest,
                now.digest,
                resolved_old.resolver_digest,
                resolved_new.resolver_digest,
            ]
        else:
            if sources != _sources(root):
                return full("graph-input-drift")
            identity = [
                "python-imports-v1",
                commit,
                comparison.current_digest,
                _identity(root, folder, sources),
            ]
        if live != _manifest_blobs(root, folder):
            return full("graph-input-drift")
        digest = _digest(
            [*identity, sorted((key, sorted(values)) for key, values in graph.items())]
        )
        if native and reuse is not None:
            reuse.retain(pair_key, past, now, resolved_old, resolved_new)
        return ContractImpact(
            comparison,
            tuple(sorted(selected)),
            tuple(reasons.values()),
            (),
            digest,
            False,
            (),
        )
    except (*_ERRORS, SyntaxError, AttributeError, IndexError):
        return full("incomplete-dependency-graph")
