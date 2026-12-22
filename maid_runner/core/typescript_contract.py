"""Bind a TypeScript declaration without probing tools or reading project files."""

from pathlib import PurePosixPath, PureWindowsPath

from ._file_discovery import is_test_file
from .semantic_expressions import PreparedSemanticContract
from .types import ArtifactSpec


def prepare_typescript_contract(
    file_path: str, artifact: ArtifactSpec
) -> PreparedSemanticContract:
    """Accept only unambiguous production leaves and native scalar declarations."""
    if not isinstance(file_path, str) or "\\" in file_path or "\0" in file_path:
        raise ValueError("Invalid TypeScript target path")
    path = PurePosixPath(file_path)
    if (
        path.is_absolute()
        or PureWindowsPath(file_path).drive
        or ".." in path.parts
        or not file_path.endswith(".ts")
        or path.suffix != ".ts"
        or path.name.lower().endswith((".d.ts", ".svelte.ts"))
        or is_test_file(file_path)
        or artifact.returns not in ("number", "boolean")
    ):
        raise ValueError("Expected a production TypeScript scalar function")
    return PreparedSemanticContract(artifact)
