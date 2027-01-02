# MAID Runner

[![PyPI version](https://badge.fury.io/py/maid-runner.svg)](https://badge.fury.io/py/maid-runner)
[![Python Version](https://img.shields.io/pypi/pyversions/maid-runner.svg)](https://pypi.org/project/maid-runner/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI Downloads](https://static.pepy.tech/badge/maid-runner)](https://pepy.tech/project/maid-runner)
[![Monthly Downloads](https://static.pepy.tech/badge/maid-runner/month)](https://pepy.tech/project/maid-runner)

A tool-agnostic validation framework and Python library for the Manifest-driven AI Development (MAID) methodology. MAID Runner validates that code artifacts align with declarative YAML manifests, ensuring architectural integrity in AI-assisted development. Integrates with [ArchSpec](https://archspec.dev) for spec-to-code pipelines.

**[Watch the introductory video](https://youtu.be/0a9ys-F63fQ)**

> [Full AI Compiler workflow guide](docs/ai-compiler-workflow.md)

## Downloads and privacy

As of November 28, 2026, the PyPI public BigQuery dataset records 63,000+
distribution downloads of `maid-runner` since its November 2025 release,
including 2,600+ through standard Python package managers, from 32 countries.
These counts include automated and repeated downloads (CI, mirrors, caches)
and are not unique users or installs. The pepy.tech badges above use their own
counting method, so their totals can differ from these filtered figures.

MAID Runner runs locally and collects no usage telemetry: the CLI does not send
your source code or usage data anywhere.

## Why MAID Runner?

LLMs generate code based on statistical likelihood, optimizing for "plausibility" rather than architectural soundness. Without intervention, this leads to "AI Slop" -- code that is syntactically valid but architecturally chaotic.

**MAID Runner enforces three-stream validation:**
- **Acceptance (WHAT)**: Immutable tests from specifications define system behavior
- **Structural (SKELETON)**: AST-level verification that code matches manifest contracts
- **Unit (HOW)**: Implementation-level tests verify internal correctness

This transforms AI from a "Junior Developer" requiring reactive code review into a "Stochastic Compiler" that translates rigid specifications into implementation details.

> [Full philosophy documentation](docs/maid-philosophy-and-vision.md)

## Supported Languages

| Language | Extensions | Parser | Key Features |
|----------|------------|--------|--------------|
| **Python** | `.py` | AST (built-in) | Classes, functions, methods, attributes, type hints, async/await, decorators |
| **TypeScript/JS** | `.ts`, `.tsx`, `.js`, `.jsx` | tree-sitter | Classes, interfaces, type aliases, enums, namespaces, generics, JSX/TSX; React and Angular through TypeScript-backed parsing |
| **Svelte** | `.svelte` | tree-sitter | Components, props, exports, script blocks, reactive statements |

### Validator Plugins

For language requests, use the validator plugin path instead of adding new
in-tree parsers to this repository. See
[docs/validator-plugin-authoring.md](docs/validator-plugin-authoring.md) for the
plugin contract, `maid_runner.validators` entry-point packaging, conformance
kit usage, `maid validators` audit command, and support boundary.

## Quick Start

**macOS / Linux:**

```bash
curl -LsSf https://maidrunner.dev/install.sh | sh
```

**Windows PowerShell:**

```powershell
irm https://maidrunner.dev/install.ps1 | iex
```

Then, inside your project:

```bash
maid init
maid howto quickstart
```

That is the whole starting path. `maid howto` opens the guided topics, and
each topic ends by pointing at the next one. Adding MAID to a codebase that
already exists starts at [Brownfield Onboarding](#brownfield-onboarding).

<details>
<summary>Alternative installation methods</summary>

Already use uv?

```bash
uv tool install maid-runner
```

Already have Python 3.10+?

```bash
pip install maid-runner
```

Pin an exact release on macOS or Linux:

```bash
curl -LsSf https://maidrunner.dev/install.sh | sh -s -- --version 2.25.0
```

</details>

## Installation

The bootstrap installers use uv internally and install the core Python
validator. For all language and quality extras, use
`uv tool install "maid-runner[all]"`; `typescript`, `svelte`, `quality`, and
`watch` can be selected the same way.

### Claude Code Plugin

```bash
/plugin marketplace add aidrivencoder/claude-plugins
/plugin install maid-runner@aidrivencoder
```

### Multi-Tool Support

```bash
maid init                        # Claude Code (default)
maid init --tool codex           # Codex repo skills
maid init --tool antigravity     # Antigravity (.agents/) skills & hooks
maid init --tool cursor          # Cursor IDE
maid init --tool windsurf        # Windsurf IDE
maid init --tool generic         # Generic MAID.md
```

Fresh Claude Code, Codex and Antigravity installs share ten project skills
under `.agents/skills/`. Add tools one at a time using the commands above
or install all three together. Repeating an installation is safe.

```bash
maid init --tool claude --tool codex --tool antigravity
maid init --check
maid init --uninstall --tool codex --dry-run
```

Commit `.maid/installation.json` alongside the tool manifests, skills and
relative links. Codex and Antigravity may discover the shared skills before
you enable their integrations. Each tool keeps its own hooks and guidance.
Removing one integration keeps skills needed by the others.

Existing per-tool installs retain their layout. Before adding another tool,
back up local edits and preview migration. MAID verifies all participating
tools together and stops on unknown or edited inputs.

```bash
maid init --migrate-skills --dry-run
maid init --migrate-skills
```

See [project skill management](docs/agent-skills.md#current-maid-skill-distribution)
for upgrades, link compatibility and conflict recovery.

### Commit-Time MAID Verification

`maid init` creates or safely updates a MAID-managed block in
`.pre-commit-config.yaml` while it preserves existing hooks, comments,
formatting, and other project configuration. The managed hook runs:

```bash
maid verify --profile pre-commit --since HEAD
```

This generated command requires `maid-runner>=2.25.0`. A newer global init must
not be mixed with a project hook that deliberately resolves an older runner;
refresh the runner used by the hook before regenerating the configuration. The
profile is gate-equivalent to the v2.24 expansion, retained for auditability:

```bash
maid verify --summary --advisory --allow-empty --require-plan-lock --require-red-evidence --fail-fast --no-changed-scope --file-tracking-scope task --plan-lock-scope task --since HEAD
```

MAID provisions the project configuration but does not replace or activate Git
hooks. For a standard pre-commit setup, run `pre-commit install`. If Git
`core.hooksPath` points to a global hook directory, keep that dispatcher and
have it invoke the repository's pre-commit configuration instead of replacing
the global hook.

### Repo-Level Claude Install

Use `maid init --tool claude` inside shared repositories as a repo-level Claude install
for the MAID-only Claude skills, implementation-review agent, and marked
`CLAUDE.md` guidance. Relative directory links under `.claude/skills` expose the
current MAID workflow skills for planning, plan review, implementation,
implementation review, evolution, auditing, and incident logging.

### Repo-Level Codex Install

Use `maid init --tool codex` inside repositories that should receive the
repo-owned Codex MAID skills. It installs `.codex/manifest.json`, the
shared `.agents/skills` payload with skill-local agent metadata, and a marked
MAID Runner section in `AGENTS.md`.

### Repo-Level Antigravity Install

Use `maid init --tool antigravity` inside repositories using Google Antigravity
(CLI `agy`, Antigravity IDE, or Antigravity 2.0 App). It installs
`.agents/manifest.json`, the distributed `.agents/skills` payload, a merged
`.agents/hooks.json` PreToolUse scope-check hook, and a marked MAID Runner
section in `AGENTS.md`.

## CLI Reference

See [semantic verification](docs/semantic-verification.md) for examples of requirements, trust assumptions, exhaustive and generated checks, state transitions, replay and dependent verification.

| Command | Purpose | Key Options |
|---------|---------|-------------|
| `maid validate [manifest]` | Validate manifest against code | `--mode schema\|behavioral\|implementation`, `--artifact-coverage`, `--no-chain`, `--coherence`, `--file-tracking`, `--worktree-scope`, `--changed-scope`, `--json`, `--packet [path]`, `--watch`, `--watch-all` |
| `maid validators` | List discovered validator records for auditability | `--json` |
| `maid test` | Run validation commands from manifests | `--manifest <path>`, `--jobs N`, `--command-timeout SECONDS`, `--watch`, `--watch-all`, `--fail-fast`, `--json` |
| `maid pgtap -- <psql arguments>` | Run a file-backed pgTAP script with MAID-safe red-phase exit semantics | Requires `-f`/`--file`; forces `ON_ERROR_STOP=1`; explicit pgTAP assertion failures exit 1 and infrastructure/setup failures exit 2 |
| `maid verify` | Run the combined done gate | `--profile handoff\|pre-commit\|agent-retry\|deep`, `--summary`, `--obligations <manifest>`, `--strict`, `--advisory`, `--file-tracking-scope repository\|task`, `--plan-lock-scope repository\|task`, `--artifact-coverage`, `--knockout`, `--knockout-limit N`, `--knockout-allow-dirty`, `--require-plan-lock`, `--require-red-evidence`, `--worktree-scope`, `--changed-scope`, `--no-changed-scope`, `--since`, `--base-ref`, `--test-jobs N`, `--test-command-timeout SECONDS`, `--json`, `--packet [path]` |
| `maid obligations <manifest>` | Inspect obligations or a saved verification summary | `--manifest-dir`, `--report <path>`, `--json` |
| `maid replay <counterexample_id>` | Recheck a recorded failure against trusted local code | `--packet <path>`, `--json` |
| `maid assess` | Recommend an advisory verify profile from deterministic change signals | `--since`, `--base-ref`, `--json` |
| `maid plan lock\|revise\|status <manifest>` | Tamper-evident plan locks over a manifest and its behavioral tests | `--legacy-baseline --reason` (tracked legacy lock), `--reason` (revise), `--stash-implementation`, `--preserve-red-evidence`, `--json` (status), `--project-root` |
| `maid task start\|stop\|status` | Manage the active task manifest pointer in `.maid/active-manifest` | `start <manifest-path>`, `status --json` |
| `maid hook scope-check` | Check whether a file path is inside the active task manifest scope | `--path <file-path>`, `--stdin`, `--strict`, `--format default\|antigravity\|claude` |
| `maid benchmark [project ...]` | Run local benchmark timings for MAID validation gates | `--manifest-dir`, `--command-prefix`, `--repeat`, `--json-output`, `--markdown-output`, `--json` |
| `maid incident capture\|update\|list` | Store and review caller-asserted gaming incident records | `capture --manifest <path> --packet <path> --rejected-diff <path> --tags <comma-list>`, `update <incident-path> --chosen-diff <path>`, `list --tag <tag> --json` |
| `maid snapshot <file>` | Generate manifest from existing code | `--output-dir`, `--output`, `--with-tests`, `--force`, `--dry-run`, `--json` |
| `maid snapshot-system` | Aggregate all active manifests | `--output`, `--manifest-dir` |
| `maid bootstrap [directory]` | Bootstrap manifests or rank brownfield coverage work | `--rank`, `--model legacy-v1\|risk-v1`, `--limit`, `--explain`, `--deep`, `--output-dir`, `--exclude`, `--include-private`, `--dry-run`, `--json` |
| `maid learn` | Refresh the deterministic Outcome index | `--manifest-dir`, `--output`, `--include-status`, `--json`, `--quiet` |
| `maid recall` | Search the deterministic Outcome index | `--text`, `--tag`, `--path`, `--artifact`, `--validation-command`, `--manifest-slug`, `--allow-stale-index`, `--json` |
| `maid insights` | Aggregate deterministic Outcome insights | `--index`, `--manifest-dir`, `--allow-stale-index`, `--limit`, `--json` |
| `maid feedback export` | Write explicitly marked Outcome lessons to a local-only MAID Runner feedback bundle | `--index`, `--output`, `--manifest-dir`, `--project-root`, `--allow-stale-index`, `--force`, `--json` |
| `maid feedback aggregate` | Validate and aggregate local MAID Runner feedback bundles into an advisory intake report | `<bundle>...`, `--output`, `--force`, `--json` |
| `maid enrich prompt\|validate\|render` | Build and verify deterministic Outcome enrichment artifacts | `--index`, `--digest`, `--md-output`, `--output`, `--allow-stale-index`, `--json` |
| `maid evaluate run <manifest>` | Report deterministic after-action run evidence; see `docs/run-evaluation.md` | `--project-root`, `--json`, `--quiet` |
| `maid manifests <file>` | List manifests referencing a file | `--manifest-dir`, `--quiet` |
| `maid files` | Show file tracking status | `--manifest-dir`, `--fail-on undeclared\|registered\|scope-only\|any`, `--quiet` |
| `maid graph` | Knowledge graph operations | `query`, `export`, `analyze` |
| `maid coherence` | Run coherence checks | `--checks`, `--exclude`, `--json` |
| `maid schema` | Display manifest JSON Schema | |
| `maid audit supersessions` | Audit supersession artifact preservation | `--manifest-dir`, `--seal`, `--unseal`, `--lock`, `--json`, `--quiet` |
| `maid init` | Initialize MAID in project | `--tool claude\|codex\|antigravity\|cursor\|windsurf\|generic\|auto` |
| `maid howto` | Interactive methodology guide | `--section quickstart\|create\|validate\|workflow\|commands\|brownfield\|snapshot\|migrate\|troubleshooting\|serve` |
| `maid manifest create <file>` | Create manifest for a file | `--goal`, `--artifacts`, `--dry-run` |
| `maid chain log` | Show manifest event log | `--until-seq N`, `--version-tag TAG`, `--active`, `--json` |
| `maid chain replay` | Preview effective artifacts at a point in time | `--until-seq N`, `--version-tag TAG`, `--json` |
| `maid serve` | Run a long-lived validator daemon over a Unix socket | `--socket`, `--pidfile`, `--project-root`, `--client-timeout` |
| `maid daemon ping\|validate\|verify` | Diagnostic client for a running daemon | `--transport auto\|unix\|tcp`, `--runtime-dir`, `--socket`, `--timeout`, `--json` |
| `maid skills install` | Install the user-level `maid-onboard` skill into `~/.claude`, `~/.codex`, and `~/.gemini/config` | `--user`, `--link`, `--target-root <dir>` |

**General exit codes:** `0` = success, `1` = validation failure or internal
error, `2` = usage error. Command-specific contracts can define narrower meanings.
For example, `maid hook scope-check` exits `2` for a denied scope decision.
Use `--quiet` for automation.

### Failure Packets For Agent Retries

Agent retry loops can run gates with packet output:

```bash
maid validate --packet
maid verify --packet
```

Each packet-aware gate writes a failure packet only when the run fails with exit
code 1. A passing run creates no packet at a missing path. If the path already
contains a recognizable MAID packet, the gate safely clears it in place as a
version-1 marker with `exit_code: 0` and empty `manifest`, `diagnostics`, and
`test_output` sections. Consumers must use the gate result and packet
`exit_code`; never infer failure from the packet path's existence. An unsafe
pre-existing destination is preserved, and a passing gate exits 2 because its
requested packet state could not be cleared. Passing `--packet` without a path
uses `.maid/last-failure-packet.json`.

On failure, read the packet before retrying. It includes the failed command,
exit code, project root, failed manifest excerpts, diagnostics with
`next_action`, failed-command output tails, and environment versions. Retry
loops should respect `next_action` kinds, stay within manifest scope, and stop
at the documented attempt bound instead of silently weakening tests or manifests.

## Edit-Time Scope Enforcement

MAID can expose the active implementation contract to editor and agent hooks so
out-of-scope writes are rejected before handoff. After promoting a draft
manifest, start the task pointer:

```bash
maid task start manifests/<slug>.manifest.yaml
```

At handoff, after implementation review and Outcome capture, clear the pointer
idempotently:

```bash
maid task stop
```

The active task resolver uses `MAID_ACTIVE_MANIFEST` first, then the
single-line `.maid/active-manifest` file written by `maid task start`, and then
falls back to no active task. `maid task status --json` reports the resolved
path and whether it came from the environment, the file, or no active task.

Hook integrations call `maid hook scope-check --path <file-path>` or pipe an
agent event object to `maid hook scope-check --stdin` with a JSON
`{"path": "..."}` payload. The command prints one JSON decision object:

```json
{"decision": "allow"|"deny", "reason": "...", "active_manifest": "..."}
```

It exits with exit code 0 for allow, 2 for deny, and 1 for internal errors. With
no active task, the default fail-open policy allows the write with reason
`no-active-task`; broken hook execution also fails open so an interactive editor
is not bricked. Locked-down autonomous loops should pass `--strict`, which
turns both no-active-task and internal-error outcomes into denies.
While a task is active, paths that resolve outside the project root (for
example an agent's plan file in the home directory) are allowed with reason
`outside-project-root` in both modes, because no repository manifest governs
them. The project root is the hook's working directory, and the allow applies
only after the active manifest loads and only when that manifest lies under
the project root's `manifests/` directory. Run from anywhere else, the normal
scope decision applies. Another checkout of the same repository, such as a git
worktree, counts as outside the project root.

With an active task, the hook allows the manifest's `files.create`,
`files.edit`, `files.scope`, and `files.delete` paths, the active manifest file,
declared test files, and paths under `manifests/drafts/`. Other paths are denied with a
reason naming the active manifest and nearby declared scope entries. The hook
is fast advisory infrastructure only: maid verify changed-scope checks remain
the authoritative handoff evidence, and hook decisions do not add `ErrorCode`
entries.

Agent harnesses that interpret a hook's output as a permission decision use a
harness-specific `--format` so an in-scope write never auto-approves the tool
call:

- `--format claude` follows Claude Code's command-hook protocol: allow prints
  nothing and exits 0 (Claude's normal permission flow continues), deny prints
  the reason on stderr and exits 2 (blocks the write), and internal errors print
  the reason on stderr and exit 1 (non-blocking), or 2 under `--strict`.
- `--format antigravity` always exits 0. Deny prints
  `{"decision": "deny", "reason": "..."}`. Fail-open internal errors print only
  `{"reason": "internal-error: ..."}`, and other outcomes print `{}`, because
  Antigravity treats `"decision": "allow"` as an automatic approval that skips
  its own write review. The project root comes from stdin `cwd`, then
  `workspacePaths[0]`, because Antigravity runs hooks from `.agents/`.

Hook wiring is installed by `maid init` payloads. Claude receives PreToolUse settings for write/edit tool events
running `maid hook scope-check --stdin --format claude` (or
`"$CLAUDE_PROJECT_DIR"/scripts/maid ...` when the repository has a
`scripts/maid` launcher). Re-run `maid init --tool claude --force` to migrate
older settings. The `maid` that runs the hook must be at least the version that
wrote it: an older `maid` rejects `--format claude` with exit 2, which Claude
Code treats as a block on every write.
Antigravity receives `.agents/hooks.json` wired to `maid hook scope-check --stdin --format antigravity`.
Cursor receives `hooks.json`, and Codex receives managed `AGENTS.md` guidance
for the same pre-edit decision semantics. Codex and Antigravity share one
managed `AGENTS.md` block that covers every installed tool.

Run `maid howto --section commands` for detailed usage and examples. For common
failure modes, see [docs/troubleshooting.md](docs/troubleshooting.md) or run
`maid howto --section troubleshooting`.

### Common Workflows

```bash
# Validate all manifests (chains enabled by default)
maid validate

# Validate a single manifest
maid validate manifests/add-auth.manifest.yaml

# Validate without chain merging
maid validate manifests/add-auth.manifest.yaml --no-chain

# Validate behavioral tests
maid validate manifests/add-auth.manifest.yaml --mode behavioral

# End the approved planning loop with a tamper-evident plan lock
maid plan lock manifests/add-auth.manifest.yaml

# Validate with coherence checks
maid validate --coherence

# TDD watch mode (single manifest)
maid test --manifest manifests/add-auth.manifest.yaml --watch

# Multi-manifest watch (entire codebase)
maid test --watch-all

# Run all validation commands
maid test

# Branch handoff gate for humans, CI, and AI agents
maid verify --base-ref <parent-branch>

# Compact handoff output; use --advisory on brownfield trees when warnings
# should be reported without failing verification stages
maid verify --summary
maid verify --summary --advisory

# Implementation handoff gate requiring the approved plan lock and red phase
maid verify --require-plan-lock --require-red-evidence

# The same gate by name; --profile handoff expands to
# --summary --require-plan-lock --require-red-evidence, and the applied
# profile and its flags are reported in the output
maid verify --profile handoff
maid assess --base-ref origin/main

# Opt-in Python-only constraint evidence gates for high-risk review
maid validate --artifact-coverage manifests/add-auth.manifest.yaml
maid verify --artifact-coverage --knockout

# Brownfield onboarding: prioritize incomplete coverage before adding contracts
maid bootstrap --rank --model risk-v1 --limit 20

# Draft a manifest from one implemented change; choose exactly one baseline
maid manifest from-diff --since <commit> --slug describe-the-change
maid manifest from-diff --base-ref <parent-branch> --slug describe-the-change
maid manifest from-diff --worktree --slug describe-the-change

# JSON output for CI/CD
maid validate --json

# Audit supersession drops and seal current legacy drops
maid audit supersessions --manifest-dir manifests --json
maid audit supersessions --manifest-dir manifests --seal
```

### Plan Locks And Red-Phase Evidence

`maid plan lock <manifest>` seals the approved manifest and its behavioral test
files after the planning loop passes behavioral validation and the user approves
the plan. `maid plan revise <manifest> --reason "<text>"` records intentional
plan changes with a required reason, and `maid plan status <manifest>` reports
lock state, hash matches or mismatches, and red evidence.

If implementation review adds or tightens behavioral tests after implementation
is already present, use `maid plan revise <manifest> --reason "<text>"
--stash-implementation`. The command stashes only declared non-test
implementation files, leaves the revised manifest and behavioral tests in
place, captures fresh red evidence, restores the implementation changes, and
saves the revised lock only when the evidence is valid red.

Red-phase evidence uses exit-code-only classification: pytest exit 1 is valid
red, exits 2/3/4/5 are invalid, and exit 0 means the tests already pass and are
not red. `maid plan lock --no-run` records `red_evidence: null`.

For a completed tracked manifest that predates plan locks, use `maid plan lock
<manifest> --legacy-baseline --reason "<text>"`. This records a separate,
auditable green legacy baseline while leaving `red_evidence: null`; it never
claims that historical red evidence exists. The migration is accepted by the
strict red-evidence gate only after MAID verifies that the manifest existed at
Git HEAD, no implementation or test paths are dirty, its artifact/file contract
is unchanged, prior validate argv is retained or extended only with discovered
behavioral-test paths after a non-option token, current validation is green, and validation did not
mutate contract files. The new lock is published exclusively, so validation or
a concurrent process cannot overwrite the destination during evidence capture.

Plan-lock enforcement is opt-in. The implementation handoff command
`maid verify --require-plan-lock --require-red-evidence` scopes requirement
errors to the task window: E700 PLAN_LOCK_MISSING, E704
RED_PHASE_EVIDENCE_MISSING, and E705 RED_PHASE_EVIDENCE_INVALID apply to active
manifests whose manifest file changed in the verify run. E704 also applies when
an in-scope manifest has no plan lock under `--require-red-evidence`. Integrity
errors apply regardless of task-window scope: E701
BEHAVIORAL_TEST_MODIFIED_AFTER_LOCK, E702
MANIFEST_CONTRACT_WEAKENED_AFTER_LOCK, E703 PLAN_LOCK_STALE, and E706
PLAN_LOCK_UNREADABLE.

### Constraint Evidence Gates

`maid verify --artifact-coverage` and `maid validate --artifact-coverage` run
the manifest's pytest-based `validate:` commands under coverage.py and fail
when a declared Python public function, method, or class body is never executed
by the tests. The gate is opt-in and Python-only. Attribute artifacts are
excluded, and a class passes when any declared method on the class executes.
Install the optional quality extra with `maid-runner[quality]`; requesting the
gate without that extra fails closed with `E307` semantics instead of silently
skipping the evidence check. Artifact-coverage subprocesses have a finite
15-minute default that repositories can adjust with a positive number of
seconds in `.maidrc.yaml`:

```yaml
artifact_coverage:
  timeout_seconds: 900
```

`maid verify --knockout` is an opt-in Python-only gate that replaces each
declared public function or method body with
`raise NotImplementedError("maid-knockout")`. Detection requires the command to
pass before mutation, fail with the mutant, and pass after verified restoration;
a baseline or restored-control failure is `E712`, not detection. During deep
verification, complete runtime evidence may select executing pytest nodes for
positive proof. Incomplete, ambiguous, collection/fixture, source-inspection,
or subprocess evidence falls back to the original exact command. Use
`--knockout-limit` to bound the artifact count. Every declaration now runs in a
fresh materialized current-byte project snapshot with independent Git metadata,
so dirty and relevant untracked inputs are preserved without rewriting the
checkout. `--knockout-allow-dirty` remains parseable as a deprecated no-op.
Snapshot creation, environment binding, cleanup, or source-repository identity
uncertainty fails closed with `E712`. Knockout remains sequential in manifest
declaration order and is not full mutation testing.

### CI/CD Integration

<!-- _ci_cd_integration_entrypoint -->

Use [CI/CD Integration](docs/ci-cd-integration.md) for GitHub Actions, GitLab
CI, Jenkins, CircleCI, and generic pipeline examples that run `maid verify`,
`maid test --json`, and publish `.maid/` JSON reports. GitHub users can also
start from the dedicated [GitHub Actions guide](docs/github-actions.md).

### File Tracking

When validating with manifest chains (default), MAID Runner reports file compliance status:

- **UNDECLARED**: Files not in any manifest (no audit trail)
- **REGISTERED**: Files tracked but incomplete (missing artifacts/tests)
- **SCOPE_ONLY**: Files writable through `files.scope` without an artifact contract
- **TRACKED**: Files with full MAID compliance

`files.scope` is write authorization, not proof of artifact coverage. Scope-only
files remain valid for route wiring, configuration, generated derivatives, and
other implementation surfaces without stable public artifacts, but they appear
in their own inventory bucket. Use `maid files --fail-on scope-only` or
`maid verify --fail-on-scope-only` when a repository or CI boundary requires
every production file to have an artifact contract. `maid files --fail-on any`
also includes scope-only files.

During normal verification, repository-wide file tracking remains the default
for `maid verify`. During incremental brownfield adoption, scope only the
verify file-tracking stage to an explicit task window:

```bash
maid verify --file-tracking-scope task --base-ref <parent-branch>
maid verify --file-tracking-scope task --since <task-start-commit>
```

Task scope still blocks changed undeclared or weakly registered production
files; it only omits untouched historical inventory from that verify stage.
Use `maid files` whenever you need the full repository inventory. The
`--advisory` and `--no-changed-scope` options do not disable file tracking.

### Changed-Scope Handoff Gate

`maid verify` runs changed-scope by default. Use it at branch handoff, review,
and CI boundaries to close the loophole where a file changed during the task is
listed only under `files.read` after the edit has already been committed.
Callers must opt out explicitly with `--no-changed-scope`.

Recommended branch review command:

```bash
maid verify --base-ref <parent-branch>
```

Use `--base-ref` for stacked branches because MAID compares from
`git merge-base <parent-branch> HEAD` to the current working tree. Use
`--since <commit-ish>` when the exact task baseline is known:

```bash
maid validate --changed-scope --since <task-start-commit>
maid verify --since <task-start-commit>
```

The baseline can also be recorded in active manifests:

```yaml
metadata:
  maid_task_base: <task-start-commit>
```

When `maid verify` runs without `--since`, `--base-ref`, or an unambiguous
`metadata.maid_task_base`, MAID fails closed with `E115` instead of guessing
`main`, `master`, `dev`, `development`, or a remote branch. Git does not retain
a reliable branch-origin fact after rebases and merges, and a default commit
count can miss task changes, so the baseline must be real evidence supplied by
the caller or manifest. `files.read` never grants write permission; changed
source files must be declared in `files.create`, `files.edit`, `files.scope`,
or `files.delete`. Use `files.scope` for changed route-wiring or prop-only
files without public artifact contracts, including Svelte route files whose
behavior is covered through tests but whose local state and handlers should not
be declared as public artifacts. Use `--include-tests` when the handoff should
also enforce changed test files.

Use `--worktree-scope` for fast live checks of uncommitted local changes. Use
`maid verify` for branch handoff because changed-scope checks committed,
staged, unstaged, and untracked files since the task baseline by default. Use
`maid validate --changed-scope` only when you want the lower-level validate
command to run the same gate explicitly.

### Brownfield Onboarding

Brownfield entry: prioritize coverage risk, then generate reviewed drafts per change.

For existing projects, start with a ranked adoption pass instead of bulk
snapshotting every file:

```bash
maid bootstrap --rank --model risk-v1 --limit 20
maid bootstrap --rank --model risk-v1 --explain src/auth/session.py
maid bootstrap --rank --model risk-v1 --json
```

The deterministic `risk-v1` model ranks undeclared, read-only, and writable
files without artifact contracts using coverage gap, production blast radius,
recent change pressure, repository-relative complexity, and test evidence.
Every contribution includes its raw value, confidence, and evidence. Test
imports remain separate from production dependency reachability. Missing
history or validator evidence lowers confidence and receives a conservative
contribution instead of being treated as zero risk.

`legacy-v1` remains the default for compatibility in this release:

```bash
maid bootstrap --rank --model legacy-v1 --limit 20
```

It preserves the original lexicographic ordering by lifetime `churn`, then
`inbound_refs`, then `public_artifacts`. Use `risk-v1` for new brownfield
adoption planning.

Repository owners can set explicit priority floors and entrypoints in
`.maidrc.yaml`. Floors change the displayed priority band but never the
numeric score:

```yaml
coverage_recommendation:
  critical_paths:
    - pattern: "src/auth/**"
      minimum_priority: high
    - pattern: "src/payments/**"
      minimum_priority: critical
  entrypoints:
    - src/main.py
  cache: true
  deep:
    command: [python, -m, pytest, tests, -q]
```

Static reports are cached at `.maid/cache/coverage-risk-v1.json` using the
repository HEAD and content fingerprints for source, manifests, configuration,
Outcomes, and incidents. `--deep` bypasses this cache, requires the configured
Python pytest command, and replaces the four-point static test-reference signal
with executed pytest-cov evidence. Outcome and incident matches are advisory
zero-point context and cannot change ordering.

Onboard the top files one at a time. For an implemented change, generate a draft
contract from the diff:

```bash
maid manifest from-diff --base-ref <parent-branch> --slug describe-the-change
```

`maid manifest from-diff` requires exactly one of `--since <commit>`,
`--base-ref <ref>`, or `--worktree`; MAID does not guess a baseline. Generated
manifests land in `manifests/drafts/` with `metadata.needs_review: true`, so the
author reviews the draft, replaces the goal placeholder, fills any placeholder
artifacts, clears `needs_review`, and then promotes through the draft workflow.

## Manifest Structure (v2 YAML)

```yaml
schema: "2"
goal: "Implement email validation"
type: feature
files:
  create:
    - path: validators/email_validator.py
      artifacts:
        - kind: class
          name: EmailValidator
        - kind: method
          name: validate
          of: EmailValidator
          args:
            - name: email
              type: str
          returns: bool
  read:
    - tests/test_email_validation.py
validate:
  - pytest tests/test_email_validation.py -v
```

V1 JSON manifests are auto-converted when loaded.

### Validation Modes

| Mode | Files | Behavior |
|------|-------|----------|
| **Strict** | `files.create` | Implementation must EXACTLY match declared artifacts |
| **Permissive** | `files.edit` | Implementation must CONTAIN declared artifacts |
| **Scope-only** | `files.scope` | File is writable for scope gates without public artifact validation |

### Artifact Kinds

**Common:** `class`, `function`, `method`, `attribute`, `enum`

**TypeScript-specific:** `interface`, `type`, `namespace`

For Python, a direct subclass of a standard-library `enum.Enum`, `IntEnum`,
`StrEnum`, `Flag`, or `IntFlag` base is represented by one `kind: enum`
artifact. Direct imports and `import enum` aliases are supported; enum members
are covered by the enum artifact and are not declared separately. Existing
snapshots that represent Python enums as a class plus attributes remain valid.

### Angular TypeScript Boundary

Angular source files are supported as TypeScript files. MAID Runner collects
decorated classes, fields, methods, and signal-style `input()` / `output()`
fields through `TypeScriptValidator`; Angular decorator names and decorator
metadata are not public MAID artifacts.

Required-import validation uses the same TypeScript import scanner for Angular
standalone component imports and lazy `import()` route modules. Third-party
imports such as `@angular/core` remain package imports and do not satisfy
project-local required imports.

`maid snapshot` tracks literal Angular `templateUrl`, `styleUrl`, and
`styleUrls` companion files in `files.read` when those files exist. Template
HTML and CSS/SCSS contents are tracked as file boundaries, not parsed into
Angular artifacts.

### React TypeScript Boundary

React `.tsx` and `.jsx` files are supported through `TypeScriptValidator`.
MAID Runner collects ordinary TypeScript artifacts such as function
components, typed const components, custom hooks, provider functions, props
interfaces, and props type aliases. It also recognizes common inline wrapper
exports using `memo`, `React.memo`, `forwardRef`, `React.forwardRef`, and
anonymous default-exported arrow components as function artifacts.

Required-import validation uses TypeScript import identity for React tests and
components, including Testing Library test files, barrel imports,
`React.lazy(() => import(...))`, path aliases from `tsconfig.json`, and local
CSS module imports. Package imports such as `react`, `react-dom`, and
`@testing-library/*` remain external package imports and do not satisfy
project-local required imports.

`maid snapshot` tracks existing relative style and static asset imports from
React TSX/JSX files in `files.read`, including CSS modules, side-effect
stylesheets, SVGs, and other non-code assets. MAID Runner does not parse CSS,
assets, DOM behavior, React runtime semantics, React Native, Next.js, Remix,
Vite, or bundler-specific behavior as MAID artifacts.

### Manifest Event Log

MAID Runner v2.4.0 introduces an event-log system for tracking manifest history:

```yaml
schema: "2"
goal: "Add user authentication"
type: feature
sequence_number: 42         # optional — deterministic ordering
version_tag: "v2.4.0"       # optional — release label
```

**Inspect the event log:**
```bash
maid chain log                    # Full history (includes superseded)
maid chain log --until-seq 10     # Up to sequence 10
maid chain log --version-tag v2.4.0 --json
maid chain log --active           # Active manifests only
```

**Preview artifact state at a point in time:**
```bash
maid chain replay --until-seq 10 --json
maid chain replay --version-tag v2.4.0
```

The event log provides deterministic ordering via `sequence_number` (falls back to `created`), includes superseded manifests in the historical record, and supports point-in-time queries through `event_log_until()` and `replay_until()` APIs.

### Replace one declaration or test pin

MAID Runner 2.30.0 supports `replaces` on a `files.edit` artifact for a
same-symbol signature change. Use `replaces_test_pins` independently for
specific behavioral test pins. The earlier manifest, lock, other tests and
commands remain active. See the [add-on examples](docs/draft-manifest-workflow.md#replace-one-declaration-in-an-add-on).

### Supersession Artifact Preservation

When manifest A supersedes manifest B, MAID Runner audits every public artifact
declared by B. Each superseded artifact must be accounted for by A in one of
three ways:

- Re-declare the artifact in A for the same file path.
- List the artifact's file under A's `files.delete` and ensure the file is gone.
- Declare the artifact under A's `removed_artifacts` and ensure the symbol is
  absent from the current source file.

If a replacement manifest drops artifacts without one of those structural
signals, `maid validate` reports `E110 ARTIFACT_DROPPED_BY_SUPERSESSION`.
This prevents a supersession from silently shrinking the validation surface.

Use the dedicated audit command to inspect these drops:

```bash
maid audit supersessions --manifest-dir manifests
maid audit supersessions --manifest-dir manifests --json
```

Brownfield repositories can seal existing legacy drops once:

```bash
maid audit supersessions --manifest-dir manifests --seal
```

This writes `.maid/legacy-grandfathered.lock`. The lock records each legacy
drop by superseding slug, superseding manifest content hash, superseded slug,
file path, and artifact key. After the lock exists, matching legacy drops are
reported as `E111 GRANDFATHERED_SUPERSESSION` info entries. New drops, or drops
from an edited superseding manifest whose content hash changed, are not covered
by the lock.

Re-sealing a repository with an existing sealed lock is blocked unless
`--unseal` is passed:

```bash
maid audit supersessions --manifest-dir manifests --seal --unseal
```

Treat `--unseal` as a deliberate migration action. It should be visible in
review because it can add or replace grandfathered drops.

To intentionally remove an artifact while superseding a manifest, declare it in
`removed_artifacts`:

```yaml
schema: "2"
goal: "Replace old auth helper"
type: refactor
supersedes:
  - add-old-auth-helper
removed_artifacts:
  - kind: function
    name: old_auth_helper
    file: src/auth/helpers.py
    reason: "Replaced by AuthService.authenticate"
files:
  edit:
    - path: src/auth/service.py
      artifacts:
        - kind: class
          name: AuthService
validate:
  - pytest tests/auth/test_service.py -v
```

`removed_artifacts` is not trusted as self-attestation. Implementation
validation verifies that the named symbol is absent from the referenced file and
reports `E311 REMOVED_ARTIFACT_STILL_PRESENT` if it is still defined, the file
cannot be parsed, the path escapes the project root, or no validator can inspect
that file type.

## Validator Daemon (`maid serve`)

A long-lived local daemon that exposes the validator over a Unix socket so
AI agents, editor integrations, and tight TDD loops can validate manifests
without paying Python startup per call. NDJSON protocol, repo-bound project
root, locked-down socket permissions.

```bash
maid serve --socket .maid/serve.sock --pidfile .maid/serve.pid
```

Use `maid_runner.daemon.client.DaemonClient` with
`resolve_daemon_endpoint()` for long-lived agent or editor integrations. The
`maid daemon ping|validate|verify` command is a diagnostic wrapper around that
client for checking a running daemon from the shell; it still starts a fresh
CLI process for each call, so it is not the daemon performance path for tight
loops.

See [`docs/maid-serve.md`](docs/maid-serve.md) for protocol, methods,
security defaults, and example client.

## Development Workflow

### Phase 1: Goal Definition
Define the high-level feature or bug fix.

### Phase 2: Planning Loop
1. Create manifest: `maid manifest create <file> --goal "Description"`
2. Create behavioral tests in `tests/`
3. Validate: `maid validate <manifest> --mode behavioral`
4. Iterate until validation passes

For larger batches, use draft manifests as the planning queue: keep mutable
planning inventory in `manifests/drafts/`, promote one implementation-sized draft
into `manifests/`, then implement and validate the promoted path. See
[Draft Manifest Workflow](docs/draft-manifest-workflow.md).

### Phase 3: Implementation Loop
1. Implement code per manifest
2. Validate: `maid validate <manifest>`
3. Run tests: `maid test --manifest <manifest>`
4. Iterate until all tests pass

### Phase 4: Integration
Verify complete chain: `maid validate` and `maid test` pass for all active manifests.

## Library API

MAID Runner provides a Python library API for direct integration with tools, CI/CD, and custom scripts.

### Basic Validation

```python
from maid_runner import validate, validate_all

# Validate a single manifest
result = validate("manifests/add-auth.manifest.yaml")
if result.success:
    print("All checks passed")
else:
    for error in result.errors:
        print(f"{error.code.value}: {error.message}")

# Validate all manifests in directory
batch = validate_all("manifests/")
print(f"{batch.passed}/{batch.total_manifests} passed")
```

### Manifest Chain Operations

```python
from maid_runner import ManifestChain

chain = ManifestChain("manifests/")

for m in chain.active_manifests():
    print(f"{m.slug}: {m.goal}")

artifacts = chain.merged_artifacts_for("src/auth/service.py")
```

### Loading and Saving Manifests

```python
from maid_runner import load_manifest, save_manifest

manifest = load_manifest("manifests/add-auth.manifest.yaml")  # YAML v2 or JSON v1
print(manifest.goal)
save_manifest(manifest, "manifests/copy.manifest.yaml")
```

### Snapshot Generation

```python
from maid_runner import generate_snapshot

manifest = generate_snapshot("src/auth/service.py")
print(f"Found {len(manifest.all_file_specs[0].artifacts)} artifacts")
```

### JSON Output for Tool Integration

```python
from maid_runner import validate

result = validate("manifests/add-auth.manifest.yaml")
print(result.to_json())  # Structured JSON output
```

### Custom Validator Registration

```python
from maid_runner import ValidatorRegistry, BaseValidator, CollectionResult

class GoValidator(BaseValidator):
    @classmethod
    def supported_extensions(cls):
        return (".go",)

    def collect_implementation_artifacts(self, source, file_path):
        return CollectionResult(artifacts=[], language="go", file_path=str(file_path))

    def collect_behavioral_artifacts(self, source, file_path):
        return CollectionResult(artifacts=[], language="go", file_path=str(file_path))

ValidatorRegistry.register(GoValidator)
```

## MAID Ecosystem

| Tool | Purpose |
|------|---------|
| **[MAID Agents](https://github.com/mamertofabian/maid-agents)** | Automated workflow orchestration using Claude Code agents |
| **[MAID Runner MCP](https://github.com/mamertofabian/maid-runner-mcp)** | MCP server exposing validation to AI agents |
| **[MAID LSP](https://github.com/mamertofabian/maid-lsp)** | Language Server Protocol for real-time IDE validation |
| **[MAID for VS Code](https://github.com/mamertofabian/vscode-maid)** | VS Code/Cursor extension with manifest explorer and diagnostics |
| **[Claude Plugins](https://github.com/aidrivencoder/claude-plugins)** | Plugin marketplace including MAID Runner |
| **[ArchSpec](https://archspec.dev)** | AI-powered spec generation with MAID manifest export |

## Development Setup

```bash
# Install dependencies
uv sync
uv sync --group dev
uv run playwright install chromium  # website tests; add --with-deps on fresh Linux

# Run tests
uv run python -m pytest tests/ -v

# Code quality
make format      # Auto-fix formatting
make lint        # Check style
make type-check  # Type checking
```

## Project Structure

```
maid-runner/
├── docs/                    # Documentation
├── manifests/               # Active task manifests (YAML v2)
│   └── drafts/              # Mutable draft manifest queue
├── tests/
│   ├── core/                # Core module tests
│   ├── validators/          # Validator tests
│   ├── coherence/           # Coherence check tests
│   ├── graph/               # Knowledge graph tests
│   ├── compat/              # Compatibility tests
│   ├── cli/                 # CLI tests
│   ├── integration/         # Integration tests
│   └── e2e/                 # End-to-end tests
├── maid_runner/
│   ├── core/                # Manifest loading, validation, chain, types
│   ├── validators/          # Language-specific artifact collectors
│   ├── graph/               # Knowledge graph (manifest relationships)
│   ├── coherence/           # Architectural coherence checks
│   ├── compat/              # V1 JSON backward compatibility
│   ├── cli/commands/        # CLI command modules
│   └── schemas/             # JSON Schema (v1, v2)
├── examples/                # Example scripts
└── .claude/                 # Claude Code configuration
```

## Testing

```bash
uv run python -m pytest tests/ -v                    # All tests
uv run python -m pytest tests/core/ -v               # Core tests
uv run python -m pytest tests/validators/ -v          # Validator tests
maid test                                            # MAID validation commands
```

## Requirements

- Python 3.10+
- Core: `jsonschema`, `pyyaml`
- Optional: `tree-sitter`, `tree-sitter-typescript` (TypeScript/JS and Angular `.ts` support), `tree-sitter-svelte` (Svelte support)
- Dev: `black`, `ruff`, `mypy`, `pytest`

## Contributing

This project dogfoods MAID methodology. All changes require:
1. A manifest in `manifests/`
2. Behavioral tests in `tests/`
3. Passing structural validation
4. Passing behavioral tests

Use `manifests/drafts/` for mutable planned work that has not been promoted
into the active manifest chain yet.

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CLAUDE.md](CLAUDE.md) for guidelines.

## License

MIT License. See [LICENSE](LICENSE) for details.
