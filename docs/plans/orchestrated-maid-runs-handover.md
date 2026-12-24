# Handover: Orchestrated MAID Runs

**Date:** 2026-12-24
**Branch:** `feat/il-bytecode-wrapper`, from `release/v2.next` at `c228241a`
**State:** planning only. No code, tests, plan locks or child drafts exist yet.

Delete this file when the epic is approved and child 136-01 has been drafted.

## Read first

1. `docs/plans/orchestrated-maid-runs.md`: the design
2. `manifests/drafts/136-00-orchestrated-maid-runs.epic.yaml`: steps, order,
   acceptance, and the five decisions

## What was asked for

The person gives MAID Runner an issue, an idea or a whole module. It creates the
manifests, which are the interface with the person. After approval it runs test
creation, plan review, implementation, implementation review and handoff in one
process, and presents the deliverables when ready.

Agreed already: an independent reviewer approves the tests that are written after the
manifests are approved. The person is asked again only if the manifest's meaning
changes.

The branch name comes from the first question, which was about an "IL/bytecode
wrapper". No written plan for that was found. The idea on record is an analogy: MAID
as the common layer over Python, JavaScript and TypeScript, as IL is for C# and
VB.NET. A language-independent verification format was suggested in reply. It is a
separate idea and is not part of this epic.

## Waiting for the person

Nothing should be implemented until these are answered. The recommendation is yes to
all five.

1. Build this in `maid-runner`, reversing the exclusion in `docs/ROADMAP.md`?
2. Let one plan approval cover all local commits on that run's own branch?
3. Stop for the person before editing an existing test that the approved manifest does
   not list, before weakening a locked test, and when a criterion cannot be proven?
4. Build Milestone A (136-01 to 136-09) first and try it before Milestone B?
5. Require `approve` and `accept` to be typed in the person's own terminal?

## Review status

The epic is **not approved by a reviewer**. Fable 5.2 at medium effort reviewed it six
times, with a fresh reviewer each time, and every verdict was "Needs revision". All
blocking findings were addressed. The last round had one: recovery was ordered before
steps that it must cover. It is now 136-18, after the whole-run check and the report.
The text after that fix has not been reviewed again.

Suggestions from the last round that were not applied. Settle each one in the child
named:

| Suggestion | Child |
|---|---|
| Name the exact case that causes a critical-change stop; it may be nearly unreachable | 136-03, 136-14 |
| Give the three core changes their own numbers: sensitive-path check, command supervision interface, evidence validity in `maid plan status` | 136-03, 136-04, 136-10 |
| Role prompts must handle user-level instructions that tell agents to stop for approval or start their own reviewers | 136-05 |
| Run `maid plan dependents` during planning for each existing test a child will edit | 136-08 |
| Use `maid recall` during planning | 136-08 |
| Define manifest numbering when several runs exist at once | 136-08 |
| Reuse the step 8 results in step 11 when only `outcome` changed | 136-14 |
| Mark the run's epic as consumed when the run is ready | 136-16 |

## Behaviour found in the current code

Found during the reviews. Check again before relying on it.

- The plain form of `maid plan revise` saves invalid red evidence and exits 0.
  Reviewers reproduced this in disposable repositories. It affects current users too,
  and no bug report has been filed.
- `maid manifest promote` can recapture evidence without checking that it is valid.
- `maid plan revise --stash-implementation` refuses a clean tree. It also refuses other
  changed drafts unless `--allow-sibling-dirty` is given.
- The `handoff` profile and the command printed by `maid assess` run tests only for
  changed manifests. Repository-wide coverage needs `maid test`.

## Not tested

- Live behaviour of the Claude and Codex CLIs: structured output, resume and write
  limits. Only their help text was read.
- A commit through the `maid-verify` hook in a linked worktree. An earlier problem let
  tests run by that hook change the worktree itself. The commits on this branch
  skipped that one hook, and the same check was run by hand instead.

## Set up another checkout

```bash
git fetch origin
git switch feat/il-bytecode-wrapper
uv sync --group dev
make sync-agent-payloads   # otherwise maid validate reports missing files
uv run maid validate --quiet
uv run maid validate manifests/drafts/136-00-orchestrated-maid-runs.epic.yaml --mode schema --quiet
```

If you commit from a linked worktree, run the check first and skip only that hook:

```bash
uv run maid verify --profile handoff --fail-fast --no-changed-scope
SKIP=maid-verify git commit
```

`docs/rattle-verification-epics` and `feat/typescript-semantic-verification` use epic
numbers 122 to 135 and also change `docs/ROADMAP.md`, `_main.py` and `plan_lock.py`.
Expect conflicts there when the later branch merges.
Neither branch had been pushed on 2026-12-24, so they exist only on the original
machine. This epic does not need them.

## Next steps

1. Answer the five decisions and record the answers in the epic.
2. Optionally run one more independent plan review on the final text.
3. Draft `136-01` (run model and boundary) with `maid-planner`: manifest, behavioral
   tests, red phase, plan review. Stop for approval before implementation.
