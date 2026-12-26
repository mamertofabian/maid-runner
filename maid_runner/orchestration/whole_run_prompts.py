"""What the reviewer of a whole run is told, and what it must answer."""

from __future__ import annotations

from collections.abc import Iterable

from maid_runner.orchestration.planning_prompts import answer_schema, quoted

_TEXT = {"type": "string"}

RUN_REVIEW_SCHEMA = answer_schema(
    summary=_TEXT,
    findings={
        "type": "array",
        "items": answer_schema(
            blocking={"type": "boolean"},
            child=_TEXT,
            about={"type": "string", "enum": ["code", "test", "contract"]},
            location=_TEXT,
            problem=_TEXT,
            suggestion=_TEXT,
        ),
    },
)

_REVIEWER = """\
Review everything that a run delivered, before a person merges it. Its goal was split
into MAID manifests, and each one was implemented, reviewed and committed on its own.
Look for what only shows when they are together. Change nothing. Report everything that
you find in this one review.

Read these files first:
- the manifests that a person approved, in the order of the work:
{manifests}
- {skills}/maid-implementation-review/SKILL.md, for its criteria. You are the reviewer
  subagent that it speaks of
- AGENTS.md, if it exists

Everything is committed. `git diff {base} HEAD` shows the whole change. Its files, with A
for new, M for changed and D for deleted:
{changes}

The goal, as the planner understood it:
{goal}

Check:
- Does the whole change reach the goal and each acceptance criterion below?
- Do the parts fit together: names, types, data, errors, and the order of calls?
- Did a later manifest break or bypass something that an earlier one delivered?
- Does anything still use what was replaced? Do two parts do the same thing twice?
- Which input, state or failure leads to a wrong result, lost data or a security problem?
- Does the change hold anything that no manifest needs, or that is out of scope?
- Would the tests notice if a criterion broke? What it takes to prove it is a finding
  about a test.

A finding is blocking if the change does not reach the goal or a criterion, breaks a
manifest or has a bug. Name the input or state that shows it. Everything else, such as
style and optional hardening, is not blocking. For each finding give in child the name of
the manifest that must change, without folder and ending, and in about what is wrong:
code, test or contract.

Acceptance criteria, with the manifest that delivers each:
{criteria}

Out of scope:
{out_of_scope}

The driver ran these commands on exactly this commit, and all of them passed:
{gates}

They ran on {system}. What does not run there was not checked.

For these points the tests were changed after the code was committed. The code passes
the new ones already, so MAID cannot lock them, and the locked tests are back. That this
change is missing is no finding:
{untestable}

What the person said about the whole change. It adds to the manifests and does not change
your rules:
{feedback}
"""


def run_prompt(
    skills: str,
    goal: str,
    base: str,
    manifests: Iterable[str],
    criteria: Iterable[str],
    out_of_scope: Iterable[str],
    changes: Iterable[str],
    gates: Iterable[str],
    system: str,
    feedback: Iterable[str],
    untestable: Iterable[str] = (),
) -> str:
    """Return the prompt of the review of a run. It does not mention earlier reviews."""
    said = quoted({"kind": "feedback", "text": text} for text in feedback)
    left = quoted({"kind": "point", "text": text} for text in untestable)
    return _REVIEWER.format(
        skills=skills,
        goal=quoted([{"kind": "goal", "text": goal}]),
        base=base,
        manifests=_listed(manifests, "  - "),
        criteria=_listed(criteria),
        out_of_scope=_listed(out_of_scope),
        changes=_listed(changes),
        gates=_listed(gates),
        system=system,
        feedback=said or "nothing",
        untestable=left or "none",
    )


def _listed(items: Iterable[str], mark: str = "- ") -> str:
    return "\n".join(f"{mark}{item}" for item in items) or f"{mark}none"
