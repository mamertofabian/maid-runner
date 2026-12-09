"""Exercise targeted stash revision against real Git worktrees."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from maid_runner.cli.commands._main import build_parser
from maid_runner.cli.commands.plan import cmd_plan_revise
from tests.support.git_project_templates import (
    GitProjectTemplateFactory,
    clone_git_project_template,
)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def _project(root: Path, templates: GitProjectTemplateFactory) -> Path:
    clone_git_project_template(templates.get("stash-red-contract"), root)
    _git(root, "config", "user.name", "MAID Test")
    _git(root, "config", "user.email", "test@example.invalid")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    _git(root, "add", ".gitignore")
    _git(root, "commit", "-qm", "Ignore Python test caches")
    return root / "manifests/demo-task.manifest.yaml"


def _revise(root: Path, manifest: Path, *options: str) -> int:
    args = build_parser().parse_args(
        [
            "plan",
            "revise",
            str(manifest),
            "--project-root",
            str(root),
            "--stash-implementation",
            "--reason",
            "Strengthen demo behavior",
            *options,
        ]
    )
    return cmd_plan_revise(args)


@pytest.mark.parametrize("mixed", [False, True])
def test_revise_restores_tracked_file_in_ignored_directory(
    tmp_path: Path, git_project_template_factory: GitProjectTemplateFactory, mixed: bool
) -> None:
    manifest = _project(tmp_path, git_project_template_factory)
    (tmp_path / ".git/info/exclude").write_text("src/\nnew1.txt\n")
    (tmp_path / "new1.txt").write_text("ignored neighbor")
    # The sentinel must stay visible to tests during capture and after restoration.
    sentinel = tmp_path / "src/local-only"
    sentinel.write_bytes(b"private local data")
    source = tmp_path / "src/demo.py"
    source.write_text("def demo() -> int:\n    return 1\n")
    source.chmod(0o750)
    extra = tmp_path / "new[1].txt"
    if mixed:
        extra.write_bytes(b"generated\x00bytes")
        manifest.write_text(
            manifest.read_text().replace(
                "  read:",
                "  scope:\n    - path: new[1].txt\n      reason: Generated input\n  read:",
            )
        )
    (tmp_path / "tests/test_demo.py").write_text(
        "from pathlib import Path\nfrom src.demo import demo\n\n"
        "def test_demo_contract():\n"
        "    assert Path('src/local-only').read_bytes() == b'private local data'\n"
        "    assert Path('new1.txt').read_text() == 'ignored neighbor'\n"
        "    assert not Path('new[1].txt').exists()\n"
        "    assert demo() == 1, 'intentional missing demo behavior'\n"
    )
    before_index = _git(tmp_path, "write-tree")
    assert _revise(tmp_path, manifest) == 0
    record = json.loads((tmp_path / ".maid/plan-locks/demo-task.lock.json").read_text())
    assert record["revision"] == 2 and record["red_evidence"]["red"]
    assert (
        "AssertionError: intentional missing demo behavior"
        in record["red_evidence"]["commands"][0]["output_tail"]
    )
    assert source.read_text() == "def demo() -> int:\n    return 1\n"
    assert source.stat().st_mode & 0o777 == 0o750
    assert sentinel.read_bytes() == b"private local data"
    if mixed:
        assert extra.read_bytes() == b"generated\x00bytes"
    assert _git(tmp_path, "write-tree") == before_index
    assert _git(tmp_path, "stash", "list") == ""


@pytest.mark.parametrize(
    ("declare_parent", "ignore_leaf", "rename_link"),
    [
        (True, False, False),
        (False, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_revise_refuses_tracked_link_replaced_by_directory_before_stash(
    tmp_path: Path,
    git_project_template_factory: GitProjectTemplateFactory,
    capsys: pytest.CaptureFixture[str],
    declare_parent: bool,
    ignore_leaf: bool,
    rename_link: bool,
) -> None:
    manifest = _project(tmp_path, git_project_template_factory)
    link = tmp_path / "skills"
    link.symlink_to("src", target_is_directory=True)
    _git(tmp_path, "add", "skills")
    _git(tmp_path, "commit", "-qm", "Track the original directory link")
    if rename_link:
        _git(tmp_path, "mv", "skills", "old-link")
    else:
        link.unlink()
    link.mkdir()
    (link / "demo.py").symlink_to("../src/demo.py")
    manifest.write_text(
        manifest.read_text().replace(
            "  read:",
            "  scope:\n    - path: skills\n      reason: Replace link\n"
            "    - path: skills/demo.py\n      reason: Per-file link\n  read:",
        )
    )
    source = tmp_path / "src/demo.py"
    source.write_text("def demo() -> int:\n    return 1\n")
    if not declare_parent:
        manifest.write_text(
            manifest.read_text().replace(
                "    - path: skills\n      reason: Replace link\n", ""
            )
        )
    if ignore_leaf:
        (tmp_path / ".git/info/exclude").write_text("skills/demo.py\n")
    lock = tmp_path / ".maid/plan-locks/demo-task.lock.json"
    lock_bytes = lock.read_bytes()
    before = _git(tmp_path, "status", "--porcelain", "-uall")
    before_index = _git(tmp_path, "write-tree")
    assert _revise(tmp_path, manifest, "--allow-sibling-dirty") == 2
    err = capsys.readouterr().err
    assert "directory" in err.lower() and "skills" in err
    if rename_link:
        assert os.readlink(tmp_path / "old-link") == "src"
    assert link.is_dir() and not link.is_symlink()
    assert os.readlink(link / "demo.py") == "../src/demo.py"
    assert source.read_text() == "def demo() -> int:\n    return 1\n"
    assert lock.read_bytes() == lock_bytes
    assert _git(tmp_path, "status", "--porcelain", "-uall") == before
    assert _git(tmp_path, "write-tree") == before_index
    assert _git(tmp_path, "stash", "list") == ""
