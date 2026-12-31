"""Regression for Windows file tracking (issue #168)."""

import subprocess
from pathlib import Path

from maid_runner.core._file_discovery import discover_source_files


def test_nested_paths_match_manifest_and_git(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("src/lib/generated.ts\n")
    lib = tmp_path / "src" / "lib"
    lib.mkdir(parents=True)
    (lib / "greet.ts").touch()
    (lib / "generated.ts").touch()

    assert discover_source_files(tmp_path, respect_gitignore=True) == [
        "src/lib/greet.ts"
    ]
