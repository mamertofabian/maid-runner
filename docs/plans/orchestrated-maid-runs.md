# Orchestrated MAID Runs

**Status:** Partly implemented. `maid run` plans a task, asks for approval, implements and
commits child by child, checks the whole run, reports it, and can be resumed after a kill
(children 136-01 to 136-19). Sessions use Claude Code or Codex. Unattended use is planned.
**Epic:** `manifests/drafts/136-00-orchestrated-maid-runs.epic.yaml`
**Written:** 2026-12-24 against `release/v2.next` at `c228241a`

This document owns the design. The epic owns scope, child order and acceptance.

## Goal

A person gives MAID Runner an issue, an idea or a module description. MAID Runner
returns manifests to review. After one approval it runs test creation, plan
review, implementation, implementation review and handoff without further help,
then presents the finished branch with its evidence.

```text
idea ──> draft manifests ──> HUMAN APPROVES ──> tests ──> red ──> plan review
                                  ▲                                    │
                                  │ only if the contract               ▼
                                  │ must change          lock ──> implement ──> gates
                                  │                                    ▲          │
                                  └────────────────────────────────────┤          ▼
                                                                       └── implementation review
                                                                                  │
         HUMAN RECEIVES <── delivery report <── whole-run check <── commit <──────┘
```

## What the person does

```bash
maid run start "Add rate limiting to the public API"   # or --from-file issue.md
maid run show <run>                                    # read the plan
maid run answer <run>                                  # only if the planner asked
maid run approve <run>                                 # or: reject <run> --feedback "..."
maid run status <run>
maid run report <run>                                  # deliverables and evidence
```

`approve` prints the plan, asks for a typed confirmation, and records exactly what it
printed. Commits are permitted only with `approve --allow-commits`. From Milestone B,
`approve` starts the implementation in the same terminal; `--no-start` only records
the approval. `resume` starts an approved run or continues a stopped one. `accept`
answers a stop that waits for the person. `answer`, `accept` and `reject` continue the
run in the same terminal, as `approve` does. `status` lists the children with their
commits. `cancel` ends a run and leaves its branch
and worktree in place. No command merges, pushes, opens a pull request, or deletes a
branch or worktree.

`approve` and `accept` need the person's own terminal. So does `resume` with feedback or a
higher limit. Inside a driver-started session every command except `show` and `status`
refuses, because an agent has no reason to start or steer a run.

The person is needed at exactly these points:

| Point | When |
|---|---|
| Questions | The planner cannot infer something that changes the contract |
| Approval | Once per plan |
| Contract change | A child cannot be finished inside the approved contract |
| Commit | Before each commit, only if approval did not grant local commits |
| Critical change | `maid assess` expects a human gate for a path that the approval did not acknowledge |
| Unproven criterion | An acceptance criterion cannot be linked to a passing test |
| Weaker test | A locked test would be weakened or removed |
| Blocked | A limit, environment fault or lack of progress stopped the run |
| Delivery | The run is ready |

## Scope decision this plan reverses

`docs/ROADMAP.md` says MAID Runner does not own agent orchestration, and lists
"End-user product orchestration", "Model selection and LLM integration" and
"Autonomous feature planning outside a MAID contract" as work it should not
absorb. `docs/agent-retry-protocol.md` calls the loop scripts reference tools,
"not a new orchestrator product". `docs/maid-philosophy-and-vision.md` assigns
orchestration to `maid-agents`.

This plan changes that boundary to:

- MAID Runner may own a **driver** that sequences MAID phases, in
  `maid_runner/orchestration/`.
- The validation core stays deterministic. `core`, `validators`, `graph`,
  `coherence` and `daemon` must not import `orchestration`; a test enforces it.
- The driver starts agent CLIs that the user already installed. The package gains
  no model SDK, API key handling, or model recommendation.
- Existing commands behave the same whether or not `maid run` is ever used.

**Why not `maid-agents`:** its last commit was in April 2026, and a search of its
package found no plan-lock, promotion or red-evidence handling. Its orchestrator
is 3,442 lines written before those gates. It has a plan reviewer but no
separate implementation reviewer. Keeping the driver beside the gates lets one
change update both. The cost is a larger package and a wider stated purpose.
The import boundary keeps a later move to its own package possible.

## Design rules

1. **The driver owns every gate.** It runs validate, lock, promote, verify and commit
   itself and reads exit codes. An agent saying "ready" is never evidence.
2. **Agents only write files and return structured results.** They do not lock,
   promote, commit, or approve.
3. **Approval is bound to content.** A materially changed contract is no longer
   approved.
4. **A limit stops the run; it never passes it.** Running out of attempts leads to
   `blocked`, not to a weaker check.
5. **Unknown is reported as unknown.** This applies to cost, coverage and any check
   that did not run.

## Roles and sessions

| Role | May change | Session |
|---|---|---|
| Planner | This run's draft manifests and epic, and the current promoted manifest during a contract change | Resumed for revisions |
| Plan reviewer | Nothing | Fresh each round |
| Test author | See the step table below | One per child, resumed |
| Test reviewer | Nothing | Fresh each round |
| Implementer | Declared create, edit, scope and delete paths, except tests | One per child, resumed for fixes |
| Implementation reviewer | Nothing | Fresh each round |

Writers resume so that they keep context; reviewers start fresh so that they do
not inherit the author's reasoning. Reviewer packets follow the verdict-neutral
rules in `AGENTS.md`.

Each role can name an agent CLI, model and effort in `.maidrc.yaml`. Unset values
use that CLI's own default. `default` under `orchestration.roles` fills in what a role
does not set, but a role that names another CLI does not take over its model and
effort. Without any setting the CLI is `claude`. `orchestration.session_minutes` limits
one session, 60 minutes by default. The driver records what was requested and what the
CLI reported, and does not infer one from the other.

Write permission depends on the step as well as the role:

| Step | Writer | Allowed paths |
|---|---|---|
| Planning | Planner | `manifests/drafts/` files belonging to this run |
| Tests, before lock | Test author | The child's draft, its declared test files, and new test files of only this child that its approved validation commands name |
| Implementation and fixes | Implementer | Declared production paths |
| Contract change, after lock | Planner | The current child's promoted manifest and this run's later drafts |
| Test gap, after lock | Test author | The promoted manifest and its declared test files |
| Outcome | Driver only | The `outcome` section, written from a structured result |

After every session the driver compares the worktree before and after. It also
compares HEAD, the index, plan locks, the approval record digest, the hook files that
apply to this worktree (including a `core.hooksPath` outside the repository), and the git settings that affect it: `core.hooksPath`,
`core.worktree`, filters, aliases and the run branch's own section. The sections `author`,
`commit`, `committer`, `diff`, `extensions`, `gpg`, `hook`, `include`, `includeIf`, `status`,
`submodule` and `user` are compared too, because they can hide changes, run commands or change the
author of a commit. Other shared git settings are ignored, because normal work in another
worktree changes them. Some ignored files are compared as well: `.gitignore`,
`.gitattributes`, `conftest.py`, collected test files, and files that agent CLIs read by
themselves, such as `CLAUDE.local.md` and skills in `.claude/`.

A production file named like a test, such as `core/test_runner.py`, belongs to the
implementer if the contract declares its public artifacts and no declared command can run
it as a test.

- A change outside the step's allowance is a violation. The driver reports it to the
  same session for correction and does not delete anything itself.
- A change to git state, locks, hooks or the approval record blocks the run at once.
- Any change by a reviewer invalidates that review.
- A repeated violation blocks the run.

The installed MAID skills tell an agent to lock, promote and ask for approval.
Role prompts must state that the driver owns those steps, and the comparison above
detects a session that does them anyway. Writer sessions get `MAID_ACTIVE_MANIFEST`,
so the edit-time scope hook can warn them early where it is installed. That hook
covers only some edit tools and is not the control; the comparison is.

## Approval

The planner returns draft manifests plus a `RunPlan`: ordered children, their
dependencies, plain-language acceptance criteria with stable IDs, the child that
delivers each criterion, planned tests in plain language, assumptions, and what is
out of scope. Drafts do not declare `test_function` names, so that naming tests later
does not change the approved contract.

Every child must have tests that fail before implementation. A task that only adds
tests to correct code does not fit this process; the planner says so instead of
drafting it. The plan review also lists the existing tests and shared wiring that each
child will need to change, so that they are declared before approval and not
discovered later.

Drafts must be precise before a person sees them. Every public artifact has its
final signature, so later stages rarely need to come back. Schema validation, a
check that the commands run every test file the drafts name, and an independent plan
review must pass first.

`maid run show` presents: goal, children in order, files and public artifacts
touched, acceptance criteria, planned tests, assumptions, exclusions, limits, paths
that `maid assess` treats as sensitive, the commands the driver will run, the
permissions being granted, and the agents to be used. If the person edits a draft by
hand before approving, schema checks and plan review run again first.

The approval record stores:

- a normalised copy of every approved manifest, and the digest of that copy
- the `RunPlan` and its digest
- the base commit
- limits, role settings, and whether local commits are granted for this run
- the setup and project check commands, so that a later config edit cannot change them
- acknowledged sensitive paths. The run's own drafts, epic, promoted manifests, plan
  locks and new test files are always included, because `maid assess` counts removed
  drafts, epics and names such as `test_auth_limit.py` as sensitive. With eight or more
  changed paths that would otherwise stop the run
- who approved, when, and from which terminal

The run history holds one digest of the whole record, which covers the plan and the
copies. A record that does not match it is not used. New test files are passed in by the
caller that acknowledges paths and are not stored separately. An epic has no promoted
path. Permission for more attempts is an approval reason of its own.

The copies are needed because a hash can show that a contract changed but not what
changed. Later comparisons are structured differences against the copy.

Approval requires a typed confirmation in an interactive terminal. The command also
refuses inside a driver-started session. This stops accidental self-approval; it is
not a security boundary against a hostile process running as the same user.

### Tests are written after approval

The person approves planned tests, not test code. An independent test reviewer
approves the code before the plan is locked. The person is asked again only when
the contract changes materially.

These changes do **not** need new approval:

- adding `test_function` artifacts, or new test files used only by this child. New
  means absent from the run's base commit, and the name must match the test runner's
  test-file pattern. A new `conftest.py`, runner plugin, runner configuration or shared
  helper always needs approval, because it can change how other tests behave.
- adding a validation command in a recognised test-runner form, whose only targets are
  test files declared in the same manifest and whose options are on a fixed list.
  Options that select, skip or only collect tests are not on it.
- adding `files.read` entries or `temptations`
- the changes made by promotion itself: the draft path rewritten to the promoted
  path in validation commands, the `created` value that the driver read directly after
  its own promotion, and removal of an inactive `metadata.status`
- the `outcome` section, when the driver wrote it

Every other change needs approval. That includes goal, description, acceptance
criteria, production paths, production artifacts, other metadata, removed or altered
validation commands, `acceptance`, `supersedes`, `replaces`, and test pin
replacements.

**Existing tests are protected.** A test file, `conftest.py` or shared test helper
that existed at the run's base commit, or belongs to another child, may be edited only
when the approved manifest declares that edit, through `files.edit` or
`replaces_test_pins`. A data file in a test folder has no artifacts to declare, so for it
an approved `files.scope` entry counts too. The test reviewer then checks the edit. If the edit is not
declared, adding the declaration is a contract change that the person approves once;
the updated approved copy covers it from then on. The file comparison enforces this
even when the manifest difference looks harmless. Anything the comparison does not
recognise needs approval.

The comparison runs before the test review, after promotion, before every
`maid plan revise`, and before every commit.

A re-approval shows only the difference and its reason. If the person rejects it, the
planner receives their feedback. Committed children stay in place.

### Contract changes after the lock

An implementer, test author or reviewer that finds the contract wrong returns a
structured contract gap instead of working around it. The run moves to `drafting`:

1. The planner edits the promoted manifest and any later drafts the change affects. A
   fresh plan reviewer checks them.
2. If the comparison finds a material change, the person approves or rejects all of it
   together. After a rejection the planner revises or withdraws the change. A withdrawn
   or immaterial change returns to `running` without the person. If the manifest does not
   match its lock then, the tests are looked at and locked again as in step 4. If the
   same gap is reported again after a withdrawal, or the planner withdraws twice in a
   row, the run is blocked with `no_progress`. Reviews of contract changes are counted
   over all gaps until the person decides something. The children, their order and the
   plan of finished children cannot change. `maid run show` and `maid run approve` show
   only the change then: the reported gap, the reason, the differences and new sensitive
   paths. The approval keeps everything else, and it cannot add the permission to commit.
3. The run is `running` again from here. The driver puts back files that an earlier
   approval let this child write and the new one does not, and gives their text to the
   test author and the implementer. The run keeps the complete files.
4. The test author updates the tests, a fresh test review passes, and the driver
   revises the lock as described in the next section. Tests that stay as they are take
   the same way. If the person rejects a weaker test here, it goes back to its author.
   Work then returns to the gates.

If the check of the whole run finds that the contract of a committed child is wrong, that
child is reopened, and its gap takes the way above. The contracts of the other committed
children cannot change with it. Once the changed contract applies, every committed child
that names the reopened one in `depends_on` is reopened too, and works after it in the
order of the plan. Its implementer looks at whether its code still fits. If its own
manifest does not fit any more, that is a gap of that child, and the same happens for the
children that depend on it.

### Changing locked tests

Stashing the implementation makes almost any test fail, so fresh red evidence does not
show that a changed test is still as strong. For every test change after the lock:

- The test author decides from the manifest whether the claim is right. If the tests are
  right, the implementer reads why, and nothing is locked again.
- The test reviewer receives the numbered differences from the locked tests and manifest and
  classifies each one as added, tightened, equivalent, weakened or removed. The reviewer
  is told neither the claim nor which role made it.
- The driver separately lists declared tests, proofs of criteria and validation commands
  that are gone, and treats an unclassified difference as weakened.
- A weakened or removed test stops the run in `awaiting_person` with the difference and
  the reason. No reviewer can approve it.
- Every change after the lock appears in the report.

### Revising a lock safely

The plain form of `maid plan revise` saves the evidence it captures and exits 0 even
when the tests did not fail, so a careless revision replaces valid evidence with
invalid evidence. Promotion can do the same. The driver therefore:

- uses `--preserve-red-evidence` first of all when tests, commands and artifacts are
  unchanged, for example after a change to `files.read` only. That option compares only
  the commands, so the driver first checks the test file hashes itself
- otherwise uses `--stash-implementation` when declared implementation files have
  uncommitted changes, and the plain form otherwise, because the stash form refuses a
  clean tree
- adds `--allow-sibling-dirty` only when every other uncommitted path is a later draft
  or the epic of this run, and records the paths that the command tolerated
- in the plain form, when tests or their commands changed, runs them first and revises
  only if they fail.
- applies the red rule of step 4 to the evidence after every lock, promote and revise.
  `maid plan status --json` reports validity since 136-10a. That status counts exit 1
  from any command as red, so the driver also checks that a test-runner command failed on
  a test
- restores the lock and the manifest as they were before the command if the result is
  not valid, or leaves no lock when it was the first one, then blocks with
  `evidence_unavailable`
- compares the changed files before and after a stash-based revision. If the
  implementation is not back as it was, it blocks with `recovery_ambiguous` and names the
  stash entry, but never applies or drops one

## One child, step by step

Children run in order, one at a time. After approval the driver first commits the
approved drafts and epic, so later children are tracked files and the worktree is
clean between children. This drafts commit happens once per run. After a later
re-approval, changed drafts are committed with the current child. With `--no-start` the
drafts commit happens at approval. Every file
the run produces is committed. If approval did not grant commits, the driver asks
before each one and cannot continue without it.

1. **Compare the draft** with the approved copy.
2. **Write tests** in a test file used only by this child. The unit under test is
   imported inside each test, so that a missing module fails the test instead of
   failing collection. The approved validation commands name this file, although no
   draft declares it before it is written. The test author also links each test to an
   acceptance criterion.
3. **Compare again.** Ask for re-approval now if the change is material.
4. **Behavioral validation** and project checks on the test files, then **confirm
   red** by running the declared commands. At least one test-runner command must fail
   on a test. Collection errors, missing tools, timeouts and a failing `maid validate`
   are not red.
5. **Test review** by a fresh reviewer, including the criterion links, which are kept
   in the run store. Findings return to the test author. A criterion of this child that
   still has no test stops for the person here.
6. **Lock and promote** with the existing commands, then confirm that the promoted
   lock holds valid red evidence. Promotion can recapture evidence without rejecting
   an invalid result.
7. **Implement.**
8. **Gates**, cheapest first:
   1. the project's configured format, lint and type checks
   2. `maid validate` and the child's declared tests
   3. `maid assess --since <child-base> --json`, then its `verify_argv` with a packet
      path in the run store. If assessment fails, use `maid verify --profile handoff
      --since <child-base>`.
   4. repository-wide `maid test`, because the recommended verify runs only tests for
      the changed manifests

   A failure returns its packet or output to the implementer, up to the limit in
   `agent-retry-protocol.md`. It goes to the implementer, who may file a structured
   claim that a locked test itself is wrong, also for a format or lint failure in a
   test file; only that claim leads to step 10. A gate of MAID that ends with another
   code than 0 and 1 did not judge the code and blocks with `environment`. Nothing is
   staged before step 12, because a stash-based revision refuses staged draft
   deletions.
9. **Implementation review** by a fresh reviewer. Blocking findings return to the
   implementer and step 8 repeats. A blocking finding about a test leads to step 10
   first. Advisory findings go to the report. The reviewer also reads what the person
   said about the code, so that the person can overrule a finding.
10. **A test gap or a claimed test defect** goes to the test author. A fresh test
    review passes, the driver revises the lock safely, and step 8 repeats. The rules
    under "Changing locked tests" apply.
11. **Record Outcome**, refresh the index with `maid learn` (a failure is reported and
    does not block), then run the final verify with `--no-cache`. The driver writes the
    Outcome from recorded facts, without a model. Only the `outcome` section changed since
    step 8, so the repository-wide tests do not run again. If the verify fails, the driver
    takes the Outcome out again and the child returns to step 7. Five failed ends block the
    run, because each one passed the gates and a review before.
12. **Commit** the exact changed paths on the run branch, with no AI attribution. The
    driver never uses `--no-verify`, and allows hooks a configurable time. If a hook
    fails or changes files, the driver unstages everything, and the child returns to
    step 8 and gets a new Outcome. The implementer reads why a hook failed. A test that a
    hook changes goes to step 10. If a hook only formats the manifest or the lock, the
    final verify runs again and the commit is tried once more. The person is asked first
    for changed files that the approval does not acknowledge and `maid assess` treats as
    sensitive, also if their name cannot be judged, for example because of a backslash.

Gates run as subprocesses in the run worktree and its own environment, so a change to
MAID Runner itself is checked by the changed code.

After the last child the driver repeats step 8 for the whole run from its base
commit, without a cache and for all manifests, and a fresh reviewer examines the
combined change against the `RunPlan`. Before that it marks the epic as consumed, in a
commit of its own. The run does not depend on that mark: without the permission to commit,
or if a hook refuses, the epic stays as it is. A failed gate reopens the last child. Its
number of rounds counts like that of the review, and reviewing starts again after every new
commit. A blocking finding reopens the child that owns the affected files:

- No contract or test change: implementer, then steps 8 to 12, as a new commit.
- New or changed test that fails on the committed code: revise the lock before the fix,
  as `docs/draft-manifest-workflow.md` requires once implementation is committed.
- Missing test for code that is already correct: no valid red evidence is possible, so
  the test is not added. The locked tests come back, and the Outcome of the child names
  what was asked for. The next reviewer of the run reads that it is no finding. If the
  test author says that only the new test proves a criterion, the person decides on it as
  on any other unproven criterion. The gates, the review and the commit repeat, so that
  the Outcome is about what is there.
- Contract change: the contract change path first.

## States

| State | Leaves by | Goes to |
|---|---|---|
| none | `start` | `drafting` |
| `drafting` | planner asks | `needs_input` |
| | plan passes review and needs approval | `awaiting_approval` |
| | contract change is withdrawn or immaterial, only while the approval is current | `running` |
| | limit or fault | `blocked` |
| `needs_input` | `answer` | `drafting` |
| `awaiting_approval` | `approve` | `approved` |
| | `reject --feedback`, or the person edited a draft | `drafting` |
| `approved` | driver starts, from `approve` or `resume`, with a current approval and the drafts committed | `running` |
| | the drafts commit is not done yet and needs the person | `awaiting_person` |
| | the drafts commit or its hook fails, that commit was interrupted, or the approval record is found changed | `blocked` with `commit_failed`, `recovery_ambiguous` or `approval_invalid` |
| `running` | contract gap, or a material change is detected | `drafting` |
| | commit, critical change, weaker test or unproven criterion needs the person | `awaiting_person` |
| | limit or fault | `blocked` |
| | all delivery conditions hold, with a current approval | `ready` |
| `drafting` or `running` with no live driver | `resume` | the same state, after recovery |
| `awaiting_person` | `accept` | the state that raised the stop: `approved` for the drafts commit, otherwise `running` |
| | `reject --feedback` on the drafts commit | `drafting`, and the approval is withdrawn |
| | `reject --feedback` on a child's commit | `running`: the writer acts on it and the gates repeat |
| | `reject --feedback` on a weaker test | `running`: the locked test is restored and the implementer continues. If the contract was changed since the lock, the test goes back to its author instead |
| | `reject --feedback` on a critical change | `drafting`, as a contract change |
| | `reject --feedback` on an unproven criterion | `running`: the test author tries again. If no failing test is possible, `running` then blocks with `evidence_unavailable`. For a locked child the person is asked again |
| `blocked` | `resume`, when the condition below is met | the state it was blocked in |
| `blocked` with `approval_invalid` | `resume` | `drafting` if it was blocked there, otherwise `awaiting_approval`. Refused once the drafts are committed: only `cancel` is left |
| any of the above | `cancel` | `cancelled` |

Only `drafting`, `approved` and `running` can become `blocked`. `running` can block for
every reason, and `drafting` for every reason except `commit_failed`. The run model does no
I/O: resume conditions and facts such as "the approval is current" are inputs that the driver establishes, and a
transition whose input is missing or false is rejected.

A committed child can lose the test of a criterion, for example through a later commit by
hand. The check of the whole run then stops in `awaiting_person` for that criterion.
`accept` lets the check go on, and `reject --feedback` reopens the child for its test
author.

The approval is current from `approve` until the person rejects the drafts commit or the
record is found changed. Rejecting a proposed contract change does not end it, because
the earlier approved copy still applies. `awaiting_person` and `blocked` do not record a changed record themselves, so the driver
checks it first after every `accept`, `reject` or `resume`, before any other step, and
blocks with `approval_invalid`. Without a current approval, `drafting` leads to
work only through `awaiting_approval`, and every comparison with a missing approved copy
fails.

`ready` and `cancelled` are final. A run that returns to `drafting` or
`awaiting_approval` keeps its position, so approval continues from the same child.

`ready` requires all of:

- every child is committed with an Outcome, and the worktree is clean
- every promoted manifest matches its approved copy, apart from permitted changes
- every required gate ran and passed for the whole run on the current commit. A
  required gate that was skipped blocks the run, and the person cannot waive it
- the final review was made on the current commit and has no blocking finding
- every acceptance criterion is linked to a passing test, or the person accepted it
  as unproven through `awaiting_person`; the report always lists the accepted ones

Otherwise the run is `blocked`, with a reason:

| Reason | Example | `resume` continues when |
|---|---|---|
| `attempts_exhausted` | The gate still fails after the last attempt | The person gives `--feedback`, which grants one more set of attempts |
| `no_progress` | Two attempts gave the same failure and the same tree | The person gives `--feedback` |
| `review_unresolved` | The review limit was reached with blocking findings | The person gives `--feedback`, which grants one more set of rounds |
| `budget_exhausted` | Time, session count or reported cost | The person confirms a higher limit |
| `scope_violation` | A session wrote outside its allowance, or changed git state, locks or hooks | The driver finds that the change is reverted |
| `approval_invalid` | The approval record was changed outside `approve`, `accept` and `resume` | Before the drafts are committed: always, but the changed record is discarded, and the person must approve the whole plan again, not a difference. After that never, because nobody knows then what is finished or locked. Branch and worktree stay |
| `commit_failed` | The drafts commit or its hook failed, or git refused a child's commit for a reason other than a hook | Nothing is staged and the manifests match their approved copies; the commit is then tried again |
| `evidence_unavailable` | Valid red evidence cannot be captured | The person gives `--feedback`; the run blocks again if new evidence is still invalid |
| `environment` | Missing tool, failed setup, failing baseline, or a required gate that did not run | Preflight passes if it never did, and the gate can run. A failing base is repaired by the person in the run worktree, or the run is cancelled and started again |
| `agent_unavailable` | Sign-in, usage limit, or a crashed CLI | Always; the next session is the test request |
| `recovery_ambiguous` | An interrupted step cannot be classified | The person says whether the step completed, and the state agrees |

Every run has these limits: attempts per gate (5, from `agent-retry-protocol.md`), review
rounds (5), and optional maximums for sessions, minutes and reported cost. An unset
maximum is shown as unlimited. Hook time and usage waiting are settings, not run limits.

Extra attempts and higher limits need the person's own terminal and are added to the
approval record. They never waive a gate, a review or a contract approval. The limits of an
approved plan can only be raised. Feedback goes to the test author before the lock and while
a claim about a locked test is open, to the planner while a contract changes, and otherwise
to the implementer.

`maid-implementation-review` forbids using a round count to accept work. The
review limit respects that: reaching it blocks the run.

## Storage and recovery

Run data lives at `<git-common-dir>/maid-runs/<run-id>/`. All worktrees of a
repository share that directory, so a run is visible from any of them. Git never
tracks it, it needs no ignore rule, and it is outside the agents' working directory.
Deleting the clone deletes it. Criterion links name a test and the command that ran
it. Where a runner gives no result per test, the link records only that the command
passed, and the report says so.

```text
run.json        current state, written atomically
events.jsonl    append-only history: intent, then result, for each step
setup.json      worktree, agents, commands and limits, fixed when the run starts
planning.json   task, questions, answers, RunPlan, reviewed drafts and remarks
block.json      why the run is blocked
approval.json   approval records and approved copies
cancel          present once the person asked for the end of the run
sessions/       prompts, streamed output, structured results
gates/          commands, exit codes, output, failure packets
report.md / report.json
attestation.json  what `maid verify --delivered` needs, made before the run is ready
```

Code changes live in a separate git worktree on branch `maid-run/<run-id>` (the prefix
is configurable), created from a recorded commit. Its parent directory is configurable
and defaults to `<repository>-maid-runs/` beside the main worktree, never inside the
repository. Uncommitted changes in the current checkout are not included, and `start`
says so when there are any.

Before any agent starts, preflight runs the configured setup commands, checks the
installed skills, and runs `maid validate`, `maid test` and the project checks on the
untouched base. A project without any manifest passes the validation. A failing base
blocks the run, because later failures could not be attributed. A repository that is
already failing must be repaired first.

The driver records its intent before each step and the result after it. On resume it
compares the last intent with git, the plan lock and the manifests:

| Interrupted during | On resume |
|---|---|
| An agent session | Check its writes, then resume that session or start a new one |
| A gate | Run it again |
| Recording an approval | Finish it if the new record is complete, else drop it. If the state did not change yet, ask again |
| Lock, promote or commit | Complete if the result is present, run if untouched, else `recovery_ambiguous` |
| Stash-based revision | Look for MAID's stash entry. Never drop it. If implementation is not back in place, block and name the entry |

The driver replaces a file of the worktree as a whole, so a kill never leaves half of one.
It removes a leftover of its own beside the file. An interrupted revision of a lock is
undone and made again, unless its result was already checked and stored. A leftover
`index.lock` of git blocks the run with its path, because another process could own it. A
record of the approval that was changed after the drafts commit ends the run: only
`cancel` is left.

Only one driver can operate a run. Stash entries are shared by all worktrees, so the
driver acts only on an entry it can match to its own worktree and step.

Logs may contain source code and prompts. They stay local with private file
permissions, and the report links to them without copying them.

## Agent processes

An adapter accepts a role, prompt, working directory, result schema, write policy,
timeout and optional session to resume. It returns the structured result, session
ID, exit classification, reported model and usage.

Help text shows that both installed CLIs offer schema-checked final output and
resumable sessions: `claude` 2.1.355 (`--json-schema`, `--resume`) and `codex`
0.180.0 (`--output-schema`, `exec resume`). Sessions of `claude` 2.1.358 and `codex`
0.180.0 were recorded, and the tests of the adapters use the recordings:

- **Claude:** a session limited to the tools Read, Grep and Glob could not write. A
  writer in `auto` mode edited files and ran commands unattended. A resumed session kept
  its ID and context. The reported total cost includes earlier calls, so the driver uses
  the usage since the last result.
- **Codex:** a session with `--sandbox read-only` could read but write nowhere. A writer
  with `workspace-write` could write in its worktree and in the folder for temporary
  files, but not beside the worktree and not in the git folder. It has no network.
  `exec resume` has no option for the sandbox, so Codex sessions are never resumed: each
  step starts a fresh one. Codex reports neither model nor cost, so `--max-cost` cannot
  stop it, and `--max-sessions` must. The user's `config.toml` is not loaded, and so
  no project counts as trusted. MCP servers and rule files of the user and of the project
  are therefore not loaded either. They could act outside the sandbox. An answer of a session that
  ran no command and changed no file is not used, because recorded sessions invented some.

To use Codex, install its skills with `maid init --tool codex`, commit them, and name it in
`.maidrc.yaml`, for all roles or for some:

```yaml
orchestration:
  roles:
    default: {agent: codex}
    implementation_reviewer: {agent: claude}
```

Name the model here too if you do not want the default of Codex, because the one in
`config.toml` is not read. Sessions have no network, so `orchestration.setup` must make
the environment complete. Each agent that a role names needs its own skills in the
repository.

Rules for every adapter:

- Permission-bypass modes are never a default.
- Issue text and repository content are passed as data. They cannot grant
  permissions, because permissions come only from the approval record.
- Timeouts end the whole process tree, using the supervision that MAID already applies
  to test commands. Inherited `GIT_*` variables are removed, because they can redirect
  git commands from a worktree to another repository.
- If MAID cannot prove that all processes of a session ended, for example because the
  session killed its supervisor, the run blocks. It never starts the next session beside
  a possible leftover.
- Usage limits block with `agent_unavailable`. From 136-20 they may instead be waited
  out within a configured maximum, with backoff.

Limits of this protection, which the report repeats:

- Red is proven per command, not per criterion. That each criterion has a meaningful
  test depends on the test reviewer.
- CLI sandboxes differ in strength. The comparison after each session covers the
  worktree and the git state listed above. It does not cover ignored files such as
  `.venv` and caches, or the rest of the machine.
- Gates and hooks run agent-written code with the user's normal permissions, outside
  any agent sandbox, as `maid test` does today.
- When the target repository is MAID Runner, the gates run the version being changed.
  The driver then also runs the handoff verify with its own installed version, and
  both must pass.
- MAID's own caches in `.maid/cache/` are writable by sessions, so the final and
  whole-run gates do not use them.

## Speed and cost

A July 2026 analysis of a 17.8-hour agent run found that model turns took about 65%
of the time and `maid` commands about 3%. It counted 4 to 7 review rounds per
manifest and 559 plan-lock revisions. The design therefore reduces turns:

- The driver runs gates, so agents do not spend turns on them.
- Checks that need no model run before any review.
- Reviewers report all findings at once, and only blocking ones cause work.
- `maid assess` recommends deep verification for every promoted child, because a
  changed public artifact or the removed draft is enough to raise the tier. The driver
  runs it after cheaper gates pass. The pilots measure this cost before anyone changes
  the rule.
- Tests are reviewed before the lock, which should avoid many lock revisions.
- Outcome is written once, after the last review.

Every run records turns, sessions, review rounds, lock revisions, time per step and
reported cost. `maid evaluate run` already reports lock revisions, evidence and
provenance for one manifest; the driver uses it and adds only what it does not cover.

## Delivery report

- what was requested and what was delivered, per acceptance criterion
- branch, commits, and files changed
- each gate command with its exit code and the commit it ran on
- review verdicts, with unresolved advisory findings
- contract changes and re-approvals
- anything skipped, unknown or not verified
- time, sessions and reported cost
- the commands to inspect and merge the branch

The report is generated from recorded data, not written by a model. Acceptance
criteria and their test links exist only in the run store, so the report includes them
in full. `maid verify --delivered` can check the branch after someone merges it; the
report includes the attestation it needs.

`maid run` stores `report.json`, `report.md` and `attestation.json` with the records of a
run that becomes ready. `maid run report` makes the report again from the records, also for a
run that is not ready, and says then what is not known yet. Text of agents stays on its
line there and cannot add headings, links or images. Only an address in it can become a link
to itself in some viewers, and a `@name` a mention where the report is pasted.

## Rules that must change with this plan

`AGENTS.md` requires explicit approval for commits, and
`docs/draft-manifest-workflow.md` says one approval must not permit future commits. The
person accepted run-wide commit permission on 2026-12-24, so child 136-01 amends both,
and the packaged copy in `maid_runner/docs/`, to allow it only for a recorded `maid run` approval, on that run's own branch. Sessions outside
`maid run` keep the current rule.

## Not in this plan

- Merging, pushing, or opening pull requests
- Starting a run from drafts that already exist. The loop scripts and skills still do
  that; it is a likely later addition
- Running children or runs in parallel within one driver
- A web or graphical interface; `--json` output allows one later
- Fetching issues from GitHub, Azure DevOps or Linear; pass the text with `--from-file`
- A language-independent verification format. That is a separate idea, discussed
  on 2026-12-20, and this plan does not depend on it.

## Open points

Found while Milestone A was built. The Outcomes of 136-07, 136-08, 136-09a and 136-09 hold
the smaller ones.

| Point | Child |
|---|---|
| A child in work finds that the contract of a committed child is wrong. The planner can only change the child in work and later drafts, so the committed one waits for the check of the whole run | none yet |

One real task was planned with live Claude sessions on 2026-12-25: two sessions, about one
minute. Afterwards a script typed the decisions in a terminal: a rejection with feedback, an
approval, an accepted commit, answers to questions of the planner, and an approval that
permits commits. All worked.

After Milestone B, on 2026-12-26, one small task ran from start to end with live Claude
sessions: two dependent children, 19 sessions, 9 minutes, reported cost 4.50. The run ended
ready, its branch merged cleanly, and `maid verify --delivered` accepted the result. A script
typed both approvals. The second one was needed because the planner had named an existing test
file under `files.read` that no command runs, which `maid test` refuses. The driver now looks
for that in the drafts, before the review (136-19a).

No person has approved a real plan yet. No whole run was done with Codex yet, only single
sessions.

A run on this repository needs `orchestration.maid: uv run maid` and a setup command that
runs `scripts/sync_claude_files.py`, both in `.maidrc.yaml`.

## Relationship to existing work

- `tools/codex_maid_loop.py`, `tools/claude_maid_loop.py`: behaviour worth keeping is
  the clean-tree check, complete commit file list, one selected draft per pass, and
  agent provenance. They stay unchanged until 136-21 decides their future.
- `099-03-render-manifest-review-digest`: a planned read-only manifest summary. It is
  still an inventory draft without tests. `maid run show` uses it if it exists by
  then, and otherwise reads manifests through the existing loader.
- `docs/rattle-verification-epics` and `feat/typescript-semantic-verification`: not
  required. They also edit `docs/ROADMAP.md`, `_main.py` and `plan_lock.py`, so the
  later branch to merge will need to resolve conflicts. This plan is numbered 136
  because those branches use 122 to 135.