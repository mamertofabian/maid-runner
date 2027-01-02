"""Resolve an isolated NodeNext leaf against the project's own compiler."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from ._test_command_execution import _descendant_ownership_supported, _run_test_command
from .semantic_contract import semantic_contract_digest
from .semantic_expressions import PreparedSemanticContract
from .transition_contract import PreparedTransition
from .typescript_contract import (
    prepare_typescript_contract,
    prepare_typescript_transition,
)

_COMPILER = Path(__file__).with_name("ts_semantic_compiler.cjs")
_LIB = Path("node_modules/typescript/lib")
# Search paths such as NODE_PATH are removed by _launch. They cannot supply
# the compiler, which must resolve to the captured project installation.
# LD_LIBRARY_PATH is removed too and does not block: setup-python exports it.
_REJECTED_ENV = (
    "NODE_OPTIONS",
    "NODE_COMPILE_CACHE",
    "NODE_EXTRA_CA_CERTS",
    "LD_PRELOAD",
)
_OPTIONS = {
    "target",
    "module",
    "moduleResolution",
    "strict",
    "types",
    "skipLibCheck",
    "noImplicitAny",
    "noImplicitReturns",
    "libReplacement",
}


@dataclass(frozen=True)
class TypeScriptProgram:
    file_path: str
    export_name: str
    source_digest: str
    emitted_js: bytes
    emit_digest: str
    runtime_path: str
    runtime_version: str
    compiler_version: str
    input_digests: tuple[tuple[str, str], ...]
    execution_digest: str
    parameter_types: tuple[str, ...]
    return_type: str


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate protocol key")
    return data


def _nonfinite(_):
    raise ValueError("Invalid numeric constant")


def _read_json(raw):
    try:
        result = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_nonfinite
        )
    except (ValueError, RecursionError):
        raise ValueError("Invalid TypeScript metadata") from None
    if type(result) is not dict:
        raise ValueError("Expected a metadata object")
    return result


def _deadline(timeout, limit):
    if (
        type(timeout) not in (int, float)
        or not 0 < timeout <= 30
        or type(limit) is not int
        or not 0 < limit <= 65536
    ):
        raise ValueError("Invalid TypeScript budget")
    return time.monotonic() + timeout


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise OSError("typescript-timeout")
    return left


def _node():
    binary = shutil.which("node")
    if (
        not binary
        or not _descendant_ownership_supported()
        or any(os.environ.get(k) for k in _REJECTED_ENV)
    ):
        raise RuntimeError("unsupported-node-environment")
    return Path(binary).resolve(strict=True)


def _snapshot(root, path, node):
    """Derive the input set locally. Never follow paths supplied by a report."""
    inputs = {}

    def read(rel, optional=False):
        key = rel.as_posix()
        full = root / rel
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or full.resolve() != full
            or full.is_symlink()
        ):
            raise RuntimeError("unsupported-linked-input")
        if optional and not full.exists():
            inputs[key] = "absent"
            return None
        if (
            not full.is_file()
            or full.stat().st_nlink != 1
            or full.stat().st_size > 16 * 1024 * 1024
        ):
            raise RuntimeError("unsupported-program-input")
        raw = full.read_bytes()
        inputs[key] = _sha(raw)
        return raw

    source = Path(path)
    raw = read(source)
    if len(raw) > 65536 or raw.startswith(b"\xef\xbb\xbf"):
        raise RuntimeError("unsupported-source")
    raw.decode("utf-8")
    for ext in (".js", ".mjs", ".cjs", ".jsx", ".d.ts"):
        if read(source.with_suffix(ext), True) is not None:
            raise RuntimeError("shadowed-source")
    for parent in source.parents:
        if parent == Path("."):
            break
        for name in ("tsconfig.json", "package.json"):
            if read(parent / name, True) is not None:
                raise RuntimeError("ambiguous-package")
    package_bytes = read(Path("package.json"))
    # Node's package reader can bypass escaped property names, even when
    # ordinary JSON parsers agree. Require literal metadata in this profile.
    if b"\\u" in package_bytes:
        raise RuntimeError("ambiguous-package-encoding")
    package = _read_json(package_bytes)
    if package.get("type") != "module" or {
        "imports",
        "exports",
        "workspaces",
    }.intersection(package):
        raise RuntimeError("unsupported-package")

    config = Path("tsconfig.json")
    options = {}
    for level in range(8):
        data = _read_json(read(config))
        if (
            set(data) - {"files", "compilerOptions", "extends"}
            or (level == 0 and data.get("files") != [path])
            or (level and "files" in data)
        ):
            raise RuntimeError("unsupported-project")
        settings = data.get("compilerOptions", {})
        if type(settings) is not dict or set(settings) - _OPTIONS:
            raise RuntimeError("unsupported-compiler-options")
        options = {**settings, **options}
        if "extends" not in data:
            break
        parent = data["extends"]
        if not isinstance(parent, str) or not re.fullmatch(r"\./[\w.-]+\.json", parent):
            raise RuntimeError("unsupported-extends")
        config = Path(parent)
    else:
        raise RuntimeError("invalid-config-chain")
    if (
        options.get("module") != "NodeNext"
        or options.get("moduleResolution") != "NodeNext"
        or options.get("types") != []
        or options.get("target") not in ("ES2022", "ES2023", "ES2024", "ESNext")
        or options.get("strict") is not True
    ):
        raise RuntimeError("unsupported-nodenext-profile")
    # NodeNext can replace builtin declarations via ancestor node_modules.
    # Record negative lookups even for scoped packages outside the source root.
    for level, parent in enumerate((root, *root.parents)):
        for scope, prefix in (("@typescript", "lib-"), ("@types", "typescript__lib-")):
            folder = parent / "node_modules" / scope
            if folder.is_symlink() or (
                folder.exists()
                and (
                    folder.resolve() != folder
                    or not folder.is_dir()
                    or any(child.name.startswith(prefix) for child in folder.iterdir())
                )
            ):
                raise RuntimeError("unsupported-library-replacement")
            inputs[f"@lookup/{level}/{scope}/{prefix}*"] = "absent"
    for folder in ("lib", "bin"):
        if read(_LIB.parent / folder / "package.json", True) is not None:
            raise RuntimeError("nested-compiler-boundary")
    for entry in ("typescript.js", "tsc.js", "_tsc.js"):
        read(_LIB / entry)
    read(_LIB.parent / "bin" / "tsc")
    inputs["@path"] = _sha(os.fsencode(os.environ.get("PATH", "")))
    compiler = _read_json(read(_LIB.parent / "package.json"))
    if (
        compiler.get("name") != "typescript"
        or compiler.get("main") != "./lib/typescript.js"
        or compiler.get("type", "commonjs") != "commonjs"
        or "exports" in compiler
        or not isinstance(compiler.get("bin"), dict)
        or compiler["bin"].get("tsc") != "./bin/tsc"
    ):
        raise RuntimeError("unsupported-compiler-package")
    link = root / "node_modules/.bin/tsc"
    if link.is_symlink() or link.exists():
        if link.resolve() != root / _LIB.parent / "bin/tsc":
            raise RuntimeError("shadowed-compiler-cli")
        inputs["@bin/tsc"] = inputs["node_modules/typescript/bin/tsc"]
    else:
        inputs["@bin/tsc"] = "absent"
    for suffix in (".js", ".json", ".node"):
        if read(_LIB.parent.with_suffix(suffix), True) is not None:
            raise RuntimeError("shadowed-compiler-api")
    for lib in sorted((root / _LIB).glob("lib*.d.ts")):
        read(lib.relative_to(root))
    inputs["@node"] = _sha(node.read_bytes())
    inputs["@location"] = _sha(os.fsencode(node) + b"\0" + os.fsencode(root))
    for lib in sorted((node.parent.parent / "lib").glob("libnode.so*")):
        inputs["@node/" + lib.name] = _sha(lib.read_bytes())
    inputs["@bridge"] = _sha(_COMPILER.read_bytes())
    return tuple(sorted(inputs.items()))


def _identity(path, name, params, result, inputs, runtime, compiler, emit):
    payload = [
        "ts-nodenext-no-cache-v1",
        path,
        name,
        params,
        result,
        inputs,
        runtime,
        compiler,
        emit,
    ]
    return _sha(json.dumps(payload, separators=(",", ":")).encode())


def _launch(root, command, deadline, limit):
    result = _run_test_command(
        tuple(map(str, command)),
        cwd=root,
        timeout=_remaining(deadline),
        require_descendant_ownership=True,
        output_limit_bytes=limit,
        environment_removals=tuple(
            k for k in os.environ if k not in {"PATH", "LANG", "LC_ALL", "TZ"}
        ),
        environment_overrides={
            "NODE_DISABLE_COMPILE_CACHE": "1",
            "TZ": "UTC",
            "LANG": "C",
            "LC_ALL": "C",
        },
    )
    if result.exit_code in (-2, 42):
        raise RuntimeError("unsupported-typescript-profile")
    if result.exit_code or result.stdout or result.stderr:
        raise OSError("typescript-execution-failed")
    _remaining(deadline)


def _response(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Missing TypeScript response")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized TypeScript response")
    return _read_json(raw)


def _validate_output(out):
    if set(out) != {"source", "runtime", "compiler", "emitted"} or not all(
        isinstance(x, str) and x for x in out.values()
    ):
        raise ValueError("Invalid compiler response")
    if (
        not re.fullmatch("sha256:[a-f0-9]{64}", out["source"])
        or not re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", out["runtime"])
        or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", out["compiler"])
        or len(out["emitted"].encode()) > 131072
    ):
        raise ValueError("Malformed TypeScript compiler result")
    if not re.fullmatch(r"v(?:22|24|26)\.\d+\.\d+", out["runtime"]) or not re.fullmatch(
        r"5\.9\.\d+", out["compiler"]
    ):
        raise RuntimeError("unsupported-toolchain")


def resolve_typescript_program(
    project_root: Path,
    file_path: str,
    plan: PreparedSemanticContract,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TypeScriptProgram:
    """Compile and compare project emit without loading the exported function."""
    if not isinstance(plan, PreparedSemanticContract):
        raise ValueError("Expected scalar TypeScript plan")
    return _resolve(project_root, file_path, plan, timeout_seconds, output_limit_bytes)


def resolve_typescript_transition_program(
    project_root: Path,
    file_path: str,
    plan: PreparedTransition,
    timeout_seconds: float,
    output_limit_bytes: int,
) -> TypeScriptProgram:
    """Check the state alias before erasure and match the exact emitted module."""
    if not isinstance(plan, PreparedTransition):
        raise ValueError("Expected TypeScript transition plan")
    return _resolve(project_root, file_path, plan, timeout_seconds, output_limit_bytes)


def _resolve(project_root, file_path, plan, timeout_seconds, output_limit_bytes):
    deadline = _deadline(timeout_seconds, output_limit_bytes)
    art = plan.artifact
    mutable = isinstance(plan, PreparedTransition)
    bind = prepare_typescript_transition if mutable else prepare_typescript_contract
    if plan != bind(file_path, art) or Path(file_path).as_posix() != file_path:
        raise ValueError("Invalid TypeScript plan")
    root = project_root.resolve(strict=True)
    node = _node()
    inputs = _snapshot(root, file_path, node)
    args = [(a.name, a.type) for a in art.args]
    with tempfile.TemporaryDirectory(prefix="maid-ts-compile-") as tmp:
        req = Path(tmp) / "request"
        response = Path(tmp) / "response"
        request = dict(path=file_path, name=art.name, args=args, result=art.returns)
        if mutable:
            state = art.contract.state
            request["state"] = dict(
                parameter=state.parameter,
                fields=[(f.name, f.type) for f in state.fields],
            )
        req.write_text(json.dumps(request))
        _launch(root, (node, _COMPILER, req, response), deadline, output_limit_bytes)
        out = _response(response, 1024 * 1024)
        _validate_output(out)
        if out["source"] != dict(inputs)[file_path] or inputs != _snapshot(
            root, file_path, node
        ):
            raise OSError("typescript-input-drift")
        # The project's CLI may be a different installation or emit different
        # bytes from the API. Never execute its output or reuse project dist.
        dest = Path(tmp) / "native"
        _launch(
            root,
            (
                node,
                root / _LIB.parent / "bin/tsc",
                "--project",
                "tsconfig.json",
                "--outDir",
                dest,
            ),
            deadline,
            output_limit_bytes,
        )
        target = dest / Path(file_path).with_suffix(".js").name
        if (
            not target.is_file()
            or target.resolve() != target
            or target.stat().st_size > 131072
            or list(dest.iterdir()) != [target]
            or target.read_bytes() != out["emitted"].encode()
        ):
            raise RuntimeError("divergent-compiler-output")
    if (
        _node() != node
        or inputs != _snapshot(root, file_path, node)
        or out["source"] != dict(inputs)[file_path]
    ):
        raise OSError("typescript-input-drift")
    inputs = tuple(sorted((*inputs, ("@contract", semantic_contract_digest(art)))))
    js = out["emitted"].encode()
    params = tuple(str(a.type) for a in art.args)
    result = str(art.returns)
    digest = _identity(
        file_path,
        art.name,
        params,
        result,
        inputs,
        out["runtime"],
        out["compiler"],
        _sha(js),
    )
    _remaining(deadline)
    return TypeScriptProgram(
        file_path,
        art.name,
        out["source"],
        js,
        _sha(js),
        str(node),
        out["runtime"],
        out["compiler"],
        inputs,
        digest,
        params,
        result,
    )
