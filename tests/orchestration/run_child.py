"""An approved run that works on its children. The agent is scripted."""

from __future__ import annotations

import json
import sys

from tests.orchestration.agent_contract import scripted_step
from tests.orchestration.run_harness import DRAFT, draft_text, git, plan_answer

SLUG = "add-limit"
TEST = "tests/test_add_limit.py"
COMMAND = f"python -m pytest {TEST} -q"
RED = (
    "def test_higher():\n    from add_limit import higher\n\n    assert higher() == 2\n"
)
PROMOTED = "manifests/{}.manifest.yaml"
LOCK = ".maid/plan-locks/{}.lock.json"
# Does what the commands of a run need, quickly. A table can change its answers, and
# "real" passes every other command on to the installed maid.
MAID = """\
import json, pathlib, subprocess, sys
table = json.loads(pathlib.Path({table!r}).read_text())
name, last = " ".join(sys.argv[1:3]), sys.argv[-1]
with open({table!r} + ".log", "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
answer = table.get(name) or table.get(sys.argv[1], {{}})
if table.get("real") and not answer:
    maid = pathlib.Path(sys.executable).parent / "maid"
    sys.exit(subprocess.run([str(maid), *sys.argv[1:]]).returncode)
slug = pathlib.Path(last).name.partition(".")[0]
lock = pathlib.Path(f".maid/plan-locks/{{slug}}.lock.json")
if "sh" in answer:
    code = subprocess.run(answer["sh"], shell=True).returncode
    if code and "packet" in answer:
        pathlib.Path(sys.argv[sys.argv.index("--packet") + 1]).write_text(answer["packet"])
    if code or "exit" not in answer:
        sys.exit(code)
if "exit" in answer:
    print(answer.get("print", ""))
elif name == "test --manifest":
    result = dict(command=["pytest", "x"], exit_code=1, stdout_tail="E: RED\\n1 failed in 1s")
    print(json.dumps(dict(chain_errors=[], results=[result])))
elif name == "plan lock":
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("{{}}")
elif name == "manifest promote":
    draft = pathlib.Path(last)
    text = draft.read_text().replace("2026-12-24T00", "2026-12-25T09")
    pathlib.Path(f"manifests/{{draft.name}}").write_text(text + answer.get("add", ""))
    draft.unlink()
elif name == "plan status":
    failed = dict(command="pytest x", exit_code=1, output_tail="1 failed in 1s")
    print(json.dumps(dict(locked=True, red_evidence_valid=True,
                          red_evidence=dict(commands=[failed]))))
for path, text in answer.get("write", {{}}).items():
    pathlib.Path(path).write_text(text)
sys.exit(answer.get("exit", 0))
"""


def child_draft(slug=SLUG, *, tests=(), commands=None, extra=""):
    """Return a draft that names its new test file, and declares ``tests``."""
    path = f"tests/test_{slug.replace('-', '_')}.py"
    head = draft_text(slug).partition("validate:\n")[0]
    if tests:
        head += f"  - path: {path}\n    artifacts:\n" + "".join(
            f"    - kind: test_function\n      name: {name}\n" for name in tests
        )
    listed = commands or [f"python -m pytest {path} -q"]
    return f"{head}{extra}validate:\n" + "".join(f"- {item}\n" for item in listed)


def answer(*unproven, links=None, gap=""):
    """What a test author returns. C0 is proven unless it is in ``unproven``."""
    if links is None:
        proven = [] if "C0" in unproven else ["C0"]
        links = [(name, TEST, "test_higher", COMMAND) for name in proven]
    keys = ("criterion", "path", "test", "command")
    return {
        "summary": "Wrote the tests",
        "contract_gap": gap,
        "links": [dict(zip(keys, link)) for link in links],
        "unproven": [
            {"criterion": name, "reason": f"{name} needs a person"} for name in unproven
        ],
    }


def author_step(*unproven, files=None, links=None, gap="", **step):
    """A test author that writes and declares the test, or changes ``files``."""
    written = {TEST: RED, DRAFT.format(SLUG): child_draft(tests=["test_higher"])}
    return scripted_step(
        answer(*unproven, links=links, gap=gap),
        write=written if files is None else files,
        **step,
    )


def verdict_step(*blocking, remarks=(), gap="", **step):
    findings = [
        {
            "blocking": text in blocking,
            "location": TEST,
            "problem": text,
            "suggestion": "Change it.",
        }
        for text in (*blocking, *remarks)
    ]
    result = {"summary": "Looked at it", "contract_gap": gap, "findings": findings}
    return scripted_step(result, **step)


def code_step(files, *, gap="", claim="", **step):
    """An implementer that writes ``files``."""
    result = {
        "summary": "Wrote the code",
        "contract_gap": gap,
        "test_claim": claim,
        "notes": [],
    }
    return scripted_step(result, write=files, **step)


def code_verdict(*blocking, tests=(), remarks=(), gap="", **step):
    """A reviewer of the code. ``tests`` are blocking findings about tests."""
    findings = [
        {
            "blocking": text not in remarks,
            "about_tests": text in tests,
            "location": "add_limit.py:1",
            "problem": text,
            "suggestion": "Change it.",
        }
        for text in (*blocking, *tests, *remarks)
    ]
    result = {"summary": "Looked at it", "contract_gap": gap, "findings": findings}
    return scripted_step(result, **step)


def change_step(files=None, *, right="", links=None, unproven=(), gap="", **step):
    """A test author that answers a claim, with new ``files`` or a reason."""
    result = {**answer(*unproven, links=links, gap=gap), "tests_are_right": right}
    return scripted_step(result, write=files or {}, **step)


def change_verdict(
    *kinds, blocking=(), remarks=(), gap="", numbers=None, rest="equivalent", **step
):
    """A reviewer that classifies the first differences as ``kinds``, others as ``rest``."""
    if numbers is None:
        numbers = range(1, 10)
        kinds = (*kinds, *([rest] if rest else []) * (9 - len(kinds)))
    result = {
        "summary": "Compared them",
        "contract_gap": gap,
        "findings": [
            {
                "blocking": text in blocking,
                "location": TEST,
                "problem": text,
                "suggestion": "Change it.",
            }
            for text in (*blocking, *remarks)
        ],
        "changes": [
            {"number": number, "kind": kind, "reason": f"It is {kind}"}
            for number, kind in zip(numbers, kinds)
        ],
    }
    return scripted_step(result, **step)


def planner_step(run, files=None, *, reason="It needs a number", **plan):
    """A planner that changes ``files`` and the plan, or lets the contract stay."""
    from maid_runner.orchestration.approval import current_approval, plan_to_data

    approved = plan_to_data(current_approval(run.owner.store, run.owner.run_id).plan)
    needed = plan.pop("needed", files is not None or bool(plan))
    result = {"change_needed": needed, "reason": reason, **approved, **plan}
    return scripted_step(result, write=files or {})


class ChildRun:
    """A run in state ``running`` with two approved children, C0 and C1 prove them."""

    def __init__(self, harness, folder) -> None:
        self.harness, self._folder = harness, folder
        self.owner, self.path, self.cli = harness.owner, harness.path, harness.cli
        self.answers: dict = {}

    def start(self, *, drafts=None, slugs=(SLUG, "show-limit"), criteria=None):
        from maid_runner.orchestration.run_model import RunPosition, RunState

        self.drafts = drafts or {slug: child_draft(slug) for slug in slugs}
        for slug, text in self.drafts.items():
            self.write(DRAFT.format(slug), text)
        git(self.path, "add", ".")
        git(self.path, "commit", "-q", "-m", "drafts")
        self.approve(criteria or [("C0", SLUG)])
        self.owner.save_position(RunPosition(RunState.RUNNING))
        return self

    def approve(self, criteria):
        from maid_runner.orchestration.approval import (
            Approval,
            ApprovalReason,
            ApprovedContract,
            paths_to_acknowledge,
            plan_from_data,
            record_approval,
        )
        from maid_runner.orchestration.contract_comparison import read_contract
        from maid_runner.orchestration.planning import start_planning
        from maid_runner.orchestration.run_model import RunLimits

        listed = [
            {"id": name, "text": f"{name} holds", "child": slug}
            for name, slug in criteria
        ]
        plan = {
            key: value
            for key, value in plan_answer(*self.drafts, criteria=listed).items()
            if key not in ("questions", "epic")
        }
        contracts = tuple(
            ApprovedContract(
                slug,
                DRAFT.format(slug),
                PROMOTED.format(slug),
                read_contract(self.path / DRAFT.format(slug)),
            )
            for slug in self.drafts
        )
        approval = Approval(
            reason=ApprovalReason.PLAN,
            plan=plan_from_data(plan),
            contracts=contracts,
            epic=None,
            base_commit=self.harness.workspace.base_commit,
            limits=RunLimits(),
            role_settings={},
            setup_commands=(),
            check_commands=(),
            commits_granted=True,
            acknowledged_paths=paths_to_acknowledge(contracts),
            approved_by="Kim",
            approved_at="2026-12-25T10:00:00+00:00",
            terminal="/dev/pts/1",
        )
        record_approval(self.owner, approval)
        start_planning(self.owner, "Add a higher limit")
        planning = json.loads(self.owner.store.read_file("r1", "planning.json"))
        content = json.dumps({**planning, "plan": plan}).encode()
        self.owner.save_file("planning.json", content)

    def write(self, name, text):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name):
        path = self.path / name
        return path.read_text() if path.exists() else None

    def context(self, *, checks=(), **changes):
        from maid_runner.orchestration.driver_commands import DriverSettings

        table = self._folder / "answers.json"
        table.write_text(json.dumps(self.answers))
        script = self._folder / "maid.py"
        script.write_text(MAID.format(table=str(table)))
        driver = DriverSettings(maid=(sys.executable, str(script)), checks=checks)
        return self.harness.context(**{"driver": driver, **changes})

    def harden(self, *steps, slug=SLUG, **options):
        """Let the driver work on a child, and return the state with its reason."""
        from maid_runner.orchestration.hardening import harden_child

        if steps:
            self.cli.plan(*steps)
        position = harden_child(self.context(**options), slug)
        assert position == self.owner.store.load("r1").position
        return position.state.value + (
            f" {position.stop.value}" if position.stop else ""
        )

    def record(self, slug=SLUG):
        from maid_runner.orchestration.hardening import load_hardening

        return load_hardening(self.owner.store, "r1", slug)

    @property
    def commands(self) -> list[str]:
        """The calls of maid so far, without the paths of drafts."""
        log = self._folder / "answers.json.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [" ".join(line.split()[:2]) for line in lines]

    @property
    def roles(self) -> list[str]:
        return [call["environment"]["MAID_RUN_SESSION"] for call in self.cli.calls]

    @property
    def prompts(self) -> list[str]:
        return [call["prompt"] for call in self.cli.calls]
