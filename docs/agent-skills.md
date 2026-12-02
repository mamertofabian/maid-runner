# Agent Skills for MAID Workflow

## Overview

AI agent skills operationalize the MAID methodology across the complete
development lifecycle. Each skill is a self-contained prompt definition that
guides an AI agent through a specific phase of contract-driven development.

### Core Skills

| Skill | Phase | Question It Answers |
|-------|-------|---------------------|
| `maid-planner` | Create | "What are we building?" |
| `maid-implement-draft` | Resume | "Continue this draft through lock, promote, implement, and Outcome." |
| `maid-plan-review` | Review | "Is the contract ready?" |
| `maid-implementer` | Execute | "Make it work." |
| `maid-implementation-review` | Review | "Did implementation stay in scope?" |
| `maid-evolver` | Evolve | "We need to change the plan." |
| `maid-auditor` | Verify | "Did anything break?" |
| `maid-incident-logger` | Learn | "Is this a reusable workflow lesson?" |

### Lifecycle

```
maid-planner    →  maid-implement-draft  →  maid-implementer    →  maid-auditor
    │                    │                         │                    │
    │                    │                         │                    └── regression detected
    │                    │                         │                        │
    │                    └───────────┐             └───────────┐            ▼
    │                                ▼                         ▼      maid-evolver
    └────────────────────────────  evolve ──────────────────────────────┐
                    ▲                                                   │
                    └───────────────────────────────────────────────────┘
                              repeat
```

`maid-implement-draft` is the receiving skill for planner Planning Handoff
Mode and for any session that starts from `manifests/drafts/*.manifest.yaml`.
It hardens tests, locks, and promotes, then delegates to `maid-implementer`.
Already-promoted contracts skip it and start at `maid-implementer`.

After `maid-implementer` completes validation and implementation review, the
handoff should include explicit Outcome capture when the schema is available.
The canonical guidance is
[`docs/manifest-outcome-records.md`](manifest-outcome-records.md): Outcome is
completion metadata, not a substitute for behavioral tests, declared artifacts,
validation commands, supersession, or implementation review.

## Edit-Time Scope Lifecycle

Implementation sessions that start from a promoted draft should make the active
manifest visible to hook integrations. Run this after `maid manifest promote`:
`maid task start manifests/<slug>.manifest.yaml` before implementation edits.
After implementation review and Outcome capture, run at handoff:
`maid task stop` to clear the active task pointer.

Editor hooks and managed agent payloads may call `maid hook scope-check` before
write/edit operations. Interactive sessions use the default fail-open policy:
missing active-task state and internal hook errors allow the edit so a broken
hook does not block the editor. Locked-down autonomous loops should pass `--strict`
to deny both no-active-task and internal-error outcomes. While a task is active and its
manifest loads from the project root's `manifests/` directory, paths that resolve outside the
project root are allowed with reason `outside-project-root` in both modes,
because no repository manifest governs them.

`maid init` installs the hook wiring through managed payloads. Claude PreToolUse settings handle write/edit tool events
with `maid hook scope-check --stdin --format claude`, which prints nothing on allow
and blocks with exit 2 on deny.
Antigravity `.agents/hooks.json` wires `maid hook scope-check --stdin --format antigravity` for Antigravity write/edit tools;
it returns a `deny` decision for out-of-scope writes and no decision otherwise, so
Antigravity's own write review still applies.
Cursor `hooks.json` and Codex managed `AGENTS.md` guidance cover pre-edit scope
checks. When both Codex and Antigravity are installed, `AGENTS.md` carries one
combined MAID block with guidance for each tool.

The hook is advisory edit-time infrastructure. maid verify changed-scope checks remain the authoritative handoff evidence.
Hook decisions add no `ErrorCode` entries.

## Outcome-Aware Skill Lifecycle

Outcome records are deterministic manifest data. They are learned and recalled
through explicit MAID commands, not inferred from agent memory. Skills may use
`maid learn`, `maid recall`, and `maid insights` to gather historical evidence
for the next contract, but recalled lessons do not replace behavioral tests,
declared scope, validation, or review.

| Role | Outcome use |
|------|-------------|
| `maid-planner` | Run `maid learn` when the index is stale, or once when it is missing. If no completed Outcome records exist, skip recall and report that no advisory history is available. For drafts, `maid recall --for-manifest <draft>` is only a query builder for related completed Outcomes, not a lookup for an Outcome on the unimplemented draft itself. |
| `maid-implement-draft` | Recall related lessons before promotion and treat them as historical context for tests, implementation approach, and review packet quality while staying inside the selected draft. |
| `maid-plan-review` | Check whether relevant recalled evidence informed the draft when available, without making recall an automatic approval or rejection rule. |
| `maid-implementer` | Consult recalled Outcome records when choosing focused tests and code patterns, including before promoting the selected draft, while staying inside the approved manifest scope. |
| `maid-implementation-review` | After the review verdict is ready, check whether the completed manifest needs an `outcome:` record backed by validation and review evidence. |
| `maid-runner-draft-implement` | Recall related lessons before promotion and treat them as historical context for tests, implementation, and review packet quality. |
| `maid-runner-self-improvement` | Use `maid insights` to route recurring Outcome lessons into the appropriate future draft queue. |

The deterministic commands are promoted in the 047 Outcome-learning sequence:
`maid learn` builds the index, `maid recall` searches it, and `maid insights`
aggregates recurring patterns. If a downstream project has not promoted those
commands yet, skill text must describe their use as future-facing command
guidance until deterministic command support is promoted.

Learning evidence digestion is the phase-specific step that turns retrieved
Outcome evidence into current decisions. Agents should name applicable lessons,
name rejected stale or irrelevant lessons with reasons, and state what changed because of the evidence. The influence should stay concrete: manifest scope,
behavioral tests, temptations, or open questions during planning; review
findings, approval questions, or requested revisions during plan review;
focused tests, implementation approach, or risk controls during
implementation; and review focus, Outcome capture, or follow-up work during
implementation review.

To intentionally include instructive failed or abandoned Outcome lessons,
refresh the index with
`maid learn --include-status completed --include-status abandoned` before
recall. This is an opt-in failure-lesson path. The completed-only default
remains unchanged, and learned, recalled, aggregated, or digested Outcome
evidence does not replace behavioral tests, declared scope, validation, review,
or any approval, promotion, done, or review gate.

---

## Tool Packaging

The canonical, versioned Claude Code skill copies live in this repo under
`.claude/skills/`. The repo-owned Codex skill copies live under
`.codex/skills/`.

The skill payload is:

- `SKILL.md` — the trigger metadata plus the operating procedure
- Optional `scripts/`, `references/`, or `assets/` only when the workflow genuinely needs them

### Recommended Distribution Pattern

1. Edit the source-of-truth skill under `.claude/skills/<name>/` or `.codex/skills/<name>/`
2. Keep `SKILL.md` focused on the reusable procedure, not tool-specific UI metadata
3. Copy the skill folder into the generated package payload with `scripts/sync_claude_files.py` or `make sync-agent-payloads`

### Current MAID Skill Distribution

The current MAID skill distribution installed by `maid init --tool claude`
places the MAID-only skill set into a target repository under `.claude/skills/`:
`maid-planner`, `maid-plan-review`, `maid-implement-draft`, `maid-implementer`,
`maid-implementation-review`, `maid-evolver`, `maid-auditor`, and
`maid-incident-logger`. The Claude repo-level payload is generated from
`.claude/skills/` into `maid_runner/claude/` by `scripts/sync_claude_files.py`.

The Codex distribution installed by `maid init --tool codex` places the same
generic MAID workflow and audit skills into `.codex/skills/`: `maid-planner`,
`maid-plan-review`, `maid-implement-draft`, `maid-implementer`,
`maid-implementation-review`, `maid-evolver`, `maid-auditor`,
`maid-incident-logger`, `maid-outcome-enrich`, and `maid-run-review`. The
Antigravity distribution installed by `maid init --tool antigravity` places the
same generic skill set into `.agents/skills/` (generated from canonical
`.claude/skills/` with an Antigravity `invoke_subagent` overlay for
`maid-implementation-review`) plus a merged `.agents/hooks.json` PreToolUse
scope-check hook and shared `AGENTS.md` guidance. The Claude
and Codex distributions ship the same skill set with the same skill bodies; the
only intended differences are tool-specific reviewer-subagent mechanics and the
pre-edit scope-check guidance that Claude receives through `.claude/settings.json`
hooks instead of prose. Repo-internal maid-runner skills remain packaged for this
repository's own tooling but are excluded from the distributable list. Skill-local
agent metadata under `agents/` is copied with distributable skills and listed in
the generated `maid_runner/codex/manifest.json` for stale-file pruning.

`maid-outcome-enrich` ships through both Claude and Codex init payloads. It is
the AI-calling counterpart to the deterministic `maid enrich` command: the
runner emits the bounded prompt corpus, validates a candidate digest, and
renders advisory markdown, while the skill owns local-first model generation,
cloud privacy disclosure, and validate-as-hard-stop regeneration guidance.

`maid-run-review` ships through both Claude and Codex init payloads. It is the
AI-calling counterpart to deterministic `maid evaluate run|prompt|validate|render`:
the runner emits bounded run evidence, validates a candidate review, and renders
labeled advisory markdown, while the skill owns model generation, cloud privacy
disclosure, and the advisory-never-gate workflow.

`maid-implement-draft` ships through both Claude and Codex init payloads. It is
the receiving skill for planner Planning Handoff Mode: harden a
`manifests/drafts/*.manifest.yaml` child, lock, promote, then delegate to
`maid-implementer` and `maid-implementation-review`. It does not replace those
phase skills, and it is not the repo-internal draft-implement wrapper.

The planner, implementer, implementation-review, and repo-internal
draft-implement skills now carry shared review-convergence guidance: dedicated
test files for multi-manifest sessions, single-pass exhaustive findings,
blocking-versus-advisory classification, verdict-neutral full-delta reviewer
packets, issue-driven continuation while actionable findings remain, batched
fixes, and task-scoped inner-loop verification. Reviewer prompts never carry
prior findings, fix lineage, round state, or approval-oriented framing;
convergence remains the coordinator's post-review decision. Changes to init-distributed
skills require `scripts/sync_claude_files.py` (or `make sync-agent-payloads`)
to re-render both tool payloads and an `INSTRUCTION_PAYLOAD_VERSION` bump so
downstream `maid init --check` reports stale guidance.

---

## Skills

### maid-planner

**Location:** `.claude/skills/maid-planner/SKILL.md`

**Purpose:** Replace free-form markdown planning with machine-checkable manifest contracts.

**Workflow:**
1. Analyze the project (structure, existing manifests, tests, conventions)
2. Ask up to 5 clarifying questions
3. Draft a manifest in `manifests/<slug>.manifest.yaml`
4. Draft behavioral tests that USE every declared artifact
5. Run `maid validate --mode behavioral` — iterate until it passes
6. Present for user approval

**Key insight:** The plan IS the contract. No translation step. The manifest is structured (YAML with JSON Schema), machine-validatable, and durable (checked on every future validation run).

**Works for:** Greenfield projects (new files, `files.create`) and brownfield projects (existing files, `files.edit` + `files.read`). The planner analyzes what exists and declares the delta.

---

### maid-implement-draft

**Location:** `.claude/skills/maid-implement-draft/SKILL.md`

**Purpose:** Resume a `manifests/drafts/*.manifest.yaml` child through hardening,
lock, promotion, implementation, review, and Outcome capture.

**Workflow:**
1. Inspect the selected draft and recall related Outcomes
2. Write or update behavioral tests and confirm the red phase
3. Run `maid validate --mode behavioral` and `maid-plan-review`
4. `maid plan lock` the draft, then `maid manifest promote`
5. `maid task start`, then implement with `maid-implementer`
6. Review with `maid-implementation-review`, capture Outcome, `maid learn`,
   `maid task stop`

**Key insight:** This is a coordinator. Already-promoted contracts use
`maid-implementer`. Do not manually move draft files.

---

### maid-implementer

**Location:** `.claude/skills/maid-implementer/SKILL.md`

**Purpose:** Implement code against an approved manifest, following the behavioral tests as the primary guide.

**Workflow:**
1. Load the approved manifest (read-only — never modify during implementation)
2. Load all `files.read` dependencies — this is the complete context
3. Implement against the behavioral tests (not the manifest directly)
4. Run `maid validate --mode implementation` (structural check)
5. Run `maid test --manifest <slug>` (behavioral check)
6. Iterate until both pass
7. Optional refactoring (private code only, no manifest change needed)
8. Run full integration validation: `maid validate` + `maid test`
9. Before handoff, run the branch scope gate:
   `maid verify --base-ref <parent-branch>` or
   `maid verify --since <task-start-commit>`

**Key rules:**
- Only load files declared in the manifest. Never touch unlisted files.
- If the manifest is wrong, stop — do not work around it.
- Private implementation is free. Public API is frozen to the manifest.
- `maid verify` runs changed-scope by default. Agents must supply a real
  baseline for branch handoff so committed task changes cannot be hidden in
  `files.read`.
- Do not invent a default baseline. Use `--since`, `--base-ref`, or an
  unambiguous `metadata.maid_task_base`; otherwise the gate must fail closed.
- Use `--no-changed-scope` only when intentionally running a non-handoff
  verification, and call that out in the handoff notes.

**Error recovery paths:**
- **Manifest is wrong:** Stop, flag it, suggest `maid-planner` revision
- **Tests are wrong:** Stop, flag them, suggest `maid-planner` revision
- **Missing prerequisite:** `git stash` → fix prerequisite (separate manifest) → `git stash pop` → continue

---

### maid-evolver

**Location:** `.claude/skills/maid-evolver/SKILL.md`

**Purpose:** Intentionally change an existing manifest contract — rename, modify, remove, or split artifacts.

**Core decision: chain merge vs. supersede.**

| Change Type | Path | Old Manifest | New Manifest Declares |
|-------------|------|-------------|-----------------------|
| Add new artifact | Chain merge | Stays active | Only the new artifact |
| Add optional arg (backward compatible) | Chain merge | Stays active | Updated signature |
| Rename artifact | Supersede | Archived | ALL current artifacts |
| Change signature (breaking) | Supersede | Archived | ALL current artifacts |
| Remove artifact | Supersede | Archived | ALL remaining artifacts |
| Move between files | Supersede | Archived | ALL artifacts at new location |

**Decision rule:** If the old artifact must stop existing, you MUST supersede. Chain merging is additive only — it combines artifacts from all active manifests. It cannot remove or rename.

**Supersede consequences (must be understood before proceeding):**
1. The old manifest is completely excluded from validation
2. The old manifest's `validate` commands stop running
3. The new manifest must declare the COMPLETE current state (transition pattern)
4. The new manifest's `validate` commands must cover all behavioral tests
5. Dependent manifests may need updating

**Workflow:**
1. Identify the affected manifest: `maid manifests <file-path>`
2. Classify the change (addition vs. alteration)
3. Create new manifest (chain merge or supersede)
4. Update behavioral tests
5. Check dependent manifests: `maid coherence`
6. Validate: structural, behavioral, integration, coherence

---

### maid-auditor

**Location:** `.claude/skills/maid-auditor/SKILL.md`

**Purpose:** Audit the entire codebase against all active manifests to detect regressions, broken contracts, and architectural drift.

**Read-only skill.** Never modifies code, manifests, or tests.

**Workflow:**
1. Run full validation sweep: `maid validate`, `maid test`, `maid coherence`
2. Analyze results for each manifest:
   - **TRACKED** — validates, tests pass, contract healthy
   - **REGRESSION** — was valid before, now fails, code broke a past contract
   - **PENDING** — manifest exists, implementation incomplete
   - **DRIFT** — code changed without manifest update
   - **SUPERSEDED** — archived, not checked
3. Check file tracking: UNDECLARED, REGISTERED, TRACKED
4. Generate audit report with prioritized recommendations

**Usage patterns:**
- **Before release:** "Are we clean?" — full audit, ship if green
- **After large refactor:** "Did I break anything?" — focused regression check
- **Periodic health check:** "How's MAID coverage?" — trend data over time
- **Brownfield onboarding:** "How much is covered?" — UNDECLARED → TRACKED progress

**Key insight:** Manifests are durable regression detectors. Unlike markdown plans that decay, a manifest declared last week still validates against today's code. Every `maid validate` checks that statement against reality.

---

## Lessons Learned

### The Adoption Bottleneck

**Problem:** The original MAID workflow asked users to commit to an entire methodology before seeing value. "Learn MAID, write manifests, follow the workflow" is a high barrier.

**Solution:** Start with planning. AI agents already produce plans before coding. The skill replaces unstructured markdown plans with structured manifest plans. The user gets better planning immediately — the methodology reveals itself through use, not through documentation.

**Principle:** People adopt tools that improve their current workflow, not methodologies they must learn first.

---

### Manifests Are Durable, Markdown Is Disposable

**Problem:** Traditional markdown plans are written once and never checked again. They decay the moment the code changes.

**Solution:** Manifests are validated on every `maid validate` run. A manifest declared last week serves as a regression detector today. If someone renames a method, the manifest catches it — it checks the AST, not a human's memory.

**Principle:** A contract that isn't enforced is not a contract. Machine-checkable > human-readable for durability.

---

### Behavioral Tests Define the Boundary

**Problem:** Without behavioral tests, the manifest only declares structure (what exists) but not behavior (what it does). The AI agent has freedom but no guidance.

**Solution:** The planner skill produces both the manifest AND behavioral tests. The behavioral validation (`--mode behavioral`) verifies that tests actually USE every declared artifact via AST analysis. If the manifest declares `AuthService.login()` but no test calls it, validation fails.

**Principle:** Structure without behavior is a skeleton. Behavior without structure is ungrounded. Both are required.

---

### Chain Merge Is Additive, Supersede Is Replace

**Problem:** Not all changes are equal. Adding a method is cheap; renaming one is expensive. The methodology needed to distinguish between them.

**Solution:** The evolver skill classifies every change:
- **Additions** (new artifacts, backward-compatible changes) use chain merge — cheap, old contract stays alive
- **Alterations** (renames, removals, breaking changes) use supersede — expensive, old contract dies, complete state must be declared

**Principle:** The right tool depends on the change. One size does not fit all.

---

### Supersede Has a Cost

**Problem:** Superseding a manifest kills its regression detection. The old tests stop running. The old structural checks stop executing.

**Solution:** The evolver skill makes this cost explicit before proceeding. The user must understand that superseding replaces the entire contract for that file, and the new manifest must be comprehensive.

**Principle:** Every architectural decision has a cost. Make it visible.

---

### Brownfield Onboarding Is Incremental

**Problem:** The original approach assumed full project coverage from the start. Brownfield projects resist big-bang migration.

**Solution:** Each manifest covers one slice. That slice is protected forever. Over time, coverage grows. The auditor reports progress (UNDECLARED → REGISTERED → TRACKED). No big-bang needed.

**Principle:** Incremental adoption beats all-or-nothing. Each manifest adds value immediately, not at the end.

---

### Error Recovery Must Be Explicit

**Problem:** AI agents tend to work around problems rather than stopping. A wrong manifest leads to wrong code, which leads to wrong tests, which creates an illusion of correctness.

**Solution:** The implementer skill has explicit stop conditions: wrong manifest → stop, wrong tests → stop, missing prerequisite → stash and fix separately. Never work around a broken contract.

**Principle:** A broken contract upstream corrupts everything downstream. Stop early.

---

## Remaining Gaps

### 1. Multi-Manifest Coordination

**Gap:** When a single change affects multiple manifests (e.g., renaming a type used across 5 modules), the evolver skill handles one manifest at a time. Coordinating multiple supersede operations in the right order requires manual orchestration.

**Potential solution:** A batch evolution mode that identifies all affected manifests and proposes a supersede order based on dependency analysis. The coherence engine's dependency check could generate this order automatically.

**Priority:** Medium — affects large refactors but not daily work.

---

### 2. Behavioral Test Generation Quality

**Gap:** The planner skill asks the AI to write behavioral tests, but the quality depends on the AI's judgment. Tests that are too narrow constrain implementation unnecessarily. Tests that are too broad miss edge cases.

**Potential solution:** A test quality heuristic — e.g., minimum test count per artifact, edge case coverage checklist, mutation testing integration. The `docs/unit-testing-rules.md` provides guidelines but not enforcement.

**Priority:** Medium — affects the reliability of the behavioral contract.

---

### 3. Manifest Diff Visualization

**Gap:** When the evolver supersedes a manifest, there is no visual diff showing what changed between the old contract and the new one. The user must read both manifests and compare mentally.

**Potential solution:** A `maid diff <old-manifest> <new-manifest>` command that shows artifact-level changes (added, removed, modified). This would make the cost of supersede visible at a glance.

**Priority:** Low — useful but not blocking.

---

### 4. Cross-Language Evolution

**Gap:** The skills assume a single-language project. A project with both Python backend and TypeScript frontend may need coordinated manifests across languages. A renamed API endpoint affects both the Python route handler and the TypeScript client.

**Potential solution:** Cross-language dependency tracking in the coherence engine. When a Python manifest is superseded, flag TypeScript manifests that import from it.

**Priority:** Low — multi-language projects are a smaller segment.

---

### 5. Skill Integration with Specific AI Tools

**Gap:** The skills are written as generic prompt definitions. They work with any AI agent that reads markdown, but integration with specific tools (Claude Code skills, Cursor rules, Copilot custom instructions) may require format adaptation.

**Potential solution:** Tool-specific wrappers or adapters that translate the skill format. For example, a `.clinerules` file for Cline, a `.cursor/rules` file for Cursor, or a pi skill registration.

**Priority:** High — adoption depends on frictionless integration with the user's tool of choice.

---

### 6. Automated Regression Attribution

**Gap:** When the auditor detects a regression, it reports WHICH manifest is broken but not WHAT change caused it. The user must investigate git history manually.

**Potential solution:** Integrate with git blame to attribute the breaking change to a specific commit. `maid audit --blame` could show: "Manifest X broke at commit Y by author Z, changing file W."

**Priority:** Low — useful for debugging but not for the core workflow.

---

### 7. Partial Supersede

**Gap:** Currently, supersede is all-or-nothing. If a manifest declares 10 artifacts and you want to change 1, you must list all 10 in the new manifest. This is the transition pattern requirement, but it creates friction.

**Potential solution:** A `partial-supersede` mode that replaces only specific artifacts while keeping the rest of the old manifest active. The chain merger would understand that artifact A from the old manifest is replaced by artifact A' from the new one.

**Risk:** This complicates the chain merging logic and the validation model. The current all-or-nothing model is simple and correct.

**Priority:** Low — the transition pattern works, it's just verbose.

---

## Skill Locations

```
.claude/skills/
├── maid-planner/
│   └── SKILL.md
├── maid-implement-draft/
│   └── SKILL.md
├── maid-implementer/
│   └── SKILL.md
├── maid-evolver/
│   └── SKILL.md
└── maid-auditor/
    └── SKILL.md
```

## Related Documentation

- `docs/ai-compiler-workflow.md` — ArchSpec + MAID Runner pipeline
- `docs/maid_specs.md` — MAID methodology specification
- `docs/unit-testing-rules.md` — Behavioral test quality guidelines
- `CLAUDE.md` — MAID workflow and key rules for this codebase
