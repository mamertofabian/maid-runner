import json
import os
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parents[2] / "maid_runner"
_ROOTS = {"claude": ".claude", "codex": ".codex", "antigravity": ".agents"}
_RECORD = Path(".maid/installation.json")
_BODY = Path(".agents/skills/maid-planner/SKILL.md")


def _write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


def _read(path):
    return json.loads(path.read_text())


def _snapshot(root):
    return {
        str(p.relative_to(root)): (
            os.readlink(p)
            if p.is_symlink()
            else p.read_bytes() if p.is_file() else None
        )
        for p in root.rglob("*")
    }
