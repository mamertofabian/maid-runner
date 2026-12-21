---
name: maid-evolver
description: Choose between current-task revision, compatible additions, individual artifact or test pin replacement, and full manifest supersession.
---

# MAID Evolver Skill

## Rules

- NEVER silently rewrite a locked manifest. For a contract in the current
  unmerged task, revise the existing draft or promoted manifest in place; use
  `maid plan revise` for a locked plan so its lock and red evidence remain valid.
- Treat a contract accepted into shared project history as durable, regardless
  of branch name (including integration and release branches). Intentional
  changes to a durable contract require a new manifest; do not create follow-on
  or superseding manifests just to revise unmerged work.
- Choose the smallest change that preserves all unaffected obligations.
- ALWAYS validate that the evolution does not break dependent manifests.
- ALWAYS update behavioral tests to match the new contract.

---

## The Core Question

First check repository policy and history to determine whether the affected
manifest belongs to the current unmerged task or is already accepted shared
history. A local task commit alone does not make the contract durable; a
contract accepted from an earlier task is not mutable just because it has not
reached the default branch. If acceptance is unclear, clarify it before rewriting.
For the current task's unaccepted contract, revise it in place. For a locked
plan, run `maid plan revise <manifest> --reason "<text>"`; choose the evidence-preserving or
stash-backed option appropriate to the change. Review the revised contract and
confirm the updated lock before implementation continues.

`--stash-implementation` hides uncommitted implementation changes only; it
cannot remove implementation already committed on a task branch. If revised
tests expose missing behavior in committed code, plain `maid plan revise` can
capture that failure before the fix. If they already pass and the revision
cannot preserve valid evidence, stop and report the evidence blocker with the
pre-implementation baseline needed for recovery. Do not reset shared history,
weaken tests, or bypass evidence requirements. See
`docs/draft-manifest-workflow.md`, "Revision Evidence After Implementation",
for the evidence decision path.

## Phase 1 — Identify the current owners

Run `maid --version` in the target project using its configured runner.
Individual replacements require 2.30.0 or later. If the project pins an
older runner, report the version gap before proposing the new syntax.

```sh
maid manifests src/auth/service.py
maid plan dependents tests/auth/test_service.py
maid plan status manifests/add-auth.manifest.yaml --json
```

Read the active declarations in chain order. Identify the latest declaration
for the exact artifact, including any intervening edit. Test owners can
differ from artifact owners. Review the entire test diff, including changes
that predate the task, before accepting any pin change.

## Phase 2 — Choose the scope for a durable contract

| Change | Action |
|---|---|
| New file or artifact | Add an incremental manifest. |
| Compatible trailing defaulted argument | Declare the updated signature with the original prefix intact. No marker is needed. |
| Same symbol, changed parameter name, type, required arguments or return type | Declare the complete replacement on `files.edit` with `replaces`. Unmarked breaking changes still warn. |
| Changed contents of a pinned behavioral test | Independently declare each approved owner/path pair under `replaces_test_pins`. |
| Symbol rename, removal, move, split, different overload identity, retired command or renamed test file | Use full manifest supersession and carry forward the surviving obligations. |

### Replace one declaration or individual test pins

Suppose `add-auth` declares `AuthService.login` with a parameter named
`request`. Rename that parameter to `credentials` and update a pinned test
that calls it by keyword. This draft assumes `add-auth` owns both.

```yaml
# manifest-kind: implementation
schema: "2"
goal: Accept credentials by keyword in AuthService.login.
type: feature
created: "2026-12-21T12:00:00Z"
replaces_test_pins:
  - owner: add-auth
    path: tests/auth/test_service.py
files:
  edit:
    - path: src/auth/service.py
      artifacts:
        - kind: method
          of: AuthService
          name: login
          replaces: add-auth
          args:
            - {name: credentials, type: Credentials}
          returns: Session
  read:
    - tests/auth/test_service.py
validate:
  - python -m pytest -q tests/auth/test_service.py
```

- Use a later chain position and the current slug without a path or suffix.
  Match file, kind, name, `of` and exact `signature` where applicable.
  Omit unrelated artifacts. The earlier manifest and its commands stay active.
- The two markers are independent. Omit `replaces_test_pins` for unchanged
  pins or new test files. Omit `replaces` when only the test pin changes.
  Artifact replacement alone never clears E701.
- List each changed test by exact project-relative path and current owner.
  A shared file can have multiple owners. Transferring one pin leaves the
  others enforced. Use `maid plan dependents` again for subsequent changes.
- Target every claimed file with an executing test command. Reading a file,
  printing its path or collecting tests is insufficient. Preserve earlier
  locks. The add-on lock records both hashes in `test_pin_replacements`.
  Never use `--no-run` or reuse old red evidence for a changed replacement.
  Resolve missing, ambiguous, stale, competing or cyclic claims before locking.

### Replace a whole manifest

Use top-level `supersedes: [add-auth]` only when retiring that manifest.
Its commands stop running. Review every affected file and dependent manifest.
Carry forward the surviving artifacts and behavioral coverage. Account for
actual removals with `removed_artifacts` and file deletions with `files.delete`.
Never mark a retained function as removed to change its signature.

### Check dependent contracts

Run `maid manifests <path>` for each affected file. Inspect callers, imports,
type references and tests in the dependent manifests. For example, replacing
`login` leaves a sibling method intact, but a caller using `request=` still
needs updating. Include affected callers in the approved scope. Choose the
smallest appropriate change for each dependent contract and validate the
combined chain before retiring any manifest.

## Phase 3 — Lock and verify

Record the task baseline before editing (for Git, `baseline=$(git rev-parse HEAD)`). Follow the project's planning and
approval process. For the example above, write the changed test, confirm
the intended failure, and validate the draft before requesting approval.

```sh
draft=manifests/drafts/login-credentials.manifest.yaml
maid validate "$draft" --mode behavioral
# After approval, before implementing the change
maid plan lock "$draft"
maid manifest promote "$draft"
```

After implementation, check the combined contract and all active commands.

```sh
maid validate manifests/login-credentials.manifest.yaml --mode implementation
maid validate --coherence
maid test
maid plan status manifests/add-auth.manifest.yaml --json
maid plan dependents tests/auth/test_service.py
maid assess --since "$baseline"
```

Run the exact verify command from assessment with `--require-plan-lock` and
`--require-red-evidence`. Check that `replaced_by` identifies the effective
owner and that unclaimed pins still match. A missing lock or invalid proof
cannot waive historical checks. Investigate E701 before revising any lock.

## Phase 4 — Report

List the strategy, affected slugs, changed declarations, transferred pins,
remaining owners and commands, red evidence, verification results and any
blockers. Follow the project's independent review and Outcome requirements.

### When to Use This Skill

- Changing a public API that a prior manifest declared
- Renaming a class, method, or function
- Removing a feature that was manifested
- Splitting or merging modules
- Changing return types or required parameters
- Any intentional modification to an existing contract

### When NOT to Use This Skill

- Adding a completely new module (use `maid-planner`)
- Private-only refactors (use `maid-planner` for the scoped change; use this skill
  only when a prior contract changes)
- Fixing a bug without changing the public API (use `maid-planner` for the scoped
  fix; use this skill only when a prior contract changes)
- An unimplemented draft whose contract does not need revision (continue with
  `maid-implement-draft`; revise the same draft if its contract changes)
