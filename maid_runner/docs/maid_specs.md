### **MAID: The Manifest-driven AI Development Methodology**

**Version:** 1.3
**Date:** October 30, 2025

#### **Abstract**

The Manifest-driven AI Development (MAID) methodology is a structured approach to software engineering that leverages AI agents for code implementation while ensuring architectural integrity, quality, and maintainability. It addresses the core challenge of AI code generation—its tendency to produce plausible but flawed code without architectural awareness—by shifting the developer's role from a direct implementer to a high-level architect who provides AI agents with perfectly isolated, testable, and explicit tasks. This is achieved through a workflow centered on a Task Manifest, a declarative file that defines a self-contained unit of work as part of a verifiable sequence. By combining this manifest with architectural patterns that promote extreme decoupling, MAID creates a predictable and scalable environment for AI-assisted development.

-----

#### **Core Principles**

The MAID methodology is founded on five core principles:

  * **Explicitness over Implicitness:** An AI agent's context must be explicitly defined. The agent should never have to guess which files to edit, what dependencies exist, or how to validate its work.
  * **Extreme Isolation:** A task given to an AI agent should be as isolated as possible from the wider codebase *at the time of its creation*. The goal is to create a temporary "micro-environment" for every task, minimizing the cognitive load on the LLM.
  * **Test-Driven Validation:** The sole measure of an AI's success is its ability to make a predefined set of tests pass. The **manifest is the primary contract**; tests support implementation and verify behavior against that contract.
  * **Directed Dependency:** The software architecture must enforce a one-way flow of dependencies from volatile details (frameworks, databases) inward to stable business logic, as defined by Clean Architecture. This protects the core logic and simplifies tasks for the AI.
  * **Verifiable Chronology:** The current state of any module must be the verifiable result of applying its entire sequence of historical manifests. This ensures that the codebase has a transparent and reproducible history, preventing undocumented changes or "code drift."

-----

#### **The MAID Workflow**

```mermaid
---
title: MAID Workflow - Human to AI Handoff
---
flowchart LR
      subgraph Human["👤 Human Architect"]
          A[Goal] --> B[Manifest]
          B --> C[Tests]
          C --> D{Valid?}
          D -->|No| B
      end
      subgraph AI["🤖 Developer Agent"]
          E[Load Context] --> F[Implement]
          F --> G{Pass?}
          G -->|No| F
      end
      subgraph TDD["🔄 Code Quality"]
          H[Refactor] --> I{Green?}
          I -->|No| H
      end
      D -->|Yes| E
      G -->|Yes| H
      I -->|Yes| J[✅ Commit]
      style Human fill:#e3f2fd,stroke:#1565c0,color:#1565c0
      style AI fill:#fff3e0,stroke:#ef6c00,color:#ef6c00
      style TDD fill:#f3e5f5,stroke:#7b1fa2,color:#7b1fa2
      linkStyle 0,1,2,3,4,5,6,7,8 stroke:#000000
```

The development process is broken down into distinct phases, characterized by two main loops: a **Planning Loop** for the human architect and an **Implementation Loop** for the AI agent.

1.  **Phase 1: Goal Definition (Human Architect)**
    The human developer defines a high-level feature or bug fix. For example: "The system needs an endpoint to retrieve a user's profile by their ID."

2.  **Phase 2: The Planning Loop (Human Architect & Validator Tool)**
    This is an iterative, local phase where the plan is perfected before being committed. The process is as follows:
    * **Draft the Contract:** The architect first drafts the **manifest**. The manifest is the primary contract that defines the task's goal, scope, and expected structural artifacts.
    * **Draft the Behavioral Tests:** The architect then drafts the **behavioral test suite**, which supports the manifest by defining the success criteria.
    * **Structural Validation & Refinement:** The architect uses a validator tool (e.g., maid-runner) to repeatedly check for alignment. This Structural Validation is comprehensive:
        * It validates the draft manifest against the behavioral test code (using AST analysis) to ensure the plan is internally consistent.
        * If the task involves editing an existing file, it also validates the current implementation code against its entire manifest history (using the Merging Validator) to ensure the starting point is valid.
    * The architect refines both the manifest and the tests together until this validation passes and the plan is deemed complete.
    * After the user approves the plan, the architect ends the planning loop by running `maid plan lock <manifest-path>`. The lock seals the approved manifest and its behavioral test files before implementation handoff.

3.  **Phase 3: Implementation (Developer Agent)**
    Once the plan is finalized and committed, an automated system invokes a "Developer Agent" with the manifest. The agent's **Implementation Loop** is as follows:
    * Read the manifest to load only the specified files into its context.
    * Write or modify the code based on the `goal` and its understanding of the tests.
    * The controlling script executes the `validationCommand` from the manifest.
    * If this **Behavioral Validation** fails, the error output is fed back into the agent's context for the next iteration. This loop continues until all tests pass.
    * The implementation handoff gate runs `maid verify --require-plan-lock --require-red-evidence` to require the sealed plan and valid red-phase evidence for the manifest under review.

4.  **Phase 4: Integration**
    Once the task is complete, the newly implemented code and its corresponding manifest are committed. Because the work was performed against a strict, test-verified manifest contract, it can be integrated with high confidence.

##### **Plan Locks and Red-Phase Evidence**

`maid plan lock <manifest-path>` creates a tamper-evident lock file under
`.maid/plan-locks/<manifest-slug>.lock.json`. The lock records content hashes
for the approved manifest and its behavioral test files, the creation
timestamp, revision metadata, and red-phase evidence captured from the
manifest's `validate:` commands. When every fast validate command is green,
capture falls back to `acceptance.tests` so a browser or end-to-end contract
can supply genuine red evidence without violating the fast-layer E231 rule.
Fallback evidence records `command_source: validate_and_acceptance`; an invalid
validate exit prevents fallback so acceptance red cannot hide broken fast-test
infrastructure. If validate already supplies red, acceptance is not run.

New locks store the manifest pin as a contract-scoped hash with the
`sha256-contract:` prefix: the runner parses the manifest YAML, removes only
the top-level `outcome` key, and hashes the canonical JSON serialization of
the remainder (`json.dumps` with `sort_keys=True` and stable separators).
YAML-native dates and datetimes normalize to ISO-format strings before
canonicalization, and non-string mapping keys normalize to the same string
form JSON uses. Quoted and unquoted ISO dates therefore hash identically. Any
other non-JSON-native value fails loud with the manifest path and offending
location; there is still no byte-hash fallback.
`maid plan status` and legacy-lock contract checks dispatch on the stored
prefix — `sha256:` still compares raw file bytes for legacy manifest pins —
so existing locks stay valid without migration. Because the contract hash pins
parsed data, YAML comment or formatting-only edits no longer flip status under
the new format; every parsed key except `outcome` still participates, so real
contract edits remain tamper-evident. Lock and revise fail loud on unreadable
manifests rather than falling back to byte hashing. Status is reporting-oriented:
an unreadable manifest returns exit 1 with `manifest_match: false` and
`manifest_error` in JSON, with an equivalent `Manifest error` line in text.

Behavioral test files use versioned prefix dispatch. New locks hash `.py`
behavioral tests with `sha256-pyast:v2:` over a compact canonical AST payload.
The payload preserves node names, ordered non-empty fields, and type-tagged
literal values while omitting only absent and empty-list fields. Strings are
encoded as the hexadecimal form of their exact UTF-8 `surrogatepass` bytes, so
lone or paired surrogate escapes cannot collide with actual astral code points.
This keeps whitespace- and comment-only edits (including Black reformats)
hash-neutral and avoids false E701 tampering when supported CPython versions
add empty AST fields. Historical `sha256-pyast:` v1 entries continue to compare
through the original
`ast.dump(..., annotate_fields=True, include_attributes=False)` rule,
and non-Python or older test entries retain byte `sha256:` comparison. Existing
locks are never rewritten automatically; v1 remains tied to its historical
interpreter shape until an intentional plan revision writes v2. Assertion,
import, string-literal, and other AST-visible edits remain tamper-evident under
both AST formats, and parse/decode/canonicalization failures remain fail-loud.

Red-phase evidence uses exit-code-only classification. For pytest commands,
exit 1 is valid red because tests ran and failed, exits 2/3/4/5 are invalid
because they represent usage, internal, interruption, or collection failures,
and exit 0 means the tests already pass and are not red. MAID stores the final
output tail for human inspection, but it does not parse text output to decide
whether evidence is red. `maid plan lock --no-run` records
`red_evidence: null`.

##### **Individual replacements in v2 manifests**

For durable contracts on MAID Runner 2.30.0+, use an add-on for a parameter
rename or type change. Put `replaces: <current-slug>` on the complete
`files.edit` artifact with the same file, kind, name, owner and overload.
For each changed test pin, run `maid plan dependents <test-path>` and declare
`replaces_test_pins` separately with the current owner and exact path.
Target the file in an executing validation command and capture fresh red
evidence. Keep historical locks, sibling declarations and commands intact.
Use full `supersedes` for a symbol rename, move, removal or retired command.
See `docs/draft-manifest-workflow.md` for examples and `maid-evolver` for
the distinction between durable history and current-task revision.

The add-on lock records `test_pin_replacements` entries with `owner`, `path`,
`predecessor_hash` and `replacement_hash`. A valid transfer appears as
`replaced_by` in the earlier plan's JSON status. Other owners of the same
path remain responsible for their pins. Artifact replacement alone never
suppresses E701.

When one behavioral test is shared by several manifests, use
`maid plan dependents <test-path>` before revising any lock. The read-only
query inspects the persisted test hashes of active manifests, excludes
superseded manifests, reports whether each dependent lock currently matches,
and suggests a recovery command for each effective owner. A changed
replacement pin requires fresh red evidence. The query leaves locks unchanged.
Each explicit revision still runs the evidence and validate-command checks.
Unreadable active locks and paths outside the project fail the whole query
instead of producing a partial dependency report. E701 diagnostics point to
this query using the structured changed-test path.

When two or more active manifests emit the same E701 dependency-query
suggestion, `maid verify --summary` keeps every manifest failure visible but
moves the repeated suggestion into one `RECOVERY` group naming all contributing
manifest paths. Summary JSON exposes the same group under
`findings.recovery`. Default verify text, raw JSON, and SARIF retain every
per-manifest E701 suggestion. A single E701 remains inline without creating a
singleton recovery section.

##### **Repository-Owned Django Test Wrappers**

Command-integrity checks recognize standard Django entry points by default. A
repository that must run Django tests through its own safety or isolation script
can register that reviewed executable in `.maidrc.yaml`:

```yaml
test_runner_wrappers:
  - command: ./scripts/test
    runner: django
```

The command must be an exact project-relative path to an existing file. Absolute
paths, parent-directory escapes, duplicate normalized paths, missing files, and
unsupported runner kinds fail configuration loading. Registration does not skip
E230: MAID interprets only the registered command's remaining arguments as Django
test arguments, maps whole-module dotted labels to existing in-project test files,
and retains the normal selector, malformed-option, and Python-path-shadowing
guards. Unregistered or differently named scripts remain opaque and fail closed.

Wrapper registration is an explicit repository policy and review boundary. MAID
does not infer trust by executable basename or attempt to prove arbitrary shell
control flow by parsing the wrapper source.

Completed manifests that predate plan-lock adoption have a separate migration
path: `maid plan lock <manifest-path> --legacy-baseline --reason "<text>"`.
The normal path compares a tracked manifest with its blob at Git HEAD. A
manifest absent from HEAD may instead bootstrap its first commit from the Git
index, but only when the manifest is staged, its worktree bytes match the staged
blob exactly, every declared non-deletion path and discovered behavioral test
already exists cleanly at HEAD, and every declared deletion is already absent
there. An unstaged manifest or a staged implementation/test change is therefore
not eligible. The command rejects every dirty path except the manifest,
requires identical declared artifacts and file sections relative to its chosen
manifest baseline, permits behavioral-test discovery only to grow, and requires
every prior validate argv to remain exact, gain only appended behavioral-test
paths discovered from the current command set, or be preserved exactly under
`acceptance.tests` for an audited validate-to-acceptance cleanup.
Acceptance-preserved commands are not run while capturing the green baseline;
they remain explicit opt-in evidence outside default `maid test` and `maid
verify` gates. Suffix extension is refused when the committed argv ends in an
option token, because the path could be consumed as that option's value.
Overlapping command prefixes are matched one-to-one, and additional validate
commands are allowed. It then runs every current command and requires a green
exit code of zero.
Manifest and behavioral-test hashes are compared before and after execution,
and unrelated generated or modified paths also fail the migration.

After evidence capture, the new lock is published with exclusive filesystem
semantics. A destination that appears during validation or publication is never
overwritten or deleted. MAID removes only its own private temporary file; a
malformed destination remains visible and blocks retry, while a structurally
valid competing lock is likewise preserved for explicit operator review.

The resulting lock keeps `red_evidence: null` and stores an independent
`legacy_baseline` record containing the required reason, baseline commit and
manifest hash, explicit `baseline_manifest_source` (`head` or `index`), contract
delta, bounded green command results, and capture time. Historical records
without the source field are interpreted as `head` for compatibility.
A structurally valid, command-snapshot-bound legacy baseline satisfies
`--require-red-evidence` as an explicit brownfield exception. New or untracked
and unstaged manifests, ordinary `--no-run` locks, non-green commands, contract
changes, mutated contract files, and malformed or command-mismatched legacy
records continue to fail E704 or E705. A later metadata-only revision carries the
legacy baseline forward only while its command contract remains unchanged.
Explicit `--preserve-red-evidence` may refresh hashes for a shared behavioral
test while retaining that audited baseline. A revision that captures genuine
fresh red or test-only-green evidence replaces the legacy channel; locks never
preserve two evidence classes at once.

Intentional plan changes use
`maid plan revise <manifest-path> --reason "<text>"`. The reason is required
and the revision re-baselines the manifest and behavioral test hashes. Use
`maid plan status <manifest-path>` to inspect lock state, hash matches and
mismatches, and red evidence in text or JSON form.

When implementation review changes the behavioral contract after implementation
is already present, use `maid plan revise <manifest-path> --reason "<text>"
--stash-implementation`. This is a targeted recovery workflow: MAID stashes
only declared non-test implementation paths, including narrow wiring paths
declared under `files.read` when the manifest also declares a contracted
writable implementation path, leaves the revised manifest and behavioral tests
in the worktree, captures fresh red evidence, restores the implementation
changes, and saves the revised lock only when the evidence is valid red.
`files.read` behavioral test paths are never stashed, and undeclared dirty paths
are still refused; declaring a touched wiring file under `files.read` is the
bounded way to include it in the targeted stash for contracted implementation
plans. Scope-only manifests still reject separate dirty `files.read` context
paths. It refuses missing Git metadata, unrelated dirty paths, staged target
changes, missing target implementation changes, and conflicting `--no-run` or
`--preserve-red-evidence` modes.

In a legitimate multi-manifest session,
`--stash-implementation --allow-sibling-dirty` may tolerate dirty paths outside
the revised manifest's exact declared surface. Those paths are not stashed or
modified: their full sorted list is echoed and stored in the evidence payload
as `sibling_dirty_paths` for audit. Without the flag, the fail-closed refusal
remains and points to either `files.read` for narrow wiring context or the
opt-in flag for sibling work. The boundary is exact declared paths; MAID does
not infer whether undeclared coupling could influence validation.

Untracked declared `files.create` paths are targeted and restored
byte-identically. Intent-to-add paths fail with a `git reset -- <paths>`
recovery command, while staged targets remain refused with an exact
`git restore --staged <paths>` command. If valid red cannot be captured while targeting
`package.json`, `package-lock.json`, `bun.lock`, `yarn.lock`, `pnpm-lock.yaml`,
`uv.lock`, `poetry.lock`, `Cargo.lock`, or `go.sum`, MAID reports the bounded
dependency limitation: materialized state such as `node_modules`, `.venv`, or
`vendor` is not stashed. Restore prior dependency state only when compatible
with the behavioral tests. When upgraded dependencies are required to collect
tests, retain that prerequisite environment and save the current implementation
before restoring anything. In a controlled checkout, restore only task
implementation source to its real pre-implementation baseline and use plain
`maid plan revise` after genuine red. Then restore the saved implementation and
validate green. A legacy baseline is a separate workflow that must satisfy its
eligible tracked-baseline checks, not a generic collection-error bypass. MAID
does not rebuild or stash dependency trees.

For metadata-only corrections after implementation has already made the
behavioral tests pass, use `maid plan revise <manifest-path> --reason "<text>"
--preserve-red-evidence`. This preserves existing valid red evidence,
internally valid `test_only_green` evidence, or a valid command-bound legacy
baseline while updating the manifest and behavioral test hashes. The option is
rejected for invalid, mixed, or command-mismatched evidence, and it cannot be
combined with `--no-run`. It does not bypass E707: changing validate command strings while
preserving old evidence remains detectable by the locked `validate_commands`
snapshot.

For test-only contracts whose entire writable surface is test files (no
implementation to stash), use `maid plan revise <manifest-path> --reason "<text>"
--test-only-green`. Capture refuses unless every writable path
(create/edit/delete/snapshot/scope) classifies as a test file via
`is_test_file`, and unless every validate command currently passes. The lock
records honest green evidence tagged `mode: test_only_green`. Enforcement
accepts that payload for `--require-red-evidence` only while the persisted
`_manifest_contract` writable set remains entirely test files; if a later
revision adds an implementation file, or the contract snapshot is missing, the
evidence immediately fails E705 with a mode/contract mismatch detail. E707
command cross-checks still apply. The flag is mutually exclusive with
`--stash-implementation`, `--preserve-red-evidence`, and `--no-run`.
`maid plan lock` does not accept `--test-only-green`; initial lock still
requires a genuine red phase.

Plain contract-preserving revise also carries valid `test_only_green` evidence
forward when the contract delta is empty, locked behavioral test bytes still
match with no newly discovered test files, and every current writable path
still classifies as a test file. The classifier bound is rechecked on each
revision so a later classifier change fails closed and requires recapture. The
preservation notice names whether red or test-only-green evidence was carried.

PostgreSQL manifests can run file-backed pgTAP tests without duplicating shell
exit-code adapters:

```bash
maid pgtap -- -f supabase/tests/example.test.sql
```

The adapter runs `psql` with a clean startup and forced `ON_ERROR_STOP=1`.
Successful SQL exits 0. A psql script exit 3 becomes MAID's behavioral-red exit
1 only when stdout contains an anchored pgTAP `not ok N -` line or stderr
contains an exact `psql:<file>:<line>: ERROR: pgTAP failures:` final-guard
line. Missing files, connection or permission failures, unrelated SQL errors,
spawn failures, and marker-like text quoted inside another error return exit 2
and remain invalid red evidence. A `-f`/`--file` target is required; standard
short-option clusters such as `-qftests/example.test.sql` are accepted, and
callers cannot override `ON_ERROR_STOP`. Original stdout and stderr are
preserved for the plan lock's bounded evidence tail.

Plan-lock enforcement is opt-in. `maid verify --require-plan-lock
--require-red-evidence` scopes requirement errors to the task window: E700
PLAN_LOCK_MISSING, E704 RED_PHASE_EVIDENCE_MISSING, and E705
RED_PHASE_EVIDENCE_INVALID apply to active manifests whose manifest file
changed in the verify run. E704 also applies when an in-scope manifest has no plan lock
under `--require-red-evidence`. Integrity errors apply regardless of task window
under the default repository plan-lock scope; an explicit `--plan-lock-scope task`
limits per-manifest lock checks to the task's manifests, although invalid
test-pin replacements (E703) are still reported for every active manifest: E701 BEHAVIORAL_TEST_MODIFIED_AFTER_LOCK and E702 MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK apply to every locked active manifest,
E703 PLAN_LOCK_STALE applies when a lock references a missing manifest,
E706 PLAN_LOCK_UNREADABLE applies when a lock file exists but is corrupt,
unreadable, or malformed, and E707 RED_EVIDENCE_COMMAND_MISMATCH applies when
a lock's red-phase evidence command strings do not match the source-selected
command snapshots recorded in the lock's manifest contract. E702 applies when declared
artifacts or behavioral test entries shrink relative to the locked manifest,
and when the locked semantic contract, trust assumption or verification
requirement snapshot differs from the current manifest in any way, including
additions, substitutions and reordering. A section missing from an older lock
snapshot counts as empty. Use `maid plan revise` to approve an intentional
change to those sections. Other additive manifest changes, such as Outcome
capture, are legal.
E708 PLAN_LOCK_SCOPE_WIDENED is a warning reporting that enforcement widened beyond the task window.
This is deliberate fail-closed behavior after changed-scope baseline resolution:
E708 reports this widening without changing which manifests are enforced, and
callers should reconcile the named manifests or pass an explicit baseline when
the wider scope was not intended.

E707 binds red-phase evidence to the commands that produced it. Historical
unmarked evidence remains bound to the validate commands only. Evidence marked
`command_source: validate_and_acceptance` is bound to both the validate and
acceptance command snapshots, so omitting or splicing either layer fails closed
without invalidating existing validate-only locks.
Sanctioned flows (`maid plan lock`, `maid plan revise`, and the promote
migration) snapshot the manifest's validate and acceptance command strings into
the lock's `_manifest_contract` at save time, so honest locks are
self-consistent. A lock whose `red_evidence` command multiset differs from its
source-selected snapshot is spliced or hand-edited evidence and fails closed.
The comparison targets the snapshot, not the current manifest: post-lock additive
validate edits remain legal, and contract shrinkage stays E702's job. Locks
created before the snapshot field existed skip the check until their next
sanctioned re-save, and locks with `red_evidence: null` are owned by E704
instead.

##### **Constraint Evidence Gates**

`maid verify --artifact-coverage` and `maid validate --artifact-coverage` are
opt-in Python-only runtime evidence gates. They run the manifest's pytest-based
`validate:` commands under coverage.py, load the JSON coverage report, map each
declared public Python function or method artifact to its body line range, and
fail with `E710 ARTIFACT_NOT_EXECUTED_BY_TESTS` when no body line of that
artifact executes. Class artifacts pass when any declared method on the class
executes. Attribute artifacts are excluded from this gate. The coverage support
lives in the optional quality extra; install `maid-runner[quality]`. Requesting
artifact coverage without the extra fails closed with `E307` semantics naming
the missing validator dependency.

Known `typing.Protocol` and `typing_extensions.Protocol` signature-only members
(docstring, `pass`, or ellipsis bodies) have no runtime body obligation. Coverage
and knockout reuse the Python collector's exact class/member source proof,
including Protocol property getters; names and ordinary property metadata do
not establish an interface. Concrete Protocol defaults and adapters retain
runtime obligations. Empty/attribute-only classes retain the existing policy.
Knockout applicability and body replacement select the same source definition
when a direct class or member name is redefined.

For artifacts requiring runtime observations, coverage fails closed with an
explicit error-severity `E307` when no
instrumentable pytest command exists or a recognized Python test runner
(unittest, Django, or a registered wrapper) cannot be instrumented. This is
unknown execution, not `E710` observed nonexecution. Mixed instrumentation
preserves measured positive findings, omits unsupported negative claims, and
reports `partial` provenance with incomplete runtime evidence. It never runs
isolated Django/container wrappers on the host. Ruff, mypy, MAID validation and
non-Python test runners do not make otherwise-complete pytest Python coverage
incomplete. Fully instrumentable suites retain their normal `E710` checks.

`maid verify --knockout` is an opt-in Python-only gate that rewrites one
declared public function or method artifact at a time to
`raise NotImplementedError("maid-knockout")`. Detection requires a differential
transition: the unmodified command passes, the mutant command fails, and the
same command passes again after verified source restoration. A failing baseline
or restored control reports `E712 KNOCKOUT_HARNESS_FAILURE`; an unrelated
pre-existing failure never counts as detection.

When complete invocation-scoped runtime evidence identifies nodes that executed
the artifact, MAID may run those nodes as positive green-red-green proof. A
focused pass, incomplete or ambiguous evidence, collection/fixture lifecycle,
source inspection, or unattributed subprocess observation falls back to the
original exact command. If no command proves a mutation-caused failure, MAID
reports `E711 ARTIFACT_KNOCKOUT_NOT_DETECTED`. Each declaration's baseline,
mutant, and restored control execute in one fresh materialized current-byte
project snapshot. The snapshot includes tracked modifications and relevant
untracked inputs, has independently writable ordinary or linked-worktree Git
metadata, binds project imports to snapshot bytes, and is discarded before the
next declaration. Snapshot creation, cleanup, path/environment binding, source
digest, or source-repository identity uncertainty is `E712`; it is never an
empty success. The checkout is not rewritten, so `--knockout-allow-dirty` is a
deprecated compatibility no-op. Knockouts remain sequential in manifest
declaration order, `--knockout-limit` bounds the artifact count, and knockout is
not full mutation testing.

Snapshots retain root Node dependencies and `node_modules` at subproject roots
whose `package.json` is among the snapshot inputs. Relative paths preserve
nearest-package versions, hoisted imports and contained pnpm store/bin links.
Shared environments retain dependency mutation checks; retained workers reuse
private copies. Dependency roots must be real directories, and dependency
symlinks must stay within the selected managed Node environments. Subproject
roots are not added to global module or executable search paths. Other nested dependency directories are not discovered, and
snapshot creation never installs packages.

The changed-scope baseline that defines the task window resolves from
`--since <commit>`, `--base-ref <ref>` (merge-base with HEAD), or
`metadata.maid_task_base`. Because `maid_task_base` is a current-task
declaration, metadata baselines are sourced only from active manifests whose
own manifest file has uncommitted worktree changes — the manifests of the
task in flight. Committed historical declarations are ignored, so completed
tasks that declared different bases cannot poison bare resolution.
Conflicting values among the considered worktree-changed manifests still
fail closed with E116 CHANGED_SCOPE_BASELINE_INVALID, and when git state
cannot be read every active manifest is considered: degraded environments
only make resolution stricter. With no flags and no considered declaration,
resolution raises E115 CHANGED_SCOPE_BASELINE_REQUIRED, which the plan-lock
gate maps to the worktree changed-files fallback: on a clean tree the
plan-lock stage passes with an empty task window while integrity errors
still apply.

-----

#### **Core Components & Patterns**

  * **The Task Manifest**
    The Task Manifest is a JSON file that makes every task explicit and self-contained. It serves as an immutable record of a single change, forming one link in a chronological chain that defines the state of a module. The schema supports detailed interface definitions and multiple validation commands.

    **Enhanced Format Support:** The schema now supports both legacy and enhanced formats for backward compatibility:
    - **Legacy format:** `validationCommand` (single array), `parameters` field
    - **Enhanced format:** `validationCommands` (array of arrays for multiple commands), `args` field, `metadata` object, enhanced `returns` format, `raises` field

    Both formats are fully supported and can coexist. New manifests can use the enhanced format while existing manifests continue to work unchanged.

    **Example (Enhanced Format):**
    ```json
    {
      "version": "1",
      "goal": "Refactor the UserService to add a method for finding a user by ID.",
      "taskType": "edit",
      "supersedes": [],
      "editableFiles": ["src/services/user_service.py"],
      "readonlyFiles": [
        "tests/test_user_service.py",
        "src/models/user.py"
      ],
      "metadata": {
        "author": "developer@example.com",
        "tags": ["refactoring", "user-service"],
        "priority": "high"
      },
      "expectedArtifacts": {
        "file": "src/services/user_service.py",  // ⚠️ OBJECT with "file" + "contains" (NOT an array!)
        "contains": [
          {
            "type": "class",
            "name": "UserService",
            "bases": ["BaseService"]
          },
          {
            "type": "function",
            "name": "get_user_by_id",
            "class": "UserService",
            "args": [{"name": "user_id", "type": "int"}],
            "returns": {"type": "User"},
            "raises": ["ValueError"]
          }
        ]
      },
      "validationCommands": [
        ["pytest", "tests/test_user_service.py", "-v"],
        ["mypy", "src/services/user_service.py"]
      ]
    }
    ```

    **Example (Legacy Format - Still Supported):**
    ```json
    {
      "goal": "Add a method to UserService",
      "readonlyFiles": [],
      "expectedArtifacts": {
        "file": "src/services/user_service.py",  // ⚠️ OBJECT with "file" + "contains" (NOT an array!)
        "contains": [
          {
            "type": "function",
            "name": "get_user_by_id",
            "class": "UserService",
            "parameters": [{"name": "user_id"}],
            "returns": "User"
          }
        ]
      },
      "validationCommand": ["pytest", "tests/test_user_service.py"]
    }
    ```

    **⚠️ IMPORTANT: `expectedArtifacts` Structure**
    - `expectedArtifacts` is an **OBJECT**, not an array
    - It defines artifacts for **ONE file only** (specified by the `file` field)
    - For multi-file tasks: Create **separate manifests** for each file
    - The `systemArtifacts` field (array) is only for system-snapshot manifests

  * **Multi-Language Support**
    MAID Runner supports validation across multiple programming languages with production-ready parsers:

      * **Python** - Full support via Python AST (built-in)
        - File extensions: `.py`
        - Artifact types: `class`, `function`, `attribute`, `enum`
        - Features: Type hints, async/await, decorators, class inheritance

      * **TypeScript/JavaScript** - Production-ready support via tree-sitter
        - File extensions: `.ts`, `.tsx`, `.js`, `.jsx`
        - Artifact types: `class`, `function`, `interface`, `type`, `enum`, `namespace`, `attribute`
        - Features: Generics, decorators, JSX/TSX, async functions, arrow functions
        - React support is TypeScript-backed: function components, typed const
          components, custom hooks, provider functions, props interfaces/types,
          common `memo`/`forwardRef` wrapper exports, Testing Library component
          references, lazy `import()` calls, path aliases, and local CSS module
          imports are validated through the TypeScript parser, import scanner,
          and identity matcher
        - React snapshot support tracks existing relative style and static asset
          imports as read boundaries; CSS, SVG, images, fonts, and media are not
          parsed as MAID artifacts
        - Angular support is TypeScript-backed: decorated classes, fields,
          methods, standalone imports, and lazy route `import()` calls are
          validated through the TypeScript parser and import scanner
        - Angular snapshot support tracks literal `templateUrl`, `styleUrl`,
          and `styleUrls` companion files as read boundaries when the files
          exist

    Angular support does not use Angular compiler analysis. Decorator names
    such as `Component`, `Injectable`, `Directive`, `Pipe`, `Input`, and
    `Output` are metadata, not public MAID artifacts. External templates and
    styles are tracked as files for review scope, but their contents are not
    parsed as Angular template or stylesheet artifacts.

    React support does not use React runtime, DOM, React Native, Next.js,
    Remix, Vite, webpack, or other bundler semantic analysis. JSX intrinsic
    tags, JSX attribute names, React imports, Testing Library helpers, CSS, and
    static assets are not public MAID implementation artifacts.

    The validator automatically detects the language based on file extension and routes to the appropriate parser. All validation features (behavioral tests, implementation validation, snapshot generation, test stub generation) work seamlessly across languages.

    **Supported Artifact Types:**
    - **Common (Python & TypeScript):** `class`, `function`, `attribute`, `enum`, `type`
    - **TypeScript-Specific:** `interface`, `namespace`

    Python module-level type aliases support both the legacy `Name: TypeAlias = ...`
    form and PEP 695 `type Name[...] = ...` on Python 3.12+ interpreters.
    Alias targets use the existing type renderer; generic names, bounds and
    variadic markers populate `type_parameters` and survive snapshot roundtrips.
    Alias names follow normal module binding invalidation, while their type
    parameters remain local. Existing class/local alias behavior is unchanged.
    Earlier interpreters retain explicit syntax errors for unsupported syntax.

    Imported type aliases used in Python parameter, return and variable annotations
    count as behavioral type references, including nested generics/unions and
    quoted forward expressions. These references preserve import/alias identity
    and lexical shadowing and cover only `type`/`interface` artifacts; they do
    not establish runtime use of functions, classes or attributes. Known
    `typing`/`typing_extensions` Literal arguments and Annotated metadata are
    value positions, not type proof. Forward expressions are parsed without
    evaluation; malformed or unresolved expressions remain unproven. Generic
    parameters and PEP 695 alias bindings retain their own scope.

    Python path-loaded hook references support a bounded standard importlib helper:
    a unique undecorated module-level zero-argument function containing exactly
    spec creation with `importlib.util.spec_from_file_location`, module creation
    with `module_from_spec`, `spec.loader.exec_module(module)`, and return of that
    module. Trusted imported aliases are supported; the runtime module label
    does not identify the source file. Paths may be literal Python file paths or
    `Path(__file__)` with argument-free `resolve()`, `parent`, constant `parents`
    indexing and literal `/` joins, optionally via an unchanged module root
    constant. Helper globals determine loader/path identity independently of
    caller-local names. Ancestry is anchored to an absolute source path and must
    remain inside the project. Rebound or globally writable `__file__`, loader
    and Path imports remain unproven, including multiply-bound imports restored
    after root initialization. Unknown paths, rebinding, decorators and extra
    helper statements remain unproven. Interior-dotted Python filesystem components retain
    exact file-path identity: `gunicorn.conf.py` differs from `gunicorn/conf.py`,
    and `a.b/conf.py` differs from `a/b/conf.py`. Ordinary package identities and
    imports are unchanged, including existing sys.path imports from hidden
    .codex/.claude and hyphenated skill directories without interior dots. A
    leading hidden-directory dot alone keeps its existing identity. No source
    execution or general helper/control-flow
    evaluation occurs during collection. Existing literal `load_module` path
    support keeps its validation rules and uses the same exact file identity.

    Python variadic parameters use starred argument names: `*items` for positional
    variadics and `**options` for keyword variadics. Their annotations describe
    each positional element or keyword value. Snapshot roundtrips retain these
    names, annotations and declaration order; ordinary and starred names remain
    distinct in signature validation. No additional argument schema flags apply.

    Python signature comparison normalizes supported nested pipe unions, Optional
    and Union type positions symmetrically, including generic and Callable
    arguments. Literal strings retain their quotes and remain distinct from
    numeric values; Annotated metadata remains value data. The shared matcher
    retains its existing path for unsupported language syntax, and Python's
    legacy tuple-ellipsis compatibility remains available.

    Python enum artifacts use a deliberately narrow syntactic boundary. A class
    directly subclassing a standard-library `enum.Enum`, `IntEnum`, `StrEnum`,
    `Flag`, or `IntFlag` base validates as one `kind: enum` artifact when the
    base comes from a direct `from enum import ...` or `import enum` statement,
    including aliases. Its class-body member assignments belong to that enum
    artifact and need not be declared separately. For backward compatibility,
    historical snapshots that declare the same enum as a class plus member
    attributes continue to validate. Indirect custom enum inheritance and
    dynamic base expressions remain ordinary class contracts.

  * **Context-Aware Validation Modes**
    The structural validator operates in two modes based on the manifest's intent, providing a balance between strictness and flexibility:

      * **Strict Mode (for `creatableFiles`):** The implementation's public artifacts must *exactly match* `expectedArtifacts`. This prevents AI code pollution in new files.
      * **Permissive Mode (for `editableFiles`):** The implementation's public artifacts must *contain at least* `expectedArtifacts`. This allows for iterative changes to existing files.

  * **Prescribed Architectural Patterns**
    To enable the necessary isolation, projects following MAID must adhere to these patterns:

      * Hexagonal Architecture (Ports & Adapters)
      * Dependency Injection (DI)
      * Single Responsibility Principle (SRP)

-----

##### **Compiler-backed TypeScript Return Contracts**

Implementation validation can verify a declared return type when a named
TypeScript function omits its source annotation. Syntax mode is the default:
missing annotations continue to produce the existing `E304` warning, and no
return-proof compiler request is made.

Enable compiler mode in the project's `.maidrc.yaml`:

```yaml
typescript_return_contracts:
  mode: compiler
  tsconfig: tsconfig.app.json
```

Local Node and a locally installed TypeScript SDK must be available. MAID uses
the existing project/bridge SDK loader and never installs dependencies
automatically. Select the explicit owning config that includes the source file.
For a references-only root `tsconfig.json`, select its app config directly;
MAID does not guess which referenced project owns the file.

For example, this `src/Preview.tsx` function has a destructured argument and an
inferred numeric return:

```tsx
interface Props { value: number }

export function preview({ value }: Props) {
  return value;
}
```

Declare this artifact in the file's manifest contract:

```yaml
- kind: function
  name: preview
  args:
    - name: "{ value }"
      type: Props
  returns: number
```

The exact binding pattern `{ value }` is not a parameter named `props`.
Preserve the collected pattern, including its formatting, for multiline bindings
too. A successful return proof does not remove an `E303` argument
mismatch or a parameter's missing-annotation warning.

The TypeScript checker binds the expected type expression in the original
module scope and checks bidirectional assignability. Display strings are
advisory: an inferred JSX type may display as an absolute import path. For a
React project with the corresponding installed types, an expectation such as
`import("react/jsx-runtime").JSX.Element` resolves semantically without equating
unrelated names that happen to end in `Element`.

Proof follows the effective project `strictNullChecks` setting. With it enabled,
a nullable return must satisfy the nullable contract; with it disabled, the
checker provides the project's existing nullability semantics. Compiler mode
does not impose a stronger nullability guarantee.

Only named, non-overloaded top-level function declarations in `.ts`/`.tsx`
implementation files support inferred-return proofs. Requested unannotated
methods, arrow functions, overloads and `.d.ts` declarations are unsupported.
Top-level `any`, `unknown`, error types, unresolved or malformed expectations,
semantic errors and disabled checking (`noCheck` or `@ts-nocheck`) cannot establish
a proof. The fresh proof program prevents library-check shortcuts from skipping
its target's semantic diagnostics.

A matched proof suppresses only the corresponding missing-return `E304`.
A semantic mismatch produces blocking `E302`; an unavailable or unsafe proof
produces blocking `E309`. Compiler mode never silently falls back to syntax.
An intentional switch to `mode: syntax` restores default annotation checking.
Explicit source return annotations always retain their existing syntactic
comparison, and contracts without a return expectation need no proof.

The checker uses an in-memory source overlay and a fresh program for each file
batch, retaining the existing 5-second request timeout. It emits no JavaScript,
executes no application code and changes no source or config files. Raw
`FoundArtifact.returns` remains absent when the source annotation is absent;
snapshots and other source-based collection retain that same source truth.
Schema and behavioral validation do not run return proofs. `maid validate` and
`maid verify` share this policy through implementation validation; runtime tests
and the other MAID gates remain required.

#### **Advanced Concepts & Future Techniques**

  * **Handling Code Evolution (Migrations, Refactoring & Snapshots)**
    This is a set of strategies to manage the manifest history over the project's lifecycle, ensuring the codebase remains verifiable.

    * **The Merging Validator:** Inspired by database migrations, this validator tool enforces the Verifiable Chronology principle. To validate a file, it finds all "active" manifests in its history, merges their `expectedArtifacts` into a single, comprehensive list, and performs a strict validation against the current state of the implementation code.

    * **Handling Refactoring with `supersedes`:** To handle breaking changes without violating immutability, a new manifest can formally supersede an old one. It uses the optional `supersedes` property (an array of manifest paths). The Merging Validator is smart enough to ignore any manifest that has been superseded, allowing the contract to evolve. Superseded manifests are considered "dead" for validation but remain as an immutable part of the project's audit log.

      **Important:** When a manifest is superseded, it is completely excluded from MAID operations:
      - The validator (`maid validate`) ignores superseded manifests when merging manifest chains
      - The test runner (`maid test`) does NOT execute `validationCommand` from superseded manifests
      - Superseded manifests serve as historical documentation only—they are archived, not active

    * **Refactoring Private Implementation (No Manifest Required):** MAID provides flexibility for refactoring private implementation details without requiring new manifests. If a change only modifies private code (functions, classes, or variables with `_` prefix) and doesn't introduce new public APIs or change existing public interfaces:

      **When No New Manifest Is Needed:**
      - The change only affects private implementation (no new public methods/classes)
      - The public API remains unchanged (no changes to public function signatures, class interfaces, or module exports)
      - Internal logic improvements, bug fixes, or code quality enhancements

      **Process:**
      1. **Do NOT create a new manifest**
      2. **Update the tests** of the existing latest manifest for the file being edited
      3. Add test cases to cover the new behavior, bug fix, or enhancement
      4. Ensure all existing tests continue to pass
      5. Run validation to confirm the existing manifest still validates correctly

      **Example:**
      - File `utils.py` has manifest `task-014-validation-command-utils.manifest.json`
      - You need to fix a bug in private function `_extract_from_list_command()` to support vitest test runners
      - **Action**: Update `tests/test_task_014_validation_command_utils.py` with vitest test cases
      - **Do NOT**: Create a new manifest like `task-151-support-vitest.manifest.json`

      This approach maintains the audit trail through test updates while avoiding unnecessary manifest proliferation for internal improvements. The existing manifest's tests serve as the documentation of the change.

    * **Consolidated Snapshots:** For mature modules with a long manifest history, `maid chain merge <file>` reports whether the active per-file chain is DEFRAG, LEAN, or BLOCKED. The report consumes current recorded evidence and never runs coverage or knockout inline; missing or stale evidence remains UNKNOWN, and recorded E710 debt blocks behavioral certification and test retirement, not structural snapshotting by itself. `--apply` evaluates structural safety without evidence, materializes one complete snapshot that supersedes the prior chain while refusing artifact loss, and never retires tests. `--all` provides the repository-wide structural sweep. Test retirement is a separate evidence gate: `--verify-equivalence BASELINE_REPORT` requires a complete saved pre-consolidation report, preserves an artifact-level coverage superset and knockout-detection superset, permits consolidated tests to use new nodeids, and fails closed with E715 when proof is incomplete or weaker. See `docs/maid-chain-merge.md`.

    * **Transitioning from Snapshots to Natural Evolution:** Snapshot manifests are designed for "frozen" code—capturing a complete baseline. Once code needs to evolve, you must transition to the natural MAID flow:

      **The Pattern:**
      1. **Snapshot Phase** (Initial state): A snapshot manifest captures the complete public API of a file at a specific point in time
         ```json
         {
           "taskType": "snapshot",
           "expectedArtifacts": {
             "file": "src/service.py",
             "contains": [
               {"type": "function", "name": "existing_func_1"},
               {"type": "function", "name": "existing_func_2"}
             ]
           }
         }
         ```

      2. **Transition Manifest** (First evolution): When the file needs to evolve, create an edit manifest that:
         - Declares ALL current functions (existing + new)
         - Supersedes the snapshot manifest
         - Uses `taskType: "edit"` (not "snapshot")

         ```json
         {
           "taskType": "edit",
           "supersedes": ["task-015-snapshot-service.manifest.json"],
           "expectedArtifacts": {
             "file": "src/service.py",
             "contains": [
               {"type": "function", "name": "existing_func_1"},
               {"type": "function", "name": "existing_func_2"},
               {"type": "function", "name": "new_func"}  // New addition
             ]
           }
         }
         ```

      3. **Future Evolution** (Natural MAID flow): Subsequent manifests only declare new changes:
         ```json
         {
           "taskType": "edit",
           "expectedArtifacts": {
             "file": "src/service.py",
             "contains": [
               {"type": "function", "name": "another_new_func"}  // Only the new addition
             ]
           }
         }
         ```

         With `--use-manifest-chain`, the validator merges all active manifests, so the complete API is validated without needing to update previous manifests.

      **Why This Pattern Works:**
      - Snapshot = baseline for static/legacy code
      - Transition manifest = bridge from frozen state to natural evolution
      - Natural flow = incremental changes leveraging manifest chaining
      - Future manifests can add APIs without touching previous manifests

      **Key Rule:** Once you supersede a snapshot with a comprehensive edit manifest, continue using incremental edit manifests. Don't create new snapshots unless establishing a new "checkpoint" baseline.

  * **File Deletion Pattern**

    When removing a file that was previously tracked by MAID:

    1. **Create a deletion manifest** with `taskType: "refactor"`
    2. **Supersede** the original creation manifest
    3. **Delete** the file, its tests, and any imports
    4. **Validate** the deletion with behavioral tests

    Use status: "absent" in expectedArtifacts to mark the file as deleted.

    **Manifest Structure:**
    ```json
    {
      "goal": "Remove module X as it is no longer needed",
      "taskType": "refactor",
      "supersedes": ["manifests/task-XXX-create-module.manifest.json"],
      "creatableFiles": [],
      "editableFiles": [],
      "expectedArtifacts": {
        "file": "module_x.py",
        "status": "absent",
        "contains": []
      },
      "validationCommand": ["pytest", "tests/test_verify_deletion.py", "-v"]
    }
    ```

    **Validation Requirements:**
    - File no longer exists
    - Test file for original feature is deleted
    - No remaining imports from the deleted module

    **Audit Trail:** The superseded manifest preserves the complete history of when and why the file was created and later removed.

  * **File Rename Pattern**

    When renaming a file tracked by MAID:

    1. **Create a rename manifest** with `taskType: "refactor"`
    2. **Supersede** the original creation manifest
    3. **Use `git mv`** to preserve file history
    4. **Update** manifest to reference new filename
    5. **Validate** the rename with behavioral tests

    **Manifest Structure:**
    ```json
    {
      "goal": "Rename module_old.py to module_new.py for clarity",
      "taskType": "refactor",
      "supersedes": ["manifests/task-XXX-create-module-old.manifest.json"],
      "creatableFiles": ["path/to/module_new.py"],
      "expectedArtifacts": {
        "file": "path/to/module_new.py",
        "contains": [
          {"type": "function", "name": "existing_function"}
        ]
      },
      "validationCommand": ["pytest", "tests/test_verify_rename.py", "-v"]
    }
    ```

    **Validation Requirements:**
    - Old filename no longer exists
    - New filename exists with correct functionality
    - No remaining imports from old module name
    - Git history preserved via `git mv`

    **Key Difference from Deletion:** The `creatableFiles` contains the new filename, and `expectedArtifacts` declares the same public API under the new file location. This maintains continuity of the module's functionality while updating its location.

  * **The "Scaffold and Fill" Pattern**
    A stricter version of the workflow where the Architect Agent not only creates tests but also creates the `editableFiles` with empty function signatures. This reduces the Developer Agent's task to pure implementation.

  * **IDE Integration (The "Guardian Watcher")**
    The structural validator can be integrated into an IDE (e.g., as a VS Code extension). It runs in the background like a linter, providing real-time feedback to the architect during the "Planning Loop" and catching alignment errors the moment they are made.

  * **The Guardian Agent and Self-Healing Codebases**
    For ongoing maintenance, a top-level "Guardian Agent" can run the entire test suite after any change is committed. If a change breaks tests, the Guardian can automatically generate a new manifest to dispatch a fix.

  * **Codebase as a Dependency Graph**
    By analyzing `import` statements, the entire codebase can be mapped as a Directed Acyclic Graph (DAG). This allows the system to automatically identify all necessary `readonlyFiles` for a given task and run tasks in parallel.
