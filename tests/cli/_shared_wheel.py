"""Build a real distribution without reading generated files from the checkout."""

import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

_ROOT = Path(__file__).resolve().parents[2]


def _sources(root: Path) -> Path:
    for folder in (".claude", ".codex", "docs", "maid_runner"):
        shutil.copytree(
            _ROOT / folder,
            root / folder,
            ignore=shutil.ignore_patterns("__pycache__", "shared_skills"),
        )
    for name in (
        "scripts/sync_claude_files.py",
        "manifests/drafts/README.md",
        "pyproject.toml",
        "README.md",
        "LICENSE",
    ):
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy2(_ROOT / name, root / name)
    return root


def _sync(root: Path, *args: str, check: bool = True):
    return subprocess.run(
        [sys.executable, "scripts/sync_claude_files.py", *args],
        cwd=root,
        check=check,
        capture_output=True,
    )


def _wheel(root: Path) -> Path:
    _sync(root, "--require-shared")
    subprocess.run(
        ["uv", "build", "--wheel"], cwd=root, check=True, capture_output=True
    )
    site = root.parent / "site"
    with ZipFile(next((root / "dist").glob("*.whl"))) as wheel:
        wheel.extractall(site)
    return site
