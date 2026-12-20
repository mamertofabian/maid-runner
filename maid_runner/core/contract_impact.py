"""Conservative reverse reachability over two independent project inventories."""

from __future__ import annotations

import ast
import hashlib
import os
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from .contract_changes import (
    ContractComparison,
    ContractEndpoint,
    _ERRORS,
    _active,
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
                if _excluded_content_path(relative):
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
    owners = ()
    root = project_root.absolute()

    def full(reason):
        return ContractImpact(
            comparison,
            owners,
            (),
            (),
            _fallback_identity(root),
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
        if not comparison.changes:
            return ContractImpact(comparison, (), (), (), None, False, ())
        commit = comparison.baseline_commit
        old = _active(folder, _manifest_blobs(root, folder, commit))
        prior = _historical(root, commit, _source)
        sources = _sources(root)
        graph = defaultdict(set)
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
        if sources != _sources(root) or live != _manifest_blobs(root, folder):
            return full("graph-input-drift")
        digest = _digest(
            [
                "python-imports-v1",
                commit,
                comparison.current_digest,
                _identity(root, folder, sources),
                sorted((key, sorted(values)) for key, values in graph.items()),
            ]
        )
        return ContractImpact(
            comparison,
            tuple(sorted(selected)),
            tuple(reasons.values()),
            (),
            digest,
            False,
            (),
        )
    except (*_ERRORS, SyntaxError):
        return full("incomplete-dependency-graph")
