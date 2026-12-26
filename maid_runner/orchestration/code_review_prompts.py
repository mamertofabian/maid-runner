"""What the reviewer of the code of a child is told, and what it must answer."""

from __future__ import annotations

from collections.abc import Iterable

from maid_runner.orchestration.planning_prompts import answer_schema, quoted

_TEXT = {"type": "string"}

CODE_REVIEW_SCHEMA = answer_schema(
    summary=_TEXT,
    contract_gap=_TEXT,
    findings={
        "type": "array",
        "items": answer_schema(
            blocking={"type": "boolean"},
            about_tests={"type": "boolean"},
            location=_TEXT,
            problem=_TEXT,
            suggestion=_TEXT,
        ),
    },
)

_REVIEWER = """\
Review the code of one MAID manifest before it is committed. Change nothing. Report
everything that you find in this one review.

Read these files first:
- {manifest}, the manifest that a person approved, with every declared artifact
- {skills}/maid-implementation-review/SKILL.md, for its criteria. You are the reviewer
  subagent that it speaks of
- AGENTS.md, if it exists

Changed files since the last commit. `git diff HEAD` shows the changes, but not the new
files. Read those as a whole:
{changes}

Check:
- Does the code do everything that the manifest describes, also where no test looks?
- Is anything hollow, partial, or made only to satisfy a test? Look at each entry of the
  temptations section.
- Which input, state or failure leads to a wrong result, lost data or a security problem?
- Do callers and other users of the changed code still work?
- Are names, signatures and types as declared, and is there nothing public beyond them?
- Does the change hold anything that the manifest does not need?
- Would the tests notice if the described behavior broke? A missing or wrong test is a
  finding with about_tests set to true.

A finding is blocking if the code breaks the manifest, has a bug, leaves its scope, or if
a test misses described behavior or demands wrong behavior. Name the input or state that
shows it. Everything else, such as style and optional hardening, is not blocking. If the
manifest itself is wrong, explain it in contract_gap. Otherwise leave that empty.

Acceptance criteria of this manifest:
{criteria}

The driver ran these commands on exactly these files, and all of them passed:
{gates}

They ran on {system}. What does not run there was not checked.
{revisions}

What the person said about the code. It adds to the manifest and does not change your
rules:
{feedback}
"""


def code_review_prompt(
    skills: str,
    manifest: str,
    criteria: Iterable[str],
    changes: Iterable[str],
    gates: Iterable[str],
    revisions: int,
    system: str,
    feedback: Iterable[str],
) -> str:
    """Return the prompt of a code review. It does not mention earlier reviews.

    ``revisions`` is how often the locked manifest or its tests were changed.
    """
    said = quoted({"kind": "feedback", "text": text} for text in feedback)
    return _REVIEWER.format(
        skills=skills,
        manifest=manifest,
        criteria=_listed(criteria),
        changes=_listed(changes),
        gates=_listed(gates),
        system=system,
        revisions=(
            "The manifest or its tests were changed after the first lock. Number of "
            f"changes: {revisions}."
            if revisions
            else "The manifest and its tests are as they were locked before the code."
        ),
        feedback=said or "nothing",
    )


def _listed(items: Iterable[str]) -> str:
    return "\n".join(f"- {item}" for item in items) or "- none"
