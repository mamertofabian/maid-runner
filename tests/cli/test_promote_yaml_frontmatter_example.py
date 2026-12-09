"""A literal Markdown example is valid manifest content throughout promotion."""

from pathlib import Path

import yaml

from maid_runner.cli.commands._main import build_parser
from maid_runner.cli.commands.manifest import cmd_manifest
from maid_runner.cli.commands.plan import cmd_plan_lock
from maid_runner.core.plan_lock import PlanLock, default_plan_lock_path


def test_promote_keeps_frontmatter_example_and_locked_red_evidence(
    tmp_path: Path,
) -> None:
    slug = "frontmatter-example"
    draft = tmp_path / f"manifests/drafts/{slug}.manifest.yaml"
    draft.parent.mkdir(parents=True)
    (tmp_path / "demo.py").write_text("def value():\n    return 0\n")
    (tmp_path / "test_demo.py").write_text(
        "from demo import value\n\ndef test_value():\n    assert value() == 1\n"
    )
    draft.write_text(
        "schema: '2'\ngoal: Preserve an embedded example\ntype: fix\n"
        "description: |\n  Example:\n    ---\n    status: draft\n    ---\n"
        "files:\n  scope:\n    - path: demo.py\n      reason: Implement value\n"
        "  read:\n    - test_demo.py\nvalidate:\n  - python -m pytest -q test_demo.py\n"
    )
    before = yaml.safe_load(draft.read_text())
    parser = build_parser()
    common = [str(draft), "--project-root", str(tmp_path)]
    assert cmd_plan_lock(parser.parse_args(["plan", "lock", *common])) == 0
    lock = default_plan_lock_path(tmp_path, slug)
    original = PlanLock.load(lock)
    assert original.red_evidence["red"]
    assert (
        cmd_manifest(
            parser.parse_args(
                [
                    "manifest",
                    "promote",
                    *common,
                    "--output-dir",
                    str(draft.parent.parent),
                ]
            )
        )
        == 0
    )
    target = draft.parent.parent / draft.name
    after = yaml.safe_load(target.read_text())
    assert not draft.exists()
    assert after["description"] == before["description"]
    assert after["files"] == before["files"] and after["validate"] == before["validate"]
    migrated = PlanLock.load(lock)
    assert migrated.manifest_path == target.relative_to(tmp_path).as_posix()
    assert migrated.red_evidence == original.red_evidence
