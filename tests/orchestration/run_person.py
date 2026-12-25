"""A person who uses the actions on a run. The agent is scripted, ``maid`` a stand-in."""

from __future__ import annotations

import os
import time

import pytest

from tests.orchestration.agent_contract import FakeCli, ScriptedAgent
from tests.orchestration.run_harness import git, make_project

FAKE_MAID = """#!/bin/sh
echo "$@" >> "{log}"
if [ -e "{log}.fail" ]; then echo "the base is broken"; exit 1; fi
if [ -e "{log}.slow" ]; then sleep 60; fi
"""
CONFIG = """orchestration:
  maid: ["{maid}"]
  checks: ["true"]
  roles:
    default: {{agent: scripted, model: scripted-model}}
"""


class Person:
    """Uses the actions like the commands will, on one project."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        from maid_runner.orchestration.run_store import RunStore, find_run_root

        self.project = make_project(tmp_path, monkeypatch)
        self.maid_log = tmp_path / "maid.log"
        self.maid_fails = tmp_path / "maid.log.fail"
        maid = tmp_path / "maid"
        maid.write_text(FAKE_MAID.format(log=self.maid_log))
        maid.chmod(0o755)
        self.config = self.project / ".maidrc.yaml"
        self.config.write_text(CONFIG.format(maid=maid))
        git(self.project, "add", ".")
        git(self.project, "commit", "-q", "-m", "settings")
        self.cli = FakeCli(tmp_path, "scripted", monkeypatch)
        self.adapters = {"scripted": ScriptedAgent()}
        self.store = RunStore(find_run_root(self.project))
        self.id = ""

    def begin(self, task="Add a higher limit", **options):
        from maid_runner.orchestration.run_control import begin_run

        self.id = begin_run(self.project, task, adapters=self.adapters, **options)
        return self.id

    def go(self, *steps, should_stop=None):
        """Let the driver work, and return the state that it leaves."""
        from maid_runner.orchestration.run_control import continue_run

        if steps:
            self.cli.plan(*steps)
        position = continue_run(self.store, self.id, self.adapters, should_stop)
        assert position == self.store.load(self.id).position
        return _shown(position)

    def resume(self, **options):
        from maid_runner.orchestration.run_control import resume_run

        return _shown(
            resume_run(self.store, self.id, adapters=self.adapters, **options)
        )

    def refused(self, action, *arguments, **options) -> str:
        """Return why an action is refused. It must leave the run as it is."""
        from maid_runner.orchestration.run_control import RunControlError

        before = self._stored()
        with pytest.raises(RunControlError) as raised:
            action(*arguments, **options)
        assert self._stored() == before
        return str(raised.value)

    def _stored(self):
        from maid_runner.orchestration.run_store import RunFileMissingError

        files = {}
        for name in ("setup.json", "planning.json"):
            try:
                files[name] = self.store.read_file(self.id, name)
            except RunFileMissingError:
                files[name] = None
        return self.store.load(self.id), files

    def approval(self, commits=True):
        from maid_runner.orchestration.run_control import propose_approval

        return propose_approval(
            self.store,
            self.id,
            commits_granted=commits,
            by="Kim",
            terminal="/dev/pts/1",
        )

    def approve(self, commits=True):
        from maid_runner.orchestration.run_control import approve_run

        return _shown(approve_run(self.store, self.id, self.approval(commits)))

    def act(self, name, *arguments):
        from maid_runner.orchestration import run_control

        return _shown(getattr(run_control, name)(self.store, self.id, *arguments))

    def hook(self, name, *lines):
        """Install a git hook, which also writes hook.log. Returns its path."""
        path = self.project / ".git/hooks" / name
        path.parent.mkdir(exist_ok=True)
        log = f"echo ran >> {self.maid_log.with_name('hook.log')}"
        path.write_text("\n".join(("#!/bin/sh", log, *lines)) + "\n")
        path.chmod(0o755)
        return path

    @property
    def tree(self):
        from maid_runner.orchestration.run_control import load_setup

        return load_setup(self.store, self.id).workspace.path

    @property
    def detail(self):
        from maid_runner.orchestration.run_control import block_detail

        return block_detail(self.store, self.id)

    @property
    def commits(self):
        """Subjects of the commits that the run made."""
        return git(self.tree, "log", "--format=%s", "main..HEAD").splitlines()

    def driver(self, *steps):
        """Start a driver in its own process, and wait until its agent hangs."""
        self.cli.plan(*steps)
        child = os.fork()
        if child == 0:
            try:
                self.go()
            finally:
                os._exit(0)
        deadline = time.monotonic() + 20
        while not self.cli.is_hanging:
            assert time.monotonic() < deadline, "the agent did not start"
            time.sleep(0.02)
        return child


def _shown(position):
    parts = (position.state, position.block, position.stop)
    return " ".join(part.value for part in parts if part is not None)
