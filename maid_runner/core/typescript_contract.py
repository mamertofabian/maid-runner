"""Bind a TypeScript declaration without probing tools or reading project files."""

import re
from pathlib import PurePosixPath, PureWindowsPath

from ._file_discovery import is_test_file
from .semantic_expressions import PreparedSemanticContract
from .transition_contract import PreparedTransition
from .types import ArtifactSpec


def _check_svelte_boundary(file_path: str) -> None:
    """Reject conventional framework identities before selecting any runtime."""
    path = PurePosixPath(file_path)
    name = path.name.lower()
    if name.endswith((".svelte.ts", ".svelte.js", ".svelte")):
        raise ValueError("Svelte component and state module contracts are unsupported")
    if not name.endswith(".ts"):
        return
    parts = path.parts
    if (
        ".svelte-kit" in parts
        or name == "$types.ts"
        or parts[0] in {"$lib", "$app", "$env"}
        or path.as_posix().startswith(("virtual:", "/@id/"))
        or re.search(r"\.svelte(?:\.[tj]s)?[?#]", file_path)
    ):
        raise ValueError(
            "Expected a physical TypeScript source, not a virtual or generated SvelteKit target"
        )
    for index, part in enumerate(parts[:-1]):
        if part != "src":
            continue
        relative = parts[index + 1 :]
        if (
            relative in {("hooks.ts",), ("hooks.server.ts",), ("hooks.client.ts",)}
            or (
                len(relative) == 2
                and relative[0] in {"hooks", "hooks.server", "hooks.client"}
                and relative[1] == "index.ts"
            )
            or name.endswith(".remote.ts")
            or (
                relative[0] == "routes"
                and re.fullmatch(
                    r"\+(?:(?:page|layout)(?:@[^/]*)?(?:\.server)?|server)\.ts", name
                )
            )
        ):
            raise ValueError("SvelteKit entry points are unsupported semantic targets")


def _validate_leaf(file_path: str, artifact: ArtifactSpec) -> None:
    """Accept only unambiguous production leaves and native scalar declarations."""
    if not isinstance(file_path, str) or "\\" in file_path or "\0" in file_path:
        raise ValueError("Invalid TypeScript target path")
    _check_svelte_boundary(file_path)
    path = PurePosixPath(file_path)
    if (
        path.is_absolute()
        or PureWindowsPath(file_path).drive
        or ".." in path.parts
        or not file_path.endswith(".ts")
        or path.suffix != ".ts"
        or path.name.lower().endswith(".d.ts")
        or is_test_file(file_path)
        or artifact.returns not in ("number", "boolean")
    ):
        raise ValueError("Expected a production TypeScript scalar function")


def prepare_typescript_contract(
    file_path: str, artifact: ArtifactSpec
) -> PreparedSemanticContract:
    _validate_leaf(file_path, artifact)
    return PreparedSemanticContract(artifact)


def prepare_typescript_transition(
    file_path: str, artifact: ArtifactSpec
) -> PreparedTransition:
    """Bind a native state parameter without starting a compiler."""
    _validate_leaf(file_path, artifact)
    return PreparedTransition(artifact)
