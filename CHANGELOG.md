# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.31.0] - 2026-12-29

### Added
- Install multiple integrations in one command with `maid init --tool claude --tool codex --tool antigravity`. Uninstalling one tool keeps the skills used by the others.
- Common project commands now warn when installed skills are outdated. Run `maid init --check` from the project root and follow the [refresh instructions](docs/agent-skills.md#after-upgrading-maid-runner). The warning leaves project files and command exit codes unchanged.
- On macOS, MAID now supports single-process Python coverage and knockout checks when the sandbox probe succeeds. Set `test_execution.macos_parallel` to `true` in `.maidrc.yaml` to [run independent test commands and strict verification workers in parallel](docs/plans/macos-parallel-testing.md).

### Changed
- Fresh installations share one set of skills in `.agents/skills`. Codex and Antigravity read them directly. Claude Code uses relative links or managed copies when linking is unavailable. Existing projects keep their layout. Preview migration with `maid init --migrate-skills --dry-run`, then run `maid init --migrate-skills` after reviewing the changes.
- `maid-planner` and `maid-plan-review` now require an independent reviewer subagent for draft handoffs and a fresh review before locking an implementation plan. If a reviewer is unavailable, approval remains pending.

## [2.30.1] - 2026-12-21

### Fixed
- The `maid-evolver`, planning and review skills for Claude, Codex and Antigravity now explain how to use `replaces` for a signature change that keeps the same symbol and `replaces_test_pins` for individual test pins. The [workflow guide](docs/draft-manifest-workflow.md#replace-one-declaration-in-an-add-on) includes examples that preserve the rest of the original contract.
- `maid init --check` now flags installations with the previous guidance as stale.

## [2.30.0] - 2026-12-19

### Added
- A v2 add-on can use `replaces` on a `files.edit` artifact to change a parameter name or type without copying the rest of the original manifest. The earlier manifest’s other declarations and test pins stay active. Unmarked breaking changes still trigger coherence warnings. See [Replace one declaration in an add-on](docs/draft-manifest-workflow.md#replace-one-declaration-in-an-add-on).

## [2.29.5] - 2026-12-18

### Fixed
- `maid validate --coherence` and `maid coherence` no longer report duplicate or conflicting signature warnings when a later manifest adds trailing arguments with defaults to a function or method. For example, `lookup(key)` can become `lookup(key, limit=10)`. Adding a required argument to that signature or changing an existing argument's type still triggers warnings.

## [2.29.4] - 2026-12-12

### Fixed
- `maid plan revise` honors `--command-timeout`, including both phases of a `--stash-implementation` revision.
- Vitest tests registered through module-level conditional aliases such as `const buildIt = it.skipIf(...)` are discovered, with their exact labels and bodies, at module level and inside Vitest suites.
- TypeScript sources that use a variable, parameter or function named `unique` after a `<` comparison parse correctly instead of failing with a syntax error. `unique symbol` types are unchanged.
- Validate commands wrapped in `bash -lc '...'` (or `sh`/`zsh -c`) no longer make `maid plan lock` treat the whole script as a test file path. Test paths are read from inside the script, including after `cd` and in nested shells, and shell globs resolve to the matching test files.

## [2.29.3] - 2026-12-10

### Fixed
- `maid plan revise --stash-implementation` keeps tests selected by validation commands visible, including untracked pytest files and custom Cargo tests. It checks that the tests still match their pins before saving and explains how to capture a real assertion failure when collection needs an untracked stub.

### Changed
- The public benchmark leaderboard ranks each configuration by its latest run and keeps earlier attempts available for comparison. Weekly results now show rerun details, podium history, quality assessments and the next week's selections.

## [2.29.2] - 2026-12-09

### Fixed

- `maid plan revise --stash-implementation` preserves staged and unstaged changes to tracked files in ignored directories. It detects directory replacements that would prevent Git from restoring the original state.
- `maid manifest promote` preserves literal YAML frontmatter examples inside manifest descriptions.
- The TypeScript collector recognizes `in_`-prefixed members after object-valued properties in generated declarations and preserves their source positions.
- The supersession audit honors an explicit symbol removal when a later contract deletes the file. Unaccounted-for symbols still produce E110.
- Vitest discovery finds tests inside `describe.skipIf` and `describe.runIf` suites, including suites that take an options argument.
- JavaScript and TypeScript assertion checks recognize same-file named test callbacks, synchronous helpers, returned promises, and Cypress `.should()` string assertions.
- Plan locks allow an unused test path listed only under `files.scope` to be absent. Tests required by a command or previously pinned under retained scope stay protected.
- Verification failure packets identify the failing stage. For coverage and knockout command failures they include the manifest, exact arguments, exit status, and bounded output from both stdout and stderr.

## [2.29.1] - 2026-12-02

### Fixed
- **Antigravity scope-check no longer auto-approves writes** — `maid hook scope-check --format antigravity` printed `"decision": "allow"` for in-scope, no-active-task, outside-project-root, and fail-open outcomes, which Antigravity treats as an automatic approval that skips its own write review. Non-deny outcomes now omit the decision (`{}`, or `{"reason": ...}` for fail-open internal errors), so Antigravity's normal permission flow applies; out-of-scope and `--strict` denies still block. When stdin has no `cwd`, the project root comes from the first `workspacePaths` entry instead of the `.agents/` hook directory.
- **Claude Code scope-check hook output** — The installed Claude hook printed a top-level `"decision": "allow"`, which Claude Code rejects. New `--format claude` follows Claude's hook exit codes (allow: no output, exit 0; deny: reason on stderr, exit 2; internal error: exit 1, or 2 under `--strict`), and `maid init --tool claude` installs it, using `"$CLAUDE_PROJECT_DIR"/scripts/maid` when a project launcher exists. Run `maid init --tool claude --force` to migrate existing settings. Keep the `maid` on PATH at least at 2.29.1: an older `maid` rejects `--format claude` with exit 2, which Claude Code treats as a block on every write.
- **Shared Codex and Antigravity `AGENTS.md` guidance** — `maid init --tool codex` and `maid init --tool antigravity` no longer overwrite each other's managed block; `AGENTS.md` carries one combined block for every installed tool, and uninstalling one tool re-renders the block for the tool that remains. Re-running init no longer adds a blank line after the block.

## [2.29.0] - 2026-11-26

### Added
- **Antigravity hook scope-check support** — Parse Google Antigravity `PreToolUse` stdin envelopes (`toolCall.args` path keys and explicit stdin `cwd`) in `maid hook scope-check` without heuristic directory walking, and add `--format antigravity` so allow, deny, and internal-error outcomes emit strict `{"decision", "reason"}` JSON on exit `0` while keeping `--format default` unchanged.
- **Antigravity workspace initialization** — Add `maid init --tool antigravity` to install packaged `.agents/` skills, a version-stamped `.agents/manifest.json`, non-destructively merged `.agents/hooks.json` scope-check configuration (rewriting the command to `../scripts/maid` when a project launcher exists), and managed `AGENTS.md` guidance, with `maid init --check` and safe `--uninstall` support.
- **Antigravity user-level onboarding skill** — Extend `maid skills install` and `maid skills uninstall` to deliver and safely remove the global `maid-onboard` skill under `~/.gemini/config/skills/maid-onboard` while guarding ancestor directories against symlink traversal and preserving custom or modified files.

### Fixed
- **TypeScript function re-exports** — Validate named imported function re-exports against their originating declarations, including aliases and supported TypeScript project configuration, instead of reporting a false `E300` for the public function.
- **Awaited JavaScript and TypeScript test helpers** — Recognize supported directly awaited local helpers containing `expect(...)` matcher assertions, preventing false `E210` warnings for those behavioral tests. The parser-backed check uses the optional TypeScript parser; without it, the legacy scanner remains available with a visible warning.

## [2.28.1] - 2026-10-23

### Fixed
- **Deno dependency-flag test discovery** — Keep explicit native test files in behavioral discovery, plan-lock test hashes, and command integrity when `deno test` uses `--no-lock`, `--cached-only`, `--no-remote`, `--no-npm`, `--node-modules-dir` (bare or with `=auto`, `=manual`, `=none`, `=true`, or `=false`), or `--frozen` (bare or with `=true` or `=false`). Repeated flags, empty or unknown values, and attached values on flag-only forms still claim no test execution, matching native Deno rejection.
- **Deno.test declarations** — Treat module-level `Deno.test`, `Deno.test.only`, and `Deno.test.ignore` calls with literal labels as TypeScript test declarations and collect their callback bodies, so declared Deno test labels no longer report E600. The object form `Deno.test({ name, fn })` remains unrecognized.
- **Optional xdist hooks** — Mark xdist-only hooks in injected runtime-evidence, timing, and coverage pytest plugins as optional, so serial pytest runs without pytest-xdist installed instead of failing with unknown-hook errors.
- **Literal descriptions in promotion** — Keep promoted manifests valid YAML when literal descriptions contain colon or bullet text, and leave the draft and lock unchanged when rendering fails.
- **Dependency-prerequisite revision guidance** — Explain how to recapture genuine red evidence when behavioral tests need an upgraded dependency API that the baseline source cannot load.
- **Path-loaded Python hook identity** — Resolve bounded spec-loader helpers to the exact dotted-file module identity instead of reporting false E200 findings.
- **Project launcher in agent guidance** — Use the project's `scripts/maid` wrapper in generated CLAUDE.md and AGENTS.md command examples when the wrapper exists.
- **Subproject Node environments in snapshots** — Retain bounded subproject `node_modules` lookup in knockout snapshots while rejecting dependency-root aliases and symlink escapes.
- **Snapshot Git identity** — Scope snapshot Git identity checks to the tested worktree, so unrelated sibling refs and worktree bookkeeping no longer fail isolated knockout runs.
- **Selected superseding drafts** — Validate an explicitly selected superseding draft against an isolated chain view, so its replacement test contracts can pass before promotion.
- **TypeScript identifier defaults** — Keep the declared parameter name when a TypeScript parameter defaults to an identifier, instead of recording the initializer as the name.
- **Python variadic parameters** — Collect `*args` and `**kwargs` as distinct starred parameters in Python signatures and snapshots.
- **Nested union and Literal signatures** — Normalize nested pipe and unqualified Optional/Union annotations and preserve Literal values and quotes when comparing Python signatures.
- **Imported annotation types** — Count imported type artifacts used in bounded annotation positions as behavioral references.
- **PEP 695 type aliases** — Collect module-level `type` statements as type artifacts with their generic parameters.
- **Protocol interface signatures** — Treat signature-only members of known `typing.Protocol` classes as interface contracts in stub detection, artifact coverage, and knockout eligibility.
- **Unavailable coverage instrumentation** — Report blocking E307 when recognized tests cannot be instrumented instead of a false E710 nonexecution finding.
- **Read-only sibling dependencies during stash revision** — Keep dirty read-only dependencies visible during `--stash-implementation` only when a verified current sibling contract owns them.
- **Stash-restoration red attribution** — Reject lint-only failures paired with invalid behavioral collection as red evidence, attributing red to behavioral execution.
- **Unittest and scoped plan-lock inputs** — Recognize stdlib and Django `TestCase` behavioral tests and hash scope-listed behavioral tests in plan locks.
- **Scope-check outside the project root** — Allow `maid hook scope-check` edits to paths outside the project root while a task is active, without loosening in-repository scope checks.

## [2.28.0] - 2026-10-02

### Added
- **Rust Cargo validation support** — Discover `.rs` sources, integration tests, and inline tests through the separately installed `maid-validator-rust` plugin. Resolve `cargo test` targets using offline Cargo metadata and plugin-resolved module dependencies, honor required features and test harness settings, and reject unsupported selectors or unresolved coverage visibly.
- **Solidity Foundry validation support** — Discover `.sol` files, classify Foundry `*.t.sol` files as behavioral tests, and recognize `forge test` commands when the separately installed `maid-validator-solidity` plugin is available.
- **Compiler-backed TypeScript return contracts** — Add opt-in return-type validation using the owning TypeScript project and compiler checker. Missing, ambiguous, unsupported, or unverifiable contracts produce explicit diagnostics instead of guessed matches; document the mode and test it with CSV acceptance cases.

### Changed
- **Task-scoped deep verification** — Keep assessment-selected deep verification focused on the changed manifest task while preserving explicitly requested repository-wide deep verification.
- **Plan revision context** — Allow scope-only plan revisions to stash declared epic planning context while continuing to reject unrelated read-only source changes.
- **Promotion evidence preservation** — Preserve audited legacy baseline evidence during draft promotion instead of dropping or laundering it.
- **GitHub workflow triggers** — Run MAID validation and test workflows for pull requests and reusable calls, and run the publishing workflow for pull requests and version tags while keeping publication tag-only.

### Fixed
- **Pytest command integrity** — Detect native pytest TOML configuration and accept selection-related `addopts` only when native collection proves the complete behavioral test selection is unchanged.
- **Deno full-permission test discovery** — Recognize supported full-permission `deno test` flags while rejecting ambiguous or conflicting forms.
- **Vitest command coverage** — Recognize direct Node execution of Vitest's canonical package entry and prevent Vitest `--root` values from being mistaken for test targets.
- **Node module test locks** — Protect standard `.mjs` and `.cjs` test/spec files, including colocated files outside test directories, in behavioral plan locks.
- **Python Playwright assertions** — Recognize direct, invoked Playwright matcher chains without treating ordinary `expect` calls as assertions.
- **Python variadic tuple annotations** — Preserve canonical `...` annotations and compare variadic tuple contracts without breaking legacy `Ellipsis` spellings.
- **JavaScript and TypeScript assertion boundaries** — Use parser token spans to keep regex literals from corrupting assertion callback boundaries.
- **JSX raw ampersands** — Parse valid ampersands in JSX text, including historical assessment baselines, without weakening syntax diagnostics.
- **Generated Supabase TypeScript headers** — Recover valid `in_`-prefixed property headers that spill into preceding type annotations.

## [2.27.6] - 2026-09-18

### Changed
- **Portable contract lifecycle guidance** — Teach distributed planner and evolver skills to distinguish current unmerged work from contracts accepted into shared history, revise the current task's contract in place, and choose evidence recovery based on committed versus uncommitted implementation state without assuming repository-specific branch names or commands.
- **Touched-file MAID coverage guidance** — Require distributed agents to declare every touched source file as writable and add artifact plus behavioral coverage for public behavior, while retaining `files.scope` for narrow wiring changes that do not expose a contract.

### Fixed
- **Unsigned C# overload validation** — Match a declared callable shape against distinct plugin-signed overloads instead of failing against a later sibling, while preserving exact-signature matching, stub detection, and Python last-definition behavior.
- **Bun test command recognition** — Recognize direct `bun test` commands with explicit project-relative test targets as behavioral runners for `E230`, while conservatively rejecting selectors, non-executing forms, unknown options, and option values that do not prove behavioral execution.

## [2.27.5] - 2026-09-11

### Fixed
- **Deno test command recognition** — Recognize explicit `deno test` commands with project-relative test targets as behavioral runners for `E230` coverage, while rejecting non-test subcommands, help/no-run/filter-only modes, script arguments, and option-value lookalikes that do not prove behavioral execution.
- **Python unittest command recognition** — Recognize direct `python -m unittest <file>` and `uv run python -m unittest <file>` commands as behavioral runners, while rejecting discovery mode, dotted selectors, non-file targets, escaping paths, non-test Python modules, and shell cwd escapes.
- **Merge-aware HEAD baselines** — Resolve explicit `--since HEAD` changed-scope baselines against Git's single `MERGE_HEAD` during conflict resolution, avoiding unrelated incoming-branch widening while leaving literal commit, base-ref, metadata, octopus-merge, and ordinary non-merge baselines unchanged.
- **Draft manifest-kind marker** — Rename draft lifecycle marker comments from `draft-kind` to `manifest-kind` across creation, promotion, repair guidance, generated docs, and fixtures while retaining backward-compatible reads of older `draft-kind` comments.

## [2.27.4] - 2026-09-02

### Added
- **Draft-resume skill** — Ship `maid-implement-draft` through Claude and Codex `maid init` payloads as the receiving skill for planner Planning Handoff Mode. A `manifests/drafts/*.manifest.yaml` child is hardened, locked, and promoted, then implementation and review stay on the existing phase skills. Already-promoted contracts still use `maid-implementer`. `maid init --check` reports older instruction payloads as stale.

### Fixed
- **Draft-resume verification inventory** — Register the packaged Claude and Codex `maid-implement-draft` skills in the verify-payload inventory so distribution checks accept the newly shipped workflow and CI remains green.
- **Generated cache ignores** — Keep `.maid/cache/` in the managed `maid init` gitignore block across first-time setup, upgrades, force refreshes, and idempotent re-runs so runtime cache files do not appear as untracked project changes.
- **Python function signature validation** — Emit `E303` when a declared parameter is missing instead of silently accepting swapped or reduced arities. Positional-only and keyword-only parameters are now collected, conventional method receivers remain compatible, extra implementation-only parameters remain allowed, and nested `Union` forms compare consistently with pipe unions.
- **Installed-package knockout scans** — Prevent retained-virtual-environment knockout rebinding from mistaking its own reserved marker for leftover metadata and emitting `E712`, while preserving fail-closed detection of genuine incomplete rewrites.
- **Strict-signature CI fixtures** — Align changed-scope and Svelte fixture manifests with the zero-argument artifacts they create, restoring their intended validation scenarios under the stricter `E303` checks.

## [2.27.3] - 2026-09-01

### Fixed
- **Cypress spec option paths** — Parse directly tokenized Cypress and Nx e2e `--spec` values as acceptance targets instead of treating attached option tokens as literal files. Missing files now report E500 against extracted paths, project containment remains enforced across supported package-runner, cwd, list, wildcard, Windows-path, and Nx target forms, unrelated option values remain ignored, and historical general acceptance-path checks stay active.
- **Repository skill parity** — Realign the repository-internal Claude `maid-runner-draft-implement`, `maid-runner-performance-optimization`, and `maid-runner-self-improvement` skills with their Codex counterparts, restoring packet-driven retry-gate guidance, `maid task start`/`maid task stop` steps around implementation, and machine-readable profiling commands. Cross-tool parity tests now fail on future drift. Distributed Claude and Codex skill payloads are unchanged.

## [2.27.2] - 2026-08-31

### Fixed
- **TypeScript predicate return annotations** — Collect explicit type-predicate and assertion return annotations for declarations, arrow functions, class methods, and interface methods, preventing false `E304` missing-return-type warnings while preserving ordinary TypeScript and JavaScript fallback behavior.
- **Presentation-asset diagnostics** — Retain per-file `E307` diagnostics for HTML and stylesheet files at informational severity because MAID presence- and scope-checks these assets while project build and behavioral tests verify their semantics. Unsupported executable source languages remain warnings.
- **Configured manifest-chain routing** — Preserve an explicit or unambiguous changed manifest directory in `maid assess` output and emitted verify commands, and infer draft-promotion destinations from their direct owning `drafts` directory. Explicit overrides remain authoritative and ambiguous paths fail visibly instead of writing to or verifying an unrelated chain.
- **Implementation-review scope guidance** — Align distributed Claude and Codex reviewer guidance with all writable manifest categories (`files.create`, `files.edit`, `files.scope`, and `files.delete`) while keeping public-artifact checks limited to contracted create/edit entries and `files.read` strictly read-only.
- **Acceptance-layer red evidence** — Allow plan locks to capture genuine red evidence from acceptance commands after every fast validation command passes, while preserving validate-versus-acceptance provenance, rejecting invalid or spliced evidence, and recognizing conventional Cypress `.cy.*` test filenames.
- **Spawn-safe artifact coverage** — Keep generated artifact-coverage runners import-safe for multiprocessing spawn children, including inherited application arguments, without recursively starting pytest, weakening xdist process budgets, or losing parent-process execution evidence.
- **Generated Supabase type parsing** — Retry exact tree-sitter false-positive spans for nested `in_`-prefixed generated TypeScript properties with equal-length parser-only placeholders, preserving original source bytes and all unrelated syntax errors.

## [2.27.1] - 2026-08-21

### Fixed
- **TypeScript type formatting** — Compare valid TypeScript type aliases structurally so formatter-expanded objects, functions, intersections, unions, comments, semicolon placement, and ordinary string quote styles do not produce false `E302` mismatches. Semantic type changes still fail, while malformed, unsupported, or resource-heavy fragments retain the bounded fail-closed comparison behavior.

## [2.27.0] - 2026-08-20

### Added
- **Manifest-chain consolidation** — Added `maid chain merge <file>` fragmentation reports, repository-wide `--all` sweeps, and refusal-based `--apply` materialization so mature repositories can flatten overlapping manifest ownership without dropping declared artifacts, unrelated multi-file contracts, or validation obligations.
- **Differential knockout proof** — Strengthened deep verification to require mutation-caused test failures rather than accepting tests that merely execute an artifact. Knockouts run in isolated project snapshots with bounded workers and restored-control checks so verification cannot mutate the shared checkout or mistake ambient failures for detection.
- **Recorded chain evidence** — Connected chain-merge reports and equivalence gates to fresh artifact-coverage and knockout evidence, including an explicit per-file refresh path. Consolidation remains read-only by default and reports blocked or unknown evidence instead of running hidden repository-wide mutations.

### Changed
- **Deep-verification performance** — Added duration-informed pytest workers, fixture-aware runtime evidence, focused knockout node selection, task-scoped assessment, bounded isolated lanes, and hermetic artifact-coverage and knockout caches. Cached or derived evidence remains content-, environment-, declaration-, and command-bound, with exact execution retained as the fail-closed fallback.
- **Fast manifest test gate** — Reused equivalent ordinary pytest outcomes after isolated knockout proof and safely overlapped independent external commands with cached validation, while preserving deterministic result projection and fail-closed reruns when reuse evidence is incomplete.

### Fixed
- **Chain-merge contract preservation** — Preserved complete effective `ArtifactSpec` values, canonical artifact ordering, tracked paths, unrelated contracts from multi-file owners, and target equivalence during materialization; fixed dry-run mutation, formatter drift, protocol classification, and same-named evidence leakage.
- **Artifact-coverage correctness** — Credited executed package re-exports and approved fixture execution, excluded explicit abstract contracts from runtime and knockout requirements, merged coverage by artifact identity, and closed remaining branch-introduced E710 gaps without weakening executable coverage.
- **Plan-lock evidence integrity** — Rejected ordinary plan locks whose validation succeeds or is invalid instead of proving a genuine red phase, preserved valid red evidence during draft promotion, and retained auditable legacy-baseline migration behavior.
- **Configurable plan-lock timeouts** — Added an explicit positive `maid plan lock --command-timeout` override for legitimately slow ordinary and legacy-baseline evidence commands while preserving the bounded 300-second default, timeout-as-invalid classification, command provenance, mutation guards, and atomic lock publication.
- **Verdict-neutral implementation review** — Replaced fixed-round approval framing with issue-driven, coordinator-owned convergence and complete baseline-to-current reviewer packets. Fresh reviewers receive artifact definitions, changed-file inventory, factual validation, environment limits, and plan-revision signals without prior verdicts, fix lineage, or coordinator-owned advisory state.
- **Python TypeAlias contracts** — Added exact Python 3.10-compatible `TypeAlias` collection and validation for nested generics, `Literal`, `Annotated`, unions, callable forms, forward references, ellipsis, and collision-safe structural comparison.
- **Merge-aware worktree scope** — Used Git's `AUTO_MERGE` tree during conflict resolution so worktree-scope validation reports the edits made while resolving a merge rather than treating every incoming branch change as current uncommitted work.
- **Portable release workflows** — Made owned payload uninstall safe on native Windows, reused open release pull requests when GitHub omits merge-commit data, and emitted canonical UTC `Z` snapshot timestamps from generated manifests.
- **Deterministic evidence caches** — Prevented unrelated Git configuration, Git-ignored generated files, pytest timing output, package-payload synchronization, snapshot environment drift, and harmless shared-environment hardlink bookkeeping from invalidating or contaminating verification evidence.

## [2.26.0] - 2026-08-10

### Added
- **First-party bootstrap installers** — Added small, auditable macOS/Linux and Windows installers as the primary one-line setup path, retained explicit uv and pip alternatives, and added cross-platform smoke coverage.
- **Ownership-safe payload uninstall** — Added deterministic dry-run and idempotent uninstall flows for user-level skills and repository-local init payloads. Cleanup is bounded by validated ownership evidence, preserves modified or redirected content, and fails closed when safe descriptor-relative removal is unavailable.
- **Cross-repository feedback workflow** — Added privacy-bounded local feedback export, strict bundle validation and deterministic aggregation, plus governed guidance that treats downstream summaries as untrusted advisory leads requiring current-tree reproduction before specialist routing.
- **Shared-test plan-lock recovery** — Added `maid plan dependents` to find every active lock pinning a shared behavioral test and grouped repeated E701 recovery guidance into copyable, project-root-aware commands without hiding individual findings.
- **Delivery attestations** — Added deterministic Git delivery proofs that bind selected plan-locked manifests' complete writable paths to committed blob bytes, allowing content-preserving rebases or squashes while failing closed on mutation, deletion, or ambiguous proof input.
- **Change assessment** — Added read-only `maid assess` recommendations that derive auditable change signals and choose the existing handoff or deep verify profile without running or weakening verification. Deep recommendations preserve plan-lock and red-evidence requirements.

### Changed
- **Artifact-coverage efficiency** — Deduplicated identical directory-wide pytest commands while preserving per-manifest reports, propagated strict-preview policy through nested coverage execution, and made subprocess timeouts repository-configurable with a validated 15-minute default.
- **Task-scoped handoff performance** — Kept repository-wide static, scope, plan-lock, and red-evidence gates while limiting assessed handoff test execution to changed active manifests. Explicit repository scope still runs all commands, and unresolved baselines visibly fail closed to the full test set.
- **Website positioning** — Reworked the landing page to lead with MAID's core validation, evidence, and review strengths and connected the primary install path to the new first-party bootstrap scripts.

### Fixed
- **Advisory strict validation policy** — Kept E307 validator-unavailable diagnostics visible but non-blocking across strict, strict-preview, strict-delta, batch, and nested artifact-coverage paths; every other warning remains blocking.
- **Actionable inactive-manifest repair** — Made E109 diagnostics print copyable draft/archive markers and made draft-path manifest creation add the canonical implementation marker automatically.
- **Deterministic coverage diagnostics** — Normalized only volatile pytest elapsed durations in artifact-coverage failures, preserved traceback content, and hardened legacy pre-commit marker cleanup without accepting malformed or ambiguous ownership markers.
- **Git test isolation** — Removed inherited Git repository pointers for pytest sessions so temporary-repository helpers cannot mutate the worktree that invoked a Git hook.
- **Windows init portability** — Allowed `maid init` to complete when `os.fchmod` is unavailable while retaining POSIX descriptor-mode preservation and native Windows regression coverage.
- **Stash-backed plan revision recovery** — Added auditable exact-stash recapture when hidden implementation state causes invalid red-evidence commands, preserving both observations and restoring user work on every rejected recovery path.
- **Manifest promotion formatting** — Prevented promotion from introducing trailing whitespace in long flow-style YAML while preserving comments, quoting, indentation, block scalars, and rename detection.

## [2.25.0] - 2026-08-07

### Added
- **Named verify profiles** — Added `maid verify --profile` presets for handoff, pre-commit, agent-retry, and deep verification. Profiles apply only defaults the operator did not set, disclose their effective expansion in text and JSON output, and never guess a changed-scope baseline. Generated hooks and distributed guidance now use the presets behind the explicit `maid-runner>=2.25.0` executable floor.
- **Onboarding entry-point guidance** — Connected CLI help, `maid init`, `maid howto`, and the README to a shorter first-win path, including a curated start block, init next steps, followable quickstart and brownfield topics, named-profile examples, and synchronized generated workflow payloads.
- **Python enum artifact contracts** — Added first-class implementation support for Python standard-library enum subclasses while preserving historical class/member snapshots, canonical removal identities, conservative import and rebinding analysis, and fail-closed supersession behavior.

### Changed
- **Website onboarding evidence** — Redesigned the static site around the supplied branding, improved responsive mobile layout and GitHub presentation, and added a MAID-in-practice section backed by repository-generated evidence.

### Fixed
- **Preserved red-evidence integrity** — Refused plan-lock revisions when preserved command evidence differs from either the historical lock or current manifest, including malformed evidence payloads, preventing E707-invalid locks and evidence laundering.
- **Failure packet output ownership** — Preserved arbitrary destinations, symlinks, hard links, and raced pathname replacements by binding ownership checks and mutation to one verified descriptor; safe stale packets now become explicit exit-code-zero markers instead of being unlinked.
- **Configured manifest directories** — Made directory-wide validate, test, and verify honor `.maidrc.yaml` manifest-directory defaults while preserving explicit path precedence, single-manifest isolation, and normal CLI error handling.
- **Empty generated hooks** — Allowed MAID-managed verification hooks to pass in the intentional zero-active-manifest state immediately after init without weakening strict gates once manifests exist.
- **Legacy baseline workflows** — Supported first-commit repositories and preserved valid legacy-baseline evidence during sanctioned plan revisions without fabricating historical commits or weakening provenance checks.
- **Scope-only contract coverage** — Distinguished writable `files.scope` authorization from artifact-contracted tracking through an explicit `scope_only` status, with strict opt-in enforcement and advisory coverage recommendations.
- **.NET changed-scope tracking** — Enforced manifest ownership for committed and uncommitted C#, Razor, and .NET resource production files in both changed-scope and worktree-scope gates.

## [2.24.0] - 2026-08-02

### Added
- **Coverage priority recommender** — Added deterministic risk-v1 coverage recommendations that rank incomplete MAID coverage using explainable coverage, blast-radius, change-pressure, complexity, and test-evidence signals, with conservative confidence handling. The recommender also includes validator dependency and complexity hooks, plugin-aware graph indexing, repository policy floors, static cache invalidation, advisory Outcome/incident context, and opt-in structurally validated Python deep coverage.
- **Validator plugin extension points** — Added language-aware type comparison hooks and optional exact function/method signatures so validators can distinguish overloads without changing historical unsigned-contract behavior.
- **MAID Runner website** — Added a dependency-free static landing page, local brand and social assets, responsive progressive navigation, SEO metadata, and a path-scoped GitHub Pages deployment workflow.

### Changed
- **Python plan-lock hashes** — Made new Python behavioral-test hashes interpreter-portable with a versioned canonical AST serializer while preserving historical lock compatibility and fail-closed parsing behavior.
- **Risk-v1 adoption guidance** — Updated bootstrap, how-to, and brownfield onboarding guidance to recommend deterministic risk-v1 while retaining legacy-v1 as the compatibility default and keeping recommendations advisory.

### Fixed
- **Registered Django test wrappers** — Allowed reviewed, exact project-relative Django test wrappers to satisfy E230 while keeping path, selector, working-directory, package-runner, and container-namespace checks fail-closed.

## [2.23.2] - 2026-07-29

### Fixed
- **Legacy validate-to-acceptance migrations** — Allowed audited legacy-baseline cleanup to move a committed validate command exactly into `acceptance.tests`, preserving strict red-evidence enforcement without running slow/manual browser commands in default `maid test` and `maid verify` gates.

## [2.23.1] - 2026-07-27

### Fixed
- **Stash revise red-evidence diagnostics** — Reported command-level diagnostics when `maid plan revise --stash-implementation` cannot capture valid red evidence, so invalid and not-red captures show the failing command output instead of a generic refusal.
- **Shell-wrapped app-root Vitest coverage** — Recognized bounded `bash`/`sh`/`zsh -c` validate commands that set a repo-root variable, `cd` into an app, and run Vitest through dotenv with explicit repo-root test targets, while keeping E230 fail-closed for non-executing shell branches, missing `cd` targets, command-scoped variables, unresolved variables, and overbroad glob coverage.
- **Task-scoped verify test execution** — Limited `maid verify --file-tracking-scope task --plan-lock-scope task` test execution to active manifests changed in the resolved task window, while preserving full-scope fallback when task scope cannot be resolved and stopping before commands run on blocking chain diagnostics.

## [2.23.0] - 2026-07-27

### Added
- **AST-scoped Python plan-lock hashes** — Hashed `.py` behavioral tests as `sha256-pyast` digests so Black and whitespace-only reformats no longer force plan revisions, while legacy byte hashes and non-Python tests stay fail-closed.
- **Exact agent reasoning provenance** — Carried optional reasoning effort through Outcome records, plan locks, CLI reporting, evaluation output, and Codex-loop child environments so model provenance can record the driver-known exact slug when available.
- **Self-describing manifest headers** — Generated and promoted manifests now receive a short comment header at creation, promotion, and plan-lock gates so committed contracts remain readable without prior MAID context.

### Changed
- **Validation hot-path caching** — Cached repeated manifest loading, chain replay, module path discovery, and daemon validation primitives to reduce repeated `maid validate`, `maid test`, and `maid verify` overhead while keeping cache invalidation fail-closed.
- **Plan-lock scope widening disclosure** — `maid verify` now surfaces changed files that widen the locked implementation scope, including summary reporting and troubleshooting guidance, so review packets expose scope expansion explicitly.
- **Agent review guidance** — Clarified that E708 plan-lock scope widening is advisory review guidance rather than a standalone implementation failure.

### Fixed
- **Manifest promotion rename history** — Round-tripped promoted manifests with ruamel.yaml so comments, quoting, indentation, flow collections, and block scalar styles survive bounded promotion updates, and preserved Git's default staged rename detection without mutating the user's index.
- **Validator plugin discovery guidance** — Centralized missing-validator guidance through warning-level E307 diagnostics, `UnsupportedLanguageError`, and init-installed Claude and Codex instructions, and advanced the instruction payload version so downstream installations detect the update.
- **Plugin validator display names** — Aligned `maid validators` / `ValidatorRecord` labels with built-ins by using `validator_class.__name__` for active and conflict plugins, while keeping entry-point names for disabled and load-error rows.
- **Removed attribute owner identity** — Qualified removed module attributes by owner so similarly named symbols in different modules do not collide during supersession and validation.
- **Acceptance-test command coverage** — Kept acceptance-command integrity checks separate from E230 behavioral coverage so release validation reports the right contract failure when command surfaces drift.
- **C# test discovery** — Recognized conventional C# test files and namespaces during behavioral artifact validation.
- **Shipped skill payload convergence** — Re-synchronized distributed Claude and Codex skill payloads with the packaged source of truth.
- **Legacy-baseline path handling** — Resolved legacy baseline Git paths against the project root and detected post-run mutations of legacy baseline evidence files.
- **Manifest output suffix handling** — Honored requested output suffixes across `save_manifest`, snapshot creation, v1 conversion, and `manifest from-diff`, and rejected unloadable suffixes before writing invalid files.
- **Verify summary nested findings** — Counted findings nested inside verify stage reports so summary totals match the detailed diagnostics.
- **Snapshot parser flags** — Removed inert snapshot parser flags so unsupported options no longer appear accepted without effect.

## [2.22.0] - 2026-07-18

### Added
- **Pull request and release publishing automation** — Added fail-closed developer tooling for LLM-assisted pull request and commit-message generation, exact dry-run previews, PR-gated release promotion, immutable release-head checks, and idempotent annotated tag publishing.
- **Test-only-green plan evidence** — Added a bounded evidence mode for test-only contracts whose honest pre-implementation state is already green, with writable-path enforcement and explicit provenance instead of fabricated red failures.

### Changed
- **Lower-ceremony plan revisions** — Preserved valid red or test-only-green evidence automatically for contract-preserving revisions, excluded Outcome bookkeeping from contract hashes, and hardened stash-backed sessions for sibling changes, untracked creates, staged state, dependency drift, and YAML-native scalar normalization.
- **Review convergence guidance** — Updated distributed Claude and Codex workflows with exhaustive single-pass review, blocking-versus-advisory classification, bounded fix iteration, and baseline-aware verification recipes.

### Fixed
- **Django behavioral test discovery** — Recognized app-level `tests.py` modules consistently during artifact validation and plan-lock hashing, preventing false E200 and missing-test-hash failures.
- **Unreadable manifest and revision diagnostics** — Reported structured plan status for unreadable manifests and made stash-backed revision failures actionable without weakening declared-surface protections.

## [2.21.1] - 2026-07-14

### Fixed
- **Path-backed artifact identities** — Canonicalized Svelte state-module identities across direct, tsconfig-alias, and barrel imports, and recognized narrowly validated assignment-based Python `load_module` calls so path-backed modules and hyphenated hook scripts avoid false E200 failures.
- **Legacy plan-lock migration** — Added a fail-closed `--legacy-baseline` workflow for completed manifests that predate plan locks, recording separate green provenance without fabricating red-phase evidence or accepting weakened contracts.
- **Plan revision and removal audits** — Preserved declared SQL behavioral files during stash-backed plan revisions and supported verified ownerless module-attribute removals without weakening supersession checks.
- **pgTAP red evidence** — Added a fail-closed pgTAP adapter with early-exit, override, marker-spoofing, and clustered-file-option hardening so legitimate PostgreSQL red phases can be captured safely.
- **Removed test artifact guidance** — Added a targeted remediation hint when `removed_artifacts` incorrectly contains `test_function`, explaining that test artifacts do not need removal entries while preserving existing schema diagnostics.

## [2.21.0] - 2026-07-11

### Added
- **After-action run evaluation** — Added `maid evaluate run` and `maid evaluate compare` for deterministic evidence reports and cross-run aggregation by agent provenance, with explicit handling for missing or malformed evidence.
- **Advisory run review workflow** — Added deterministic `maid evaluate prompt`, `validate`, and `render` stages plus the distributed `maid-run-review` skill, keeping model access outside the runner and requiring evidence-backed citations.
- **Agent provenance records** — Added optional agent provenance to Outcomes, plan locks, lock revisions, status output, and learned Outcome indexes while preserving compatibility with legacy records.
- **Plan revision contract deltas** — Plan-lock revisions now record runner-computed artifact, file-scope, and validation-command deltas from locked snapshots instead of relying only on author-written reasons.
- **Managed MAID pre-commit provisioning** — `maid init` can install and refresh a byte-preserving MAID verification block while retaining user-owned hooks and respecting existing repository hook dispatchers.

### Changed
- **Task-scoped pre-commit verification** — Consolidated generated MAID hooks into one fail-fast `maid verify` gate scoped to changes since `HEAD`, so brownfield repositories enforce the current task without inheriting unrelated historical debt.
- **Strict coverage migration inventory** — Promoted the current strict-delta evidence into an explicit migration inventory and synchronized implementer guidance for strict validation gates.
- **Agent skill scope guidance** — Clarified across distributed Claude and Codex payloads that `files.scope` and `files.delete` are writable task scope while `files.read` remains read-only context.
- **Release version metadata** — Bumped the package version to `2.21.0`.

### Fixed
- **Plan-lock test classification** — Reused semantic test discovery when creating and enforcing plan locks so production modules with test-like names are not sealed as behavioral evidence, while malformed tests still fail closed.
- **Historical verification safety** — Hardened task-scoped file tracking and historical lock compatibility, including deleted or changed locked tests, stale snapshots, and validate-command preservation.
- **Portable initialized payloads** — Removed maid-runner-specific assumptions from installed workflow guidance, preserved user-owned Claude hook entries, routed generated hooks through project launchers, and made generated advisory ignores conflict-safe.
- **Draft promotion references** — Rewrote exact argv-form draft self-references during manifest promotion without changing unrelated embedded paths or list semantics.
- **JavaScript JSDoc returns** — Recognized JSDoc return annotations for JavaScript and JSX while retaining native TypeScript annotation enforcement.

## [2.20.0] - 2026-07-05

### Added
- **Strict validation delta reporting** — Added strict-preview delta reporting so migration work can see diagnostics unique to future strict validation gates without changing default exit semantics.
- **Theme-aware Outcome recall** — Added theme-aware recall annotations and planner guidance that can use validated Outcome digest narratives while preserving deterministic fallback behavior.
- **Outcome enrichment hypotheses** — Added an optional grounded improvement-hypotheses channel to enrichment digests for advisory future-work signals.

### Changed
- **Self-improvement audit inputs** — Fed validated Outcome digest context into self-improvement audit workflows so recurring lessons and improvement hypotheses can guide future draft queues.
- **Lesson-type capture guidance** — Strengthened Outcome capture guidance to reuse existing lesson_type vocabulary before coining new values.
- **Release version metadata** — Bumped the package version to `2.20.0`.

### Fixed
- **Outcome digest staleness controls** — Hardened stale digest handling across `maid learn`, `maid recall`, and enrichment validation flags so stale advisory data is explicit rather than silently trusted.
- **Strict defaults migration checks** — Extended pytest config addopts protection and default-hook exemptions so strict migration diagnostics stay proportionate.
- **Verify warning labels and changed-scope behavior** — Kept verify summary warning labels honest and skipped changed-scope checks on clean trees without a baseline.

## [2.19.1] - 2026-07-01

### Added
- **Verify summary output** — Added opt-in `maid verify --summary` text and JSON output that separates blocking stages from deduplicated warning groups while preserving raw warning counts.

### Changed
- **Agent handoff guidance** — Updated Claude and Codex MAID guidance to prefer `maid verify --summary --require-plan-lock --require-red-evidence` for handoff and review flows.
- **Instruction payload version** — Bumped the init instruction payload version so installed agent guidance can be detected as stale after the summary-first handoff update.

### Fixed
- **Warning-heavy verify readability** — Kept failed warning-only validation stages compact in summary output so downstream repositories with repeated warnings show one blocking count line plus deduplicated warning groups instead of raw diagnostic storms.

## [2.19.0] - 2026-06-30

### Added
- **Outcome enrichment workflow** — Added deterministic `maid enrich` prompt, validate, and render commands plus the core digest validation and rendering policy for advisory Outcome theme maps.
- **Outcome enrichment agent skill** — Added the distributed `maid-outcome-enrich` skill for Claude and Codex so model-backed digest generation stays outside the deterministic runner.
- **Theme-mapped insights** — Added `maid insights --theme-map` so validated enrichment digests can group recurring Outcome lessons by canonical theme.

### Changed
- **Planner insight guidance** — Updated planner payloads to prefer a validated theme-map digest when present while keeping plain `maid insights` as the mandatory fallback.
- **Enrichment prompt quality** — Strengthened enrichment prompt inputs and validation warnings for low coverage, singleton-heavy themes, and single-source digest entries.
- **Codex MAID guidance** — Clarified that production files listed only in `files.read` are read-only context and that no-artifact wiring belongs in `files.scope`.
- **Release version metadata** — Bumped the package version to `2.19.0`.

### Fixed
- **CLI help coverage** — Filled visible argparse option help text across the CLI without changing option names, defaults, choices, or dispatch behavior.
- **Scope-only stash revision** — `maid plan revise --stash` now includes `files.scope` implementation files in the temporary stash target set while keeping `files.read` production files read-only.
- **Generated enrichment artifacts** — Ignored generated outcome enrichment prompt artifacts so local advisory files do not leak into release diffs.
- **Outcome enrich model guidance** — Relaxed skill guidance so agent-side generation can use the hosting agent's available model access or a user-selected model while preserving cloud privacy disclosure.

## [2.18.0] - 2026-06-27

### Added
- **Stash-backed plan revision** — Added a `maid plan revise --stash` workflow so implementation feedback can be revised through a temporary clean worktree while preserving local lifecycle artifacts.
- **Instruction payload versioning** — `maid init` now records and reports the installed MAID Runner and instruction payload versions so stale generated agent guidance can be detected explicitly.
- **Outcome learning loop guidance** — Distributed guidance for using completed Outcomes in planning, implementation, review, onboarding, and auditor cadence workflows, including Codex parity for the auditor payload.
- **Recall related-match scoring** — Outcome recall now gives related-path and related-tag matches explicit scoring weight when building planning context.

### Changed
- **Draft workflow payloads** — Refreshed generated Claude, Codex, and packaged onboarding guidance so draft recall, plan locks, promotion, review, Outcome capture, and `maid learn` stay aligned across init payloads.
- **Release version metadata** — Bumped the package version to `2.18.0`.

### Fixed
- **Scope-only file tracking** — `files.scope` source files now count as tracked inventory, so strict `maid verify` no longer fails on intentional no-artifact Svelte route, prop-only, or config files while preserving registered-file failures for read-only production files.
- **Fast `maid test` contract** — `maid test` now keeps its manifest-declared command surface fast-only and blocks accidental E2E coverage from leaking into the default release gate.
- **Stash revise lifecycle files** — `maid plan revise --stash` tolerates lifecycle metadata dirt created by the revision workflow instead of failing on its own bookkeeping.
- **Quiet validate command caching** — Cached `maid validate` test-command checks now preserve quiet-mode behavior instead of treating quiet output as a cache miss.
- **Python skill script identity** — Behavioral coverage now recognizes hyphenated MAID skill scripts as their canonical import identities, avoiding false `E200` gaps.
- **TypeScript object-return stubs** — TypeScript implementation validation now detects object-return stub patterns that previously escaped placeholder checks.

## [2.17.1] - 2026-06-25

### Changed
- **MAID agent guidance** — Centralized Claude guidance through `AGENTS.md` and documented an optional planning-handoff mode for multi-agent MAID work.

### Fixed
- **TypeScript assertion scanning** — Assertion checks now handle nested callback blocks before `expect()`, avoiding false `E210` warnings in Vitest/Jest tests.
- **Svelte 5 prop artifacts** — Svelte validation now collects direct `$props()` object destructuring from instance scripts as component-owned attribute artifacts while excluding module scripts.

## [2.17.0] - 2026-06-24

### Added
- **Daemon validation workflow** — Added daemon-resident validation caching, verify protocol support, TCP transport, and a diagnostic daemon client command.
- **Validator plugin distribution** — Added entry-point validator discovery, validator listing, a conformance kit, and plugin authoring guidance.
- **User-level MAID onboarding** — Added `maid skills install` plus packaged Claude and Codex user-skill payloads for installing the MAID onboard skill outside a repository init.
- **Manifest file scoping** — Added scope-only manifest files so contracts can declare files that are validated for worktree scope without requiring implementation artifacts.
- **Release and CI diagnostics** — Added SARIF output for validate and verify, GitHub Actions SARIF integration, error-code registry export, and CI consumption guidance.
- **MAID workflow gates** — Added plan locks, red-phase evidence checks, artifact coverage and knockout gates, edit-time scope hooks, active task commands, and structured retry/failure packets.
- **Incident and recall tooling** — Added incident capture/export/suggestions plus manifest recall and planning packet support for agent workflows.

### Fixed
- **Agent payload distribution** — `maid init` now installs only distributable Codex skill payloads, preventing internal source-only skills from leaking into generated init output.
- **Claude hook compatibility** — Scope-check hooks now accept Claude stdin envelope payloads as well as direct file-change input.
- **Workflow readiness enforcement** — Required Outcome capture before ready handoff and refreshed Outcome learning guidance after capture.
- **CLI and manifest safety** — Rejected abbreviated CLI option prefixes, preserved red evidence during plan revision, migrated plan locks during draft promotion, and preserved multiline YAML style on promote.

## [2.16.3] - 2026-06-03

### Fixed
- **`maid verify` warning policy** — Created-order chain diagnostics (`E118` and `E119`) remain visible in verify output and JSON, but no longer fail the default verify gate.

## [2.16.2] - 2026-06-03

### Fixed
- **Manifest chronology warnings** — Removed the date-based cutoff from active unsequenced `created` timestamp diagnostics so ambiguous historical manifests now warn too.
- **Sequenced manifest warning scope** — Kept date-only `created` warnings scoped to manifests without `sequence_number`, since sequenced manifests already have explicit ordering.
- **Created tie messaging** — Duplicate unsequenced `created` warnings now state that event ordering falls back to the manifest slug for deterministic ties.

## [2.16.1] - 2026-06-03

### Added
- **Manifest promotion CLI** — Added `maid manifest promote` so draft manifests can be validated, cleaned for active lifecycle use, and moved into `manifests/` through the runner.

### Changed
- **Manifest creation timestamps** — `maid manifest create` now records full UTC `created` timestamps with time, preventing new drafts from tying on date-only metadata.
- **Manifest chronology diagnostics** — Chain analysis now warns about future manifests that keep imprecise or duplicate `created` timestamps when no sequence number is available.

### Fixed
- **Draft promotion safety** — Promotion rejects invalid manifest names, malformed YAML, duplicate YAML keys, and schema-invalid drafts before writing active manifests, and it avoids partial output or draft deletion on failure.

## [2.16.0] - 2026-06-01

### Added
- **Runner graph CLI surfaces** — Added runner-owned graph query, export, and analyze APIs and CLI behavior for active manifest-chain graphs, deterministic JSON output, and file dependency analysis.
- **Local benchmark harness** — Added `maid benchmark` for timing validation gates across local projects with JSON and Markdown report output support.
- **CI/CD guidance and reusable workflows** — Added reusable GitHub Actions templates for MAID validation and test gates, plus cross-platform CI/CD integration guidance for GitHub Actions, GitLab CI, Jenkins, CircleCI, and shell pipelines.
- **Troubleshooting guide** — Added a MAID troubleshooting guide covering validation, chain, scope, outcome, and workflow issues, exposed through `maid howto troubleshooting`.

### Changed
- **Release and init guidance** — Updated generated `maid init` Claude and Codex guidance so new MAID-enabled repositories require draft promotion outcomes and post-review Outcome capture.

### Fixed
- **Validation text output** — Single validation, batch validation, and verify text output now surface available error locations and suggestions while preserving JSON and quiet-mode contracts.
- **Svelte component artifacts** — Svelte implementation collection now synthesizes component function artifacts from `.svelte` file stems so private script helpers cannot satisfy component contracts.

## [2.15.0] - 2026-05-31

### Added
- **Manifest Outcome workflow** — Added typed Outcome records for completed manifests, deterministic `maid learn`, `maid recall`, and `maid insights` commands, plus guidance that feeds validated outcomes back into MAID planning, implementation, review, and self-improvement loops.
- **Codex init payload support** — `maid init --tool codex` now installs packaged repo-owned Codex skill payloads, updates the managed AGENTS.md MAID section, and prunes only manifest-declared stale payload paths while preserving custom files.
- **Parallel `maid test` execution** — `maid test` can execute compatible command groups in parallel while preserving validation-command semantics.

### Changed
- **Agent skill distribution** — Ported self-improvement and validation-hardening skills to Claude, added repo-local Codex skill copies, and aligned generated skill payload checks across source and packaged distributions.
- **Validation and runner internals** — Extracted CLI parser registration helpers and test-runner stream orchestration, and archived completed cleanup, performance, and Outcome planning inventory after promotion.
- **Package metadata** — Modernized release metadata to SPDX license strings and raised the setuptools build backend floor required to parse that metadata.

### Fixed
- **Pytest configuration injection** — Validation now rejects `pyproject.toml` pytest `addopts` bypass attempts instead of allowing project config to smuggle unsupported pytest arguments.
- **Codex skill health probes** — Replaced stale skill examples that used unsupported `maid test --quiet` and `maid verify --keep-going --quiet` forms with supported JSON-output probes.
- **Watch-mode dependency coverage** — Missing-watchdog coverage is now deterministic even when the optional watch extra is installed.

## [2.14.0] - 2026-05-29

### Added
- **MAID Runner self-improvement skill** — Added a repo-local skill and backlog for synthesizing implementation-review findings, validation friction, and workflow lessons into scoped MAID improvement work.
- **Brownfield TypeScript contract coverage** — Added behavioral coverage for frontend TypeScript contracts that exercise parser and implementation validation behavior in brownfield code.

### Changed
- **Manifest lifecycle enforcement** — Active manifests now require explicit lifecycle metadata, and consumed draft epics are archived out of the active planning queue.
- **Roadmap maintenance** — Refreshed the self-improvement and performance backlog documents to reflect current validation, cleanup, and optimization priorities.

### Fixed
- **TypeScript compiler resolver cache state** — Compiler-backed import resolution now tracks project state needed for cache correctness across batched resolver sessions.
- **Validation command integrity** — `uv run` commands with runner options are recognized correctly before the underlying test command is checked.
- **Superseded manifest noise** — Retired grandfathered chain diagnostics that no longer apply to the active manifest lifecycle model.

## [2.13.0] - 2026-05-27

### Added
- **Batched TypeScript compiler resolution** — TypeScript import and re-export resolution can now reuse a compiler resolver session for compatible validation work, reducing repeated Node process startup while preserving single-request fallback behavior.
- **TypeScript resolver session coverage** — Added behavioral coverage for batched import/re-export requests, timeout fallback, malformed response fallback, cache clearing, and package/export resolution parity.

### Changed
- **Validation cache reuse** — `maid verify` now shares validation caches across compatible validation stages within one command, reducing duplicate artifact collection and parse work.
- **Assertion and test discovery caching** — Assertion checks and validation test artifact discovery now reuse cached results during a validation invocation.

### Fixed
- **Cache invalidation hardening** — TypeScript re-export and validation-test caches now account for relevant source/config changes so stale cache entries do not survive edits.
- **Compiler fallback caching** — TypeScript barrel re-export resolution now caches compiler fallback decisions for unresolved local entry cases without hiding later source changes.

## [2.12.0] - 2026-05-25

### Added
- **Validation coverage migration** — Added domain-focused characterization manifests and tests for validation behavior while retiring the legacy `tests/core/test_validate.py` coverage surface.
- **Performance diagnostics backlog** — Added the next diagnostics draft queue for assertion/test discovery caching, TypeScript compiler batching, and shared `maid verify` validation cache scope.

### Changed
- **Validation performance** — Cached manifest chains per invocation, shared Python AST parsing across validation phases, cached test artifact tables across manifests, and batched compatible package-runner validation commands.
- **Validation internals** — Extracted shared validator parse-error handling and focused validation-engine orchestration coverage while preserving public CLI behavior.

### Fixed
- **Package-runner command discovery** — Validation command handling now detects package runner working directories before executable resolution, improving `pnpm`/`vitest` command validation.
- **Verify warning policy** — `maid verify` now keeps `BaseValidator` default-hook E310 diagnostics visible but advisory while preserving blocking behavior for real stub warnings.

## [2.11.0] - 2026-05-21

### Changed
- **Lean validation refactor** — Extracted focused helpers from core validation, test-runner orchestration, command integrity, command batching, and Python behavioral reference collection while preserving existing CLI behavior.

### Added
- **Validation characterization coverage** — Added coverage for behavioral validation, required imports, file-scope gates, strict mode, validate-all chaining, command normalization, command execution, and Python behavioral scope/reference handling.

## [2.10.1] - 2026-05-20

### Changed
- **Validator hardening guidance** — Documented the repository constraint to avoid broad custom control-flow analyzers for validator hardening, preferring runtime-backed evidence, existing parser/compiler services, or deliberately narrow syntactic checks with documented limits.

### Fixed
- **Django dotted test target validation** — `maid validate` and `maid test` now accept Django-style dotted test labels in validation commands while preserving strict rejection for non-test-runner commands and untracked test targets.

## [2.10.0] - 2026-05-19

### Added
- **`maid serve` validator daemon** — Added a long-lived Unix-socket NDJSON daemon for low-latency `validate` and `ping` requests, including startup-bound project roots, path-escape rejection, bounded request frames, atomic pidfiles, locked-down socket permissions, and request-level error responses.
- **Daemon reference documentation** — Added `docs/maid-serve.md` plus README, CLAUDE.md, and `maid howto serve` pointers covering the protocol, security model, CLI flags, and example client usage.
- **MAID planning skills and draft queues** — Added performance-optimization and cleanup/refactor planning skills, with draft queues for manifest-chain caching, shared AST reuse, test-artifact caching, validation-engine characterization, and parse-error extraction work.

## [2.9.4] - 2026-05-18

### Fixed
- **Python `importlib` dynamic module coverage** — Identity-backed E200 coverage checks now accept literal `importlib.import_module()` aliases for modules that cannot be imported with normal syntax, including numeric Django migrations, while preserving strict rebinding and shadowing checks so stale aliases cannot satisfy coverage.

## [2.9.3] - 2026-05-18

### Fixed
- **Python `src/` layout behavioral coverage** — Identity-backed E200 coverage checks now treat `src.foo.bar` manifest identities and `foo.bar` test imports as the same module when `src/` is used as a Python source root, while preserving strict identity checks for unrelated prefixes and import-only placeholders.

## [2.9.2] - 2026-05-18

### Added
- **Post-030 validation hardening roadmap** — Added draft manifests and backlog coverage for identity-backed behavioral validation, validate-command execution enforcement, and strict `maid verify` behavior.

### Changed
- **`maid verify` strictness** — `maid verify` now runs strict gates by default and reports that strict mode in both text and JSON output.

### Fixed
- **Identity-backed behavioral coverage** — Behavioral validation now rejects fake coverage from import-only references, shadowed/rebound names, local type-only references, assignment/delete targets, and unrelated constructor keyword usage while preserving legitimate Python and TypeScript references.
- **Validation command integrity** — Manifest validation commands must execute real test runners, and `maid verify`/`maid test` now fail loudly for non-executing or bypassed validation commands.
- **Coherence JSON output** — `maid validate --coherence --json` now emits a single JSON document, including failure cases, instead of mixing multiple JSON payloads.

## [2.9.1] - 2026-05-17

### Added
- **`maid verify` release gate** — Added a combined verification command that runs schema, behavioral, implementation, coherence, file-tracking, worktree-scope, and manifest test gates with text and JSON output.
- **Validation hardening manifests** — Added the MAID validation hardening manifest set covering empty manifest discovery, coherence failure behavior, path-escape rejection, duplicate YAML keys, file tracking, `--run-tests`, worktree scope, and integration fixture coverage.

### Fixed
- **Behavioral coverage identity hardening** — Python and TypeScript implementation validation now reject import-only references, shadowed local references, type-only references for runtime artifacts, assignment/delete targets, and unrelated keyword arguments as fake behavioral coverage.
- **Python reference collection accuracy** — Function-local imports, module rebinding, lambda/comprehension scopes, walrus and match captures, starred targets, runtime decorators/default values, and constructor keyword ownership now preserve real behavioral identity.
- **TypeScript reference collection accuracy** — Control-flow, switch, destructuring, namespace placeholder, local type declaration, and generic type-parameter cases now preserve the distinction between runtime value references and type-only references.
- **Strict validation coverage** — Existing loop/result tests now assert result fields directly so stricter validation no longer relies on dataclass constructor keyword names as coverage.

## [2.9.0] - 2026-05-15

### Added
- **Supersession artifact-preservation audit** — `maid validate` now reports dropped public artifacts across supersession edges so replacement manifests cannot silently shrink the validation surface.
- **`maid audit supersessions` CLI** — Added a dedicated audit command with text/JSON output, quiet mode, legacy sealing, custom lock path support, and explicit unseal handling.
- **Legacy grandfather lock** — Added `.maid/legacy-grandfathered.lock` support so brownfield repositories can seal existing supersession drops by superseding manifest content hash while still blocking new or changed drops.
- **Artifact-level removals** — Added the `removed_artifacts` manifest field plus `E311` validation so intentional symbol removals are checked against current source code instead of trusted as self-attestation.

### Fixed
- **TypeScript computed key behavioral coverage** — Computed object keys, subscript keys, and literal computed subscript keys now count as behavioral references for declared TypeScript attribute artifacts.

## [2.8.3] - 2026-05-14

### Fixed
- **Directory-wide manifest validation scope** — `maid validate --manifest-dir manifests` now recursively includes nested active manifests instead of only top-level files.
- **Inactive-directory hiding protection** — Unmarked active-looking v2 manifests hidden under `manifests/drafts/` or `manifests/v1-archive/` now fail validation with `E109`, while marked draft inventory and legacy v1 archive manifests remain excluded from the active chain.

## [2.8.2] - 2026-05-14

### Added
- **Next-wave MAID refactor manifests** — Added the follow-up maintainability draft set for parser, collector, export-scanner, and graph traversal cleanup work.

### Changed
- **Validation internals** — Extracted TypeScript parse-session handling, TypeScript behavioral and implementation collectors, Python implementation collection, TypeScript export scanning, and graph traversal helpers into smaller focused modules.

### Fixed
- **Review-readiness gaps** — Tightened manifest and scanner behavior found during readiness review without changing public CLI behavior.
- **Scoped implementation test discovery** — Validation commands that change directories before running tests, such as `cd apps/frontend && pnpm vitest run src/current.test.ts`, no longer cause MAID to recursively parse the command working directory as an unrelated test tree.
- **Vitest TypeScript import-original mocks** — TypeScript behavioral parsing now tolerates valid `importOriginal<typeof import("...")>()` mock syntax while preserving normal parse-error reporting and runtime expression parsing.

## [2.8.1] - 2026-05-13

### Added
- **Angular and React TypeScript coverage** — Added characterization coverage for Angular decorators, signal-style inputs/outputs, React function components, wrapped components, companion files, and snapshot behavior.
- **Clean-code refactor roadmap** — Added the v2.8 validation maintainability roadmap and implementation manifests for extracting validation helpers.

### Changed
- **Validation internals** — Split JavaScript/TypeScript import scanning, validation test discovery, `test_function` contract checks, implementation-file validation, tsconfig path handling, and TypeScript collectors into focused helper modules while preserving public validation behavior.
- **Graph query boundaries** — Simplified graph query parser, executor, and facade internals with characterization coverage for result shapes and cycle detection.

### Fixed
- **Schema-only validation mode** — Restored `maid validate --mode schema` for manifest readiness checks without implementation validation.
- **React composed wrapper extraction** — `memo(forwardRef(...))` exports are now collected as function components instead of attributes.
- **CLI reference consistency** — README validation options now include `schema` alongside behavioral and implementation modes.

## [2.8.0] - 2026-05-12

### Added
- **Draft implementation automation** — Added Codex and Claude MAID draft loop tooling, draft workflow documentation, and parser-replacement characterization manifests/tests to support manifest-by-manifest implementation batches.

### Fixed
- **Loop commit integrity and import validation** — Hardened READY commit packet enforcement, restored manifest/test contract coverage, and tightened TypeScript required-import resolution for aliases, package exports, and barrel re-exports without reintroducing validation false positives.

## [2.7.3] - 2026-05-09

### Fixed
- **TypeScript validation performance** — Resolved the compiler-backed validation slowdown by using fast local resolution for provable relative imports, `baseUrl` imports, tsconfig path aliases, and local re-export identities while preserving TypeScript compiler fallback for ambiguous aliases, package shadows, and unresolved re-export forms.
- **`maid test` Vitest batching** — Compatible `vitest run` commands now batch like pytest commands, reducing repeated test-runner startup while keeping unsafe Vitest flags such as `--shard` and `--allowOnly` sequential.

## [2.7.2] - 2026-05-07

### Fixed
- **Claude MAID init payload cleanup** — `maid init --tool claude` now installs the current `.claude/skills` payload and implementation-review agent, prunes prior MAID-managed legacy files during re-init, and preserves project-owned Claude assets.

## [2.7.1] - 2026-05-07

### Fixed
- **Claude MAID skill repo install** — `maid init --tool claude` installs the current MAID-only Claude skills, agents, commands, and marked `CLAUDE.md` guidance for shared team repositories.
- **Python 3.10 CI compatibility** — Test coverage for package data uses a `tomli` fallback when `tomllib` is unavailable.

## [2.7.0] - 2026-05-07

### Added
- **Compiler-backed TypeScript identity resolution** — Added a TypeScript compiler resolver bridge for source-accurate symbol identity across tsconfig paths, workspace package boundaries, package imports, barrels, and re-exports.
- **TypeScript artifact edge-case extraction** — Added support for computed property artifacts, type alias targets, and generic type parameter storage so manifest declarations can model richer TypeScript surfaces.

### Changed
- **TypeScript resolver packaging** — Bundles the compiler resolver runtime with the Python package and adds TypeScript as a private development dependency for identity-resolution tests.

### Fixed
- **TypeScript resolver cache stability** — Fixed compiler resolver caching so repeated validations reuse resolution state without leaking incorrect identities between files or projects.

## [2.6.0] - 2026-05-06

### Added
- **TypeScript identity edge-case coverage** — Added characterization and implementation support for package imports, namespace re-exports, recursive barrels, workspace package boundaries, `tsconfig` path aliases, and ESM/CJS barrel identities so artifact matching remains source-accurate across common module topologies.

### Changed
- **TypeScript extraction depth** — Expanded implementation artifact extraction to better handle overload signatures, decorated declarations, anonymous default exports, computed method names, and generic base-type formatting while preserving the existing validator API.

### Fixed
- **TypeScript import/reference scanning accuracy** — Replaced brittle regex-driven required-import and re-export identity paths with parser-backed logic to reduce false matches and align behavioral validation with real symbol resolution.

## [2.5.2] - 2026-05-06

### Fixed
- **`maid test` auto-batch behavior** — Restored automatic command batching defaults so compatible multi-manifest pytest commands run in grouped batches when no explicit batch flag is provided.
- **Mixed command batch compatibility** — `maid test` now preserves optimized batching for compatible command groups while safely running incompatible validation commands separately.
- **TypeScript prop attribute behavioral coverage** — Member-expression property reads in tests now count as usage for declared TypeScript `kind: attribute` artifacts, aligning behavioral validation with real object/interface property access patterns.

## [2.5.1] - 2026-05-06

### Fixed
- **TypeScript behavioral attribute coverage** — TypeScript tests that access object or interface properties through member expressions such as `input.make` now count as references for declared `kind: attribute` artifacts, eliminating artificial same-named local bindings just to satisfy E200.
- **Namespace member identity preservation** — TypeScript behavioral collection continues to preserve import-source identity for namespace calls such as `utils.go()`, even when plain property references with the same name appear earlier in a test file.

## [2.5.0] - 2026-05-05

### Added
- **Manifest temptations section** — Manifests can now declare concise task-specific implementation risks paired with concrete "do instead" procedures. The v2 schema validates `temptations` as a capped list of one to five `{risk, instead}` entries, and manifest load/save preserves the section near the top of the document.
- **`maid manifest create --temptation`** — Manifest scaffolding can now include temptations using `risk::instead` arguments, with CLI validation preventing malformed or over-limit manifests.
- **MAID skill reinforcement** — Planner and implementer skills now guide agents to write lean temptations, adversarially review plans for likely gaming paths, and restate relevant risk/procedure pairs before implementation.

## [2.4.0] - 2026-04-26

### Added
- **Semantic Reference Index** — Identity-aware artifact matching for Python, TypeScript, and Svelte. Artifacts now carry `module_path`, `import_source`, and `alias_of` metadata so validators can distinguish same-named symbols across modules instead of falling back to name-only matching. Includes one-level barrel re-export resolution through `__init__.py` (Python) and `index.ts(x)` (TypeScript/Svelte).
- **Manifest event-log system** — Manifests can now declare optional `sequence_number` and `version_tag` fields. `ManifestChain.event_log()` returns all manifests (including superseded) sorted by `sequence_number` → `created` → `slug`, providing a deterministic historical record.
- **Event-log conflict diagnostics** — `ManifestChain.diagnostics()` now detects duplicate sequence numbers (ERROR E107) and non-monotonic sequence ordering vs created timestamps (WARNING E108), plus mixed numbering detection (WARNING E106).
- **`event_log_until()` query API** — Point-in-time event-log queries: filter by `sequence_number` (prefix up to N) or `version_tag` (through first matching tag). Sequence queries include only sequenced manifests.
- **`replay_until()` replay preview API** — Returns effective artifacts per file at a point in the event log, applying prefix-scoped supersession and delete handling.
- **`maid chain log` CLI** — Read-only event-log viewer with text table and JSON output. Supports `--until-seq`, `--version-tag`, and `--active` flags.
- **`maid chain replay` CLI** — Read-only replay preview with text and JSON output. Supports `--until-seq` and `--version-tag` flags.

### Fixed
- **Svelte component import identity** — `resolve_relative_ts_import` now strips known source extensions (`.svelte`, `.ts`, `.tsx`, etc.) from resolved specifiers, ensuring `import Foo from "./Foo.svelte"` matches the extensionless module identity.

## [2.3.1] - 2026-04-25

### Fixed
- **Svelte test body extraction** — Svelte validator now delegates test body extraction to the TypeScript validator, eliminating code duplication and inheriting all TypeScript validation improvements.
- **File discovery noise reduction** — `discover_source_files` now excludes `htmlcov`, `examples`, and `scripts` directories, skips empty/docstring-only `__init__.py` marker files, and recognizes `conftest.py` as a test file. Validation engine also passes `respect_gitignore=True` explicitly for consistent file tracking.

## [2.3.0] - 2026-04-24

### Added
- **Chain-aware 4-guard `test_function` validation** — Hardens behavioral test validation so that `test_function` artifacts are enforced across the active manifest chain with four guards: declaration presence, file existence, AST-level function definition, and non-stub body. Closes bypasses where prior manifests could silently satisfy a later manifest's test coverage claim.
- **Isolated validator registries** — The validator registry is now isolated per validation run, preventing cross-run leakage of registered language validators and making validator state deterministic.
- **Opt-in loud ArchSpec e2e import failures** — The ArchSpec pipeline e2e test raises `RuntimeError` at module collection when the sibling `arch-spec` backend is discoverable on disk but its Python dependencies are missing, gated behind `MAID_ARCHSPEC_E2E_STRICT=1`. The default (unset) behavior is a clean pytest skip so routine `make test` runs work without arch-spec's dependencies installed.
- **MAID agent skills** — New `skills/` directory with Claude Code and Codex agent skills: `maid-planner`, `maid-implementer`, `maid-evolver`, and `maid-auditor`. Adds `docs/agent-skills.md` describing the agent workflow.

### Fixed
- **Manifests synced with validation hardening** — Project manifests updated to satisfy the stricter `test_function` and structural validation rules introduced in this release.

### Changed
- **`.codex` excluded from version control** — Codex runtime files are now gitignored.

## [2.2.4] - 2026-04-04

### Added
- **E220 test coverage enforcement** — Implementation validation now checks that declared artifacts have corresponding test coverage, ensuring behavioral tests exist for all manifest-declared artifacts.

### Fixed
- **Strict validation with active chain** — When a manifest chain is active, validation now correctly enforces strict mode for `files.create` entries, closing a loophole where permissive EDIT mode was incorrectly applied to files that should be strictly validated.

## [2.2.3] - 2026-04-04

### Fixed
- **E320 import path normalization** — Python path-style imports (e.g., `path/to/module`) are now normalized to dotted form (`path.to.module`) before matching against declared imports in E320 validation.
- **Strict mode E301 for test files** — Test files are now exempt from strict mode E301 checking, preventing false positives on test helpers and fixtures.
- **Parent privacy inheritance** — `is_private` now correctly inherits parent class privacy for nested artifacts, and strict mode is relaxed for structural artifacts (classes containing only private members).
- **Maid test uv run** — `maid test` now correctly invokes test commands via `uv run`, fixing execution failures in virtual environments.
- **Dependency false positives** — Dependency validation no longer produces false positives for standard library and common third-party imports.

### Changed
- **Test coverage** — Comprehensive coverage audit increased test coverage from 83% to 92% (688 to 948 tests).

## [2.2.0] - 2026-04-03

### Added
- **Behavioral depth validation** — Three new opt-in checks to catch hollow implementations: `E310 STUB_FUNCTION_DETECTED` (Python AST and TypeScript tree-sitter detect pass/ellipsis/NotImplementedError bodies), `E210 MISSING_ASSERTIONS` (test functions must contain assert/expect), `E320 MISSING_REQUIRED_IMPORT` (new `imports` field on FileSpec for required import verification). All opt-in via `check_stubs`/`check_assertions` params.
- **Bootstrap command** — `maid bootstrap` batch-discovers source files in existing projects and generates snapshot manifests for gradual MAID adoption. Supports exclude patterns, .gitignore respect, dry-run, and multiple output modes.
- **Self-snapshot manifests** — Added MAID manifests for the maid-runner packages themselves (dogfooding).

### Fixed
- **Behavioral attribute visitor** — Dot-notation attribute access (e.g. `report.captured`) now collected during behavioral validation.
- **Keyword argument collection** — Constructor kwargs like `Foo(bar=1)` now register `bar` as a used artifact in behavioral validation, fixing false failures on dataclass attributes.
- **Re-export detection** — `ImportFrom` in `__init__.py` files now recognized as defined artifacts during implementation validation.
- **Snapshot parse error surfacing** — `generate_snapshot()` raises `SnapshotError` on parse failures instead of silently returning empty manifests.
- **Chain validation performance** — Cached `active_manifests()` and pre-built chain passing in `validate_all` reduces validation from O(n²) to O(n) — 22x speedup (3.6s → 161ms for 37 manifests).

## [2.1.0] - 2026-03-26

### Added
- **Three-stream validation support** — Acceptance testing framework with `AcceptanceConfig` and `TestStream` for validating arch-spec → MAID Runner → implementation pipelines. Supports input/output/acceptance streams with configurable validation rules.
- **Brownfield bootstrap** — `maid bootstrap` command generates v2 YAML manifests from existing codebases, enabling gradual adoption of MAID v2 without rewriting manifests from scratch.

### Fixed
- **Top-level package exports** — `AcceptanceConfig` and `TestStream` exported from `maid_runner` package for direct import.
- **Stale Makefile reference** — Removed reference to deleted `scripts/validate_all_manifests.py` in `make test` target.

## [2.0.1] - 2026-03-26

### Fixed
- **Annotated self-attribute detection** — `self.name: str = value` in `__init__` was silently missed by the Python validator (only untyped `self.name = value` was detected). Found during end-to-end pipeline testing with arch-spec generated manifests.
- **Strict mode relaxed by manifest chain** — When multiple manifests reference the same file (created by one, edited by later ones), validation now uses permissive mode. Fixes false positives on evolved files.
- **Parameter type comparison by name** — Matches parameters by name instead of position, fixing false E302 errors when code has extra params (e.g., MCP `ctx: Context`).
- **V1 compat: snapshot+editableFiles stays permissive** — V1 manifests with `taskType: "snapshot"` + `editableFiles` were incorrectly converted to strict mode. The `editableFiles` section now correctly stays permissive.
- **ValidationResult.success only counts errors** — Warnings (E304) no longer cause `success=False`.

## [2.0.0] - 2026-03-26

### Changed (Breaking)
- **Library-first architecture** — Primary interface is now a Python library (`from maid_runner import validate`). CLI is a thin wrapper. Ecosystem tools (maid-lsp, maid-runner-mcp, maid-agents) can import directly instead of subprocess wrapping.
- **YAML manifest format (v2)** — Multi-file manifests in YAML. One manifest per feature instead of per file. V1 JSON manifests still supported via compatibility layer.
- **Plugin architecture for validators** — Core package requires only `jsonschema` and `pyyaml`. TypeScript/Svelte support is optional: `pip install maid-runner[typescript]`.
- **CLI entry point** — `maid_runner.cli.commands._main:main` (was `maid_runner.cli.main:main`).
- **Package structure** — Reorganized into `core/`, `validators/`, `graph/`, `coherence/`, `compat/`, `cli/commands/`.

### Added
- **Public API** — `validate()`, `validate_all()`, `ValidationEngine`, `ManifestChain`, `load_manifest()`, `save_manifest()`, `generate_snapshot()` exported from `maid_runner`.
- **Multi-file manifests** — Single manifest can declare artifacts across multiple files under `files.create`, `files.edit`, `files.read`, `files.delete`.
- **Manifest chain with merged artifacts** — `ManifestChain` resolves supersession and merges artifacts across active manifests.
- **Coherence engine** — `CoherenceEngine` with 7 architectural checks (duplicate, signature, boundary, naming, dependency, pattern, constraint). Accessible via `--coherence` flag or standalone `maid coherence`.
- **Watch mode** — `maid validate --watch` and `--watch-all` for live re-validation on file changes.
- **Batch test mode** — `maid test --batch` combines compatible pytest commands into single invocation.
- **GraphQuery.query()** — Natural language query interface for the knowledge graph.
- **File tracking for read-only files** — Files in `files.read` correctly classified as REGISTERED.
- **Missing annotation warnings** — E304 WARNING for missing type annotations instead of E302 ERROR.
- **V1 backward compatibility** — `maid_runner.compat.v1_loader` auto-detects and converts V1 JSON manifests.
- **Rigor levels** — Manifest export supports O0-O3 optimization levels.
- **Semantic manifest naming** — Slug-based names (e.g., `add-jwt-auth.manifest.yaml`) instead of sequential task numbers.

### Removed
- Old CLI modules (validate.py, test.py, snapshot.py, init.py — 7,000+ lines)
- Old validator integration (manifest_validator.py, semantic_validator.py — 2,000+ lines)
- Cache module (replaced by ManifestChain built-in caching)
- 186 old task-numbered test files (replaced by 494 domain-organized tests)

## [0.11.4] - 2026-01-16

### Changed
- **Svelte validator delegates to TypeScript validator** (Task 160)
  - Refactored Svelte script extraction to use TypeScript validator's extraction logic
  - Eliminates code duplication between validators (~350 lines removed)
  - Svelte files now automatically inherit all TypeScript validation improvements:
    - Module scope checking for nested functions
    - Generator function detection
    - Object property arrow function exclusion
    - Private/protected member filtering
    - Variable-to-class mapping for behavioral validation
    - JSX and type annotation usage detection

## [0.11.3] - 2026-01-16

### Added
- **TypeScript generator function detection** (Task 159)
  - Detect generator functions (`function*`) in TypeScript implementation validation
  - Enables proper validation for projects using generators
- **Module-scope arrow function filtering** (Task 158)
  - Only detect module-scope arrow functions in TypeScript validation
  - Prevents false positives from nested arrow functions within functions

### Fixed
- **TypeScript object property arrow function exclusion** (Task 157)
  - Exclude arrow functions defined as object properties from validation
  - Prevents false positives when arrow functions are used as object values

## [0.11.2] - 2026-01-15

### Added
- **TypeScript JSX and typeof detection** (Task 156)
  - Detect JSX element instantiation in behavioral validation (e.g., `<StatusBar />`)
  - Handle `typeof` expressions when accessing class properties
  - Improves TypeScript/React component testing coverage

### Fixed
- **Validation commands use `uv run` for test execution**
  - Updated validation command patterns to use `uv run` prefix
  - Ensures consistent test execution environment

### Changed
- **Test coverage improvements**
  - Improved test coverage from 89% to 91%
  - Enhanced behavioral validation test suite

## [0.11.1] - 2026-01-15

### Added
- **TypeScript positional argument tracking** (Task 154)
  - Track positional arguments in function/method calls with `__positional__` marker
  - Enables proper behavioral validation for functions called with arguments
  - Extract named arguments from object literals passed to functions

### Fixed
- **TypeScript variable-to-class mapping** (Task 153)
  - Handle type-annotated variable declarations (`let statusBar: MaidStatusBar;`)
  - Handle separate assignment expressions (`statusBar = new MaidStatusBar();`)
  - Properly resolves method calls on variables declared and assigned separately
- **TypeScript private/protected member filtering** (Task 155)
  - Exclude `private` and `protected` class members from implementation validation
  - Prevents false positives for private TypeScript class properties
  - Supports both regular methods and arrow function class properties

## [0.11.0] - 2026-01-15

### Added
- **Multi-tool support for `maid init` and `maid howto`** (Tasks 152a-f)
  - Initialize MAID workflow for different AI coding tools: Claude Code, Cursor, Windsurf, or generic
  - New `--tool` flag for `maid init` to specify target tool (default: claude)
  - Tool-specific configuration files: CLAUDE.md for Claude Code, .cursorrules for Cursor, .windsurfrules for Windsurf
  - New `maid howto` command to display tool-specific MAID guidance at any time
  - Extensible tool registry architecture for adding new tool support
- **MAID specification and unit testing rules documentation**
  - Packaged `maid_specs.md` and `unit-testing-rules.md` with PyPI distribution
  - Available for reference via `maid init` generated files

### Fixed
- **Batch mode test file extraction for pytest node IDs**
  - Properly extracts test file paths from pytest node IDs (e.g., `tests/foo.py::test_bar`)
  - Ensures correct test file discovery in multi-runner batch mode
- **Function reference detection in behavioral validation**
  - Added missing `used_arguments` key in AST collection
  - Enhanced function reference detection for more accurate behavioral validation

## [0.10.0] - 2026-01-15

### Added
- **`--dry-run` option for `maid init` command** (Task 149)
  - Preview generated files without writing them to disk
  - Useful for reviewing CLAUDE.md and other initialization outputs before committing
  - Shows exactly what files would be created or modified

### Changed
- **Improved validation for older manifests with unexpected artifacts**
  - Older manifests now emit warnings instead of failing validation when they contain artifacts not present in the current codebase
  - Prevents validation failures for historical manifests when code evolves through newer manifests
  - Maintains full validation strictness for the latest manifest of each file
- **Simplified command and test file validation** (refactoring)
  - Cleaner internal validation logic for validation commands and test file paths

### Fixed
- **Command and test file existence validation**
  - Validation now properly checks that commands and test files referenced in manifests exist
  - Provides clearer error messages when referenced files are missing

## [0.9.4] - 2026-01-12

### Fixed
- Consistent superseded manifest handling across validation modes
  - Both JSON and non-JSON output modes now properly skip validation for superseded manifests
  - Previously, non-JSON mode would attempt validation and report errors for inactive manifests
  - Added early supersession check in `run_validation()` before schema validation
  - Returns success with informational message when manifest is superseded
  - Ensures consistent behavior for LSP integration and CLI usage

## [0.9.3] - 2026-01-12

### Added
- Helpful hint in validation errors when supersede is needed
  - When validation fails with "Unexpected public" errors due to newer manifests modifying the same file
  - Hint explains the fix: add `supersedes` field and redeclare all artifacts
  - Improves user experience by guiding users through MAID supersession workflow

### Changed
- Moved Claude Code hooks to maid-runner plugin (removed from project `.claude` directory)
- Moved agent documentation to dedicated `AGENTS.md` file

## [0.9.2] - 2026-01-09

### Fixed
- Exclude test files referenced in `validationCommand` from untracked file list
  - Files matching test patterns in validation commands are now properly recognized
  - Prevents false positives in file tracking analysis for behavioral tests

### Changed
- Skip validation for superseded manifests in JSON output mode
  - Superseded manifests now return success status in JSON output
  - Improves LSP integration by avoiding unnecessary validation failures
- Optimized `_check_if_superseded` function with cleaner implementation
  - Added documentation for the I103 info code

## [0.9.1] - 2026-01-09

### Fixed
- Chronological filtering in `_find_prior_manifests_for_file` function
  - Function now correctly returns only manifests with lower task numbers (chronologically prior)
  - Previously returned ALL manifests for a file, including newer ones, causing false validation errors
  - Fixed bug where validating older snapshot manifests incorrectly reported newer manifests as "prior"
  - Added comprehensive test coverage to prevent regression

## [0.9.0] - 2026-01-08

### Added
- **JSON Output Mode for LSP Integration** (Issue #46) - Machine-readable validation output for editor integration
  - New `--json-output` flag for `maid validate` command
  - Structured JSON output with validation results, errors, and diagnostics
  - Location information (file, line, column) for IDE integration
  - Enables seamless integration with VS Code, Neovim, and other LSP-aware editors

### Fixed
- Location info support for `AlignmentError` for better error reporting
- Multiple bug fixes for `--json-output` feature addressing edge cases and output format issues

### Changed
- Refactored shared validation logic into `_perform_core_validation` for better code organization

## [0.8.0] - 2026-01-08

### Added
- **Architectural Coherence Validation** (Issue #86) - Comprehensive validation for manifest consistency and architecture compliance
  - Duplicate artifact detection across manifests to identify redundant declarations
  - Naming convention validation ensuring consistent file and artifact naming patterns
  - Dependency validation to detect circular dependencies and missing relationships
  - Pattern compliance checking against configurable architectural rules
  - Constraint validation for cross-cutting concerns and project-wide rules
  - CLI integration via `maid validate --coherence` with optional JSON output (`--json`)
  - False positive filtering for legitimate artifact variations

### Changed
- **Claude Code Integration** improvements
  - MAID validation hook for automatic coherence checking
  - Plugin version alignment with package versioning
  - Installation documentation recommending Claude Code plugin marketplace

## [0.7.0] - 2025-12-31

### Added
- **Knowledge Graph Builder** (Issue #85) - Complete feature for visualizing and querying manifest relationships
  - Core data model with `ManifestNode`, `ArtifactNode`, `FileNode`, and relationship types
  - Graph builder module for constructing knowledge graphs from manifests
  - Query engine for traversing and analyzing manifest relationships
  - Export formats: DOT (Graphviz), JSON, and Mermaid diagram support
  - CLI integration via `maid graph` command with multiple output options
  - Public API for programmatic access to knowledge graph functionality
- **Manifest Chain Caching** (Issue #34) - Performance optimization for manifest chain resolution
  - Caches resolved manifest chains to avoid redundant file system operations
  - Automatic cache invalidation when manifests are modified
  - Significant performance improvement for large codebases with many manifests

### Changed
- **Code readability improvements** with consistent formatting across the codebase
- **Cache reliability improvements** with better logging and freshness checks

### Documentation
- **README expansion** with conceptual framework for Structural Determinism in Generative AI

## [0.6.0] - 2025-12-30

### Added
- **`maid manifest create` command** for programmatic manifest generation (Tasks 095-099)
  - Create new manifests with auto-numbering (`--goal "description"`)
  - Auto-supersedes snapshot manifests for the same file
  - Support for `--delete` flag to create file deletion manifests
  - Support for `--rename-to` flag to create file rename manifests
  - JSON output mode (`--json`) for tool integration
  - Dry-run mode (`--dry-run`) to preview manifest without writing
  - Path normalization for consistent manifest references
  - Artifact specification via `--artifacts` flag (JSON format)
- **Snapshot supersession validation** to prevent manifest abuse (Task 100)
  - Only snapshot manifests can be superseded
  - Edit/create/refactor manifests cannot supersede each other (prevents task "re-farming")
  - Legacy snapshots (without `taskType`) automatically detected and allowed
  - Clear error messages explaining supersession rules
  - Integrated into `maid validate` command
- **Auto-sync Claude files** before test runs via pytest conftest.py
  - Ensures packaged Claude documentation stays synchronized

### Fixed
- **Test file bypass security loophole** closed (Issue #100)
  - Improved path handling in validation
  - Added edge case tests for path normalization
- **Deduplication key** now includes `returns` field for more accurate artifact matching
- **E402 lint error** resolved in conftest.py

### Changed
- Supersession validation now integrated directly into manifest validation pipeline

## [0.5.0] - 2025-12-11

### Added
- **Multi-runner batch mode for `maid test`** (Tasks 093-094)
  - Intelligent batch testing that runs all test files in a single invocation per test runner type
  - Eliminates overhead of N separate test processes for N manifests (10-20x faster)
  - Automatic detection of test runner from `validationCommand` (pytest, vitest, jest, npm/pnpm test)
  - Support for mixed runner projects - batches each runner type separately
  - Package manager detection for JavaScript projects (pnpm/npm/yarn)
  - Environment setup handling (uv run prefix, PYTHONPATH configuration)
  - Clean, readable output format showing command prefix and test counts
  - Always displays test runner output with individual test counts and results
  - Example output: `Command: pnpm exec vitest run <141 test files>`

### Changed
- **Improved test execution output**
  - Test runner output now always visible (no longer requires `--verbose`)
  - Shows complete test results including counts, progress, and failures
  - More informative feedback during test execution

## [0.4.1] - 2025-12-10

### Fixed
- **Manifest chain validation with superseded manifests** (Task-092)
  - `discover_related_manifests()` now correctly filters out superseded manifests
  - Fixed bug where manifest chain validation incorrectly merged artifacts from superseded manifests
  - Resolves validation failures when active manifests remove artifacts declared in superseded manifests
  - Added type hints to `discover_related_manifests()` signature
  - Comprehensive test coverage for supersession filtering
- **Version retrieval in CLI**
  - Fixed pyproject.toml path resolution in dynamic version retrieval
  - Ensures correct version display in `maid --version` command

## [0.4.0] - 2025-12-09

### Added
- **Svelte file support** (Tasks 086-088)
  - Full validation support for Svelte files (`.svelte` extension)
  - AST parsing using tree-sitter for Svelte components
  - Integration with existing multi-language validation framework
- **Enhanced behavioral validation with import following** (Task 085)
  - Automatically follows imports from test files to detect artifact usage
  - Finds and analyzes imported test helper modules
  - Supports relative imports and test module patterns
  - Improves validation accuracy for modular test suites
- **Private implementation file categorization** (Tasks 089-091)
  - New categories for private implementation files in file tracking
  - Better organization and visibility of internal vs public modules
  - Improved compliance reporting for private artifacts
- **Dead code detection with vulture**
  - Added vulture dependency for detecting unused code
  - Helps maintain clean codebase by identifying dead code paths

### Changed
- **Major refactoring for code maintainability**
  - Extracted `validate.py` into smaller private helper modules
  - Refactored `manifest_validator.py` into focused private modules
  - Organized large test files into structured directory layout
  - Split task-005 type validation tests into smaller, focused modules
  - Improved code organization without changing public API

### Fixed
- **Private artifact behavioral validation**
  - Closed loophole in private artifact validation logic
  - Enhanced tracking of private class patterns
  - Added comprehensive behavioral tests for private artifacts
- **Test infrastructure improvements**
  - Fixed test imports with proper sys.path manipulation
  - Improved test file organization and maintainability
  - Added private test files for complete behavioral coverage

### Documentation
- **README improvements**
  - Clarified MAID Runner capabilities and scope
  - Updated documentation for new features
  - Enhanced examples and usage guidelines

## [0.3.1] - 2025-12-05

### Fixed
- **CLI validation for absent status files**
  - Validation now correctly skips existence checks for files marked with `status: "absent"` in manifests
  - Prevents false validation failures when cleaning up deleted files
  - Ensures proper handling of file deletion manifests in `maid validate` command

### Changed
- **PyPI release automation improvements**
  - Updated release commit messages to be more descriptive
  - Changed from generic "chore: bump version" to "release: vX.Y.Z - [Main feature]"
  - Improves GitHub release page readability and changelog clarity

## [0.3.0] - 2025-12-05

### Added
- **File deletion tracking with `status` field** (Tasks 082-084)
  - New optional `status` field in `expectedArtifacts` schema with enum values `["present", "absent"]`
  - Default value is `"present"` for backward compatibility with existing manifests
  - Files with `status: "absent"` are validated to not exist in the codebase
  - Strict semantic validation enforces proper deletion manifest structure:
    - Files in `creatableFiles` cannot have `status: "absent"` (contradiction)
    - Files with `status: "absent"` must have empty `contains` array
    - Files with `status: "absent"` must have `taskType: "refactor"`
    - Files with `status: "absent"` must have non-empty `supersedes` array
  - Replaces witness file pattern with self-documenting deletion manifests

### Changed
- **Documentation updates for file deletion and rename patterns**
  - Updated MAID specs, CLAUDE.md, and init.py to use new `status: "absent"` pattern
  - Added comprehensive documentation for file deletion and rename workflows
  - Clarified superseded manifest behavior (archived, not active in validation/tests)

### Fixed
- **CI workflow enhancement** to run Claude sync before validation
  - Ensures packaged documentation is up-to-date before validation

## [0.2.9] - 2025-12-05

### Changed
- **Lowered Python requirement** from 3.11+ to 3.10+ with CI matrix testing
  - Expands compatibility to support Python 3.10, 3.11, and 3.12
  - Adds comprehensive CI testing across all supported Python versions

### Fixed
- **Method parameter validation** to handle dict format
  - Properly processes parameters defined as dictionaries with `name` and `type` keys
  - Fixes validation failures when manifest uses dict parameter format
- **Snapshot force flag bug** where `maid snapshot --force` causes manifest to supersede itself
  - Prevents manifest from incorrectly marking itself as superseded
  - Ensures proper manifest chain integrity

## [0.2.8] - 2025-12-03

### Added
- **Schema-only validation mode** for `maid validate`
  - New `--validation-mode schema` option to validate manifest structure only
  - Useful for manifest authoring without implementation files
  - Enables faster validation during planning phase
- **TypeScript parameter type annotation extraction**
  - Extracts and validates parameter types from TypeScript code
  - Supports modern TypeScript syntax including arrow functions
- **TypeScript artifact type validation support**
  - Validates TypeScript artifact types (classes, functions, interfaces, etc.)
  - Full compatibility with TypeScript AST parsing

### Fixed
- Handle dict parameter format in validation
  - Properly processes parameters defined as dictionaries with `name` and `type` keys
  - Improves compatibility with different manifest parameter formats
- **Arrow function detection** in class and object properties
  - Detects arrow functions assigned to class properties
  - Detects arrow functions in object properties
  - Ensures complete TypeScript/JavaScript method coverage

## [0.2.6] - 2025-12-03

### Added
- **Pre-commit hooks** for automated code quality and MAID validation
  - Runs black formatter, ruff linter, and MAID validation on commit
  - Automatic MAID test execution before commits
  - Smart Claude files sync when `.claude/` directory changes
  - Integrates with existing git hook infrastructure
- **Smart project root detection** for non-standard directory layouts
  - Walks up directory tree looking for project markers (.git, pyproject.toml, package.json, etc.)
  - Fixes `maid test` and `maid validate` when manifests are in project root or custom test directories
- **`/maid-run` command** for complete MAID workflow orchestration
  - Chains all MAID phases (manifest creation, test design, implementation, refactoring)
  - Uses subagents for automated workflow execution
  - Included in distributable files copied by `maid init`
- **Installation instructions** in generated CLAUDE.md files
  - Prerequisites section explaining pip, uv, and pipx installation options
  - Helps users understand maid-runner is a Python CLI tool requiring installation

### Changed
- **Documentation improvements** for Claude Code integration
  - Updated agents and commands with refactoring guidance
  - Clarified when manifests are needed vs. when private refactoring is acceptable
  - Added phase separation notes (don't create tests in Phase 1)
  - Improved manifest rules clarity (immutability, one-file-per-manifest, Definition of Done)
  - Refactored `init.py` to extract duplicate sections into helper functions (~450 lines → ~100 lines)

### Fixed
- Include watchdog in dev dependencies to ensure all tests pass
  - Prevents import errors when running tests that check watch mode functionality
  - Still optional for end users via `[watch]` extra

## [0.2.5] - 2025-12-02

### Added
- Include `unit-testing-rules.md` in PyPI package and `maid init` output
- Multi-language support for file tracking (TypeScript, JavaScript, Python)
- Automatic exclusion of `node_modules` directory from file tracking

### Fixed
- Use correct test file extension (`.test.ts`) in snapshot validationCommand for TypeScript
- Remove unused `typing_extensions` dependency for TypedDict

## [0.2.4] - 2025-12-02

### Added
- Task ID prefix in watch mode validation output for easier identification
- Results summary at end of watch mode validation (pass/fail counts)

### Fixed
- Improved error handling for missing test files in behavioral validation
  - Provides clearer error messages when test files referenced in validation commands don't exist

## [0.2.3] - 2025-12-02

### Added
- **Watch Mode for `maid validate` Command** - Continuous validation during development
  - Single-manifest watch mode (`maid validate <manifest> --watch`)
  - Multi-manifest watch mode (`maid validate --watch-all`)
  - Watches manifest, implementation, and test files for changes
  - Runs both behavioral and implementation validation on changes
  - Optional test execution with `--skip-tests` flag
  - Dynamic manifest discovery (new manifests auto-detected)
- **`maid files` Command** - File tracking status overview
  - Shows UNDECLARED, REGISTERED, and TRACKED file counts
  - Quick visibility into MAID compliance across codebase
- **Idempotent `maid init`** - Marker-based CLAUDE.md handling
  - Updates only MAID-managed sections, preserves user content
  - Safe to re-run without losing customizations

### Changed
- Refactored validate watch-all to use single handler pattern (matching maid test architecture)
- Improved watch mode output buffering for non-TTY environments

### Fixed
- Handle `Generic[T]` and parameterized base classes in validator
- Use `(type, class, name)` key for artifact merging to prevent overwrites
- Handle atomic file writes in watch-all mode (editors using temp file + rename)
- Run validation for newly discovered manifests in watch-all mode

## [0.2.2] - 2025-12-01

### Fixed
- Fixed module import error when running `maid test` from projects without the optional `watchdog` dependency
  - Added fallback dummy classes to prevent `NameError` during module parsing
  - Enables basic `maid test` functionality without watch mode features
  - Watch mode features properly report errors if used without `watchdog` installed

## [0.2.1] - 2025-12-01

### Added
- **Watch Mode for `maid test` Command** - Live test execution with file change detection
  - Single-manifest watch mode (`maid test --manifest X --watch`)
  - Multi-manifest watch mode (`maid test --watch-all`)
  - Intelligent file-to-manifests mapping for targeted test runs
  - Debounced file change detection (2-second delay)
  - Automatic re-execution of validation commands on file changes
  - Requires optional `watchdog` dependency
- **CLI Enhancements**
  - Added `--watch` flag to `maid test` for single-manifest watch mode
  - Added `--watch-all` flag to `maid test` for multi-manifest watch mode
  - Added validation: `--watch` requires `--manifest` to be specified
  - Added mutual exclusivity check between `--watch` and `--watch-all` flags
- **Quality-Check-and-Commit Slash Command** - Custom command for running all quality checks and committing changes

### Changed
- Enhanced `maid test` command with watch mode capabilities for TDD workflows
- Improved error messages to guide users between single and multi-manifest watch modes
- Improved watch mode file matching and performance

### Fixed
- Support for multiple manifest path formats in watch mode
- Watch mode now monitors test files in addition to implementation files

### Removed
- Retired `dev_bootstrap.py` script in favor of `maid test` CLI command

## [0.2.0] - 2025-11-30

### Added
- **TypeScript/JavaScript Support** - Production-ready multi-language validation
  - TypeScript validator using tree-sitter for accurate AST parsing
  - Support for `.ts`, `.tsx`, `.js`, `.jsx` file extensions
  - Complete language coverage: classes, interfaces, type aliases, enums, namespaces
  - Function support: async, arrow, generic functions with full parameter detection
  - Method support: static, private, getters/setters, abstract, decorators
  - Framework support: Angular, React, NestJS, Vue with JSX/TSX syntax
- TypeScript test runner integration with automatic package manager detection (npm, pnpm, yarn)
- Extended manifest schema with new artifact types: `interface`, `type`, `enum`, `namespace`
- TypeScript snapshot generation via `maid snapshot` with automatic language detection
- System-wide TypeScript support via `maid snapshot-system` for cross-language projects
- TypeScript test stub generation via `maid generate-stubs` with Jest syntax
- Language-specific `maid init` - Generates Python or TypeScript-specific CLAUDE.md based on project type
- **Claude Code Integration** - Simplified MAID agents and slash commands for Claude Code workflows
  - Pre-configured agents: manifest-architect, test-designer, developer, refactorer, auditor, fixer
  - Slash commands: `/generate-manifest`, `/generate-tests`, `/implement`, `/refactor`, `/fix`, `/audit`
  - Automatic sync infrastructure for PyPI package distribution

### Changed
- Refactored validation architecture for language extensibility
  - Created `BaseValidator` abstract class for language-agnostic validation
  - Extracted `PythonValidator` from monolithic validator
  - Validator auto-detection based on file extensions
- Optimized test suite by replacing subprocess calls with direct function calls

### Dependencies
- Added `tree-sitter>=0.23.2` for TypeScript AST parsing
- Added `tree-sitter-typescript>=0.23.2` for TypeScript/TSX grammar support

## [0.1.3] - 2025-11-29

### Fixed
- Fixed async function detection in manifest validator (Task-049)
  - Added visit_AsyncFunctionDef handler to _ArtifactCollector class
  - Async functions are now properly detected and validated
  - Fixes validation failures for projects using async/await syntax

### Added
- GitHub Actions workflow for automated PyPI publishing
  - Automated build and publish on version tags
  - Includes artifact signing with Sigstore
  - Automatic GitHub releases with signed artifacts

### Changed
- Documentation improvements and cleanup
- Removed obsolete planning documents

## [0.1.2] - 2025-11-27

### Changed
- Updated README with MAID Ecosystem section
- Added documentation about MAID Agents integration
- Clarified relationship between MAID Runner (validation) and MAID Agents (orchestration)

## [0.1.1] - 2025-11-25

### Fixed
- Fixed `maid init` command by including `maid_specs.md` in package distribution
- Moved `docs/maid_specs.md` into `maid_runner/docs/` package directory for proper packaging
- Updated `maid init` file path resolution to locate specs within installed package

## [0.1.0] - 2025-11-25

### Added

#### Core Validation Framework
- Manifest schema validation against JSON schema
- Behavioral test validation using AST analysis
- Implementation validation using AST analysis
- Manifest chain support for tracking file evolution
- File tracking analysis with compliance levels (UNDECLARED, REGISTERED, TRACKED)

#### CLI Commands
- `maid validate` - Validate manifests, tests, and implementations
- `maid snapshot` - Generate snapshot manifests from existing code
- `maid snapshot-system` - Generate system-wide manifest aggregation
- `maid test` - Run validation commands from all manifests
- `maid manifests` - List manifests referencing a specific file
- `maid init` - Initialize MAID workflow in a project
- `maid generate-stubs` - Generate stub implementations from manifests
- `maid schema` - Output the manifest JSON schema

#### Validation Modes
- **Strict Mode** (`creatableFiles`) - Implementation must exactly match expectedArtifacts
- **Permissive Mode** (`editableFiles`) - Implementation must contain expectedArtifacts

#### Artifact Support
- Functions with parameters and return types
- Classes with inheritance
- Methods with class context
- Attributes (class and module-level)
- Type hints validation
- Private artifact handling (underscore prefix)

#### Python API
- `validate_schema()` - Validate manifest JSON schema
- `validate_with_ast()` - Validate implementation against manifest
- `discover_related_manifests()` - Find related manifests in chain
- `generate_snapshot()` - Generate manifest from code
- `AlignmentError` - Custom exception for validation failures
- `collect_behavioral_artifacts()` - Extract artifacts from test files

#### Documentation
- Comprehensive README with usage examples
- MAID specification document (maid_specs.md)
- Contributing guidelines
- MIT License
- Type hints support (PEP 561 compliant with py.typed marker)

#### Project Structure
- Tool-agnostic design (validation-only, no code generation)
- Clean separation of CLI and core validation logic
- Modular architecture with dedicated validators
- JSON schema for manifest structure enforcement

### Initial Release Notes

This is the first public release of MAID Runner, implementing the core Manifest-driven AI Development (MAID) methodology validation framework. The tool is designed to be tool-agnostic, focusing purely on validation rather than automation or code generation.

**Key Principles:**
- Explicitness: Every task context explicitly defined in manifests
- Extreme Isolation: Tasks touch minimal files, all specified in manifest
- Test-Driven Validation: Tests define success criteria
- Verifiable Chronology: Current state = sequential manifest application

**Requirements:**
- Python 3.10 or higher
- jsonschema >= 4.25.1

**Development:**
- pytest >= 8.4.2 (for running tests)
- black >= 25.1.0 (for code formatting)
- ruff >= 0.13.0 (for linting)

[Unreleased]: https://github.com/mamertofabian/maid-runner/compare/v2.31.0...HEAD
[2.31.0]: https://github.com/mamertofabian/maid-runner/compare/v2.30.1...v2.31.0
[2.30.1]: https://github.com/mamertofabian/maid-runner/compare/v2.30.0...v2.30.1
[2.30.0]: https://github.com/mamertofabian/maid-runner/compare/v2.29.5...v2.30.0
[2.29.5]: https://github.com/mamertofabian/maid-runner/compare/v2.29.4...v2.29.5
[2.29.4]: https://github.com/mamertofabian/maid-runner/compare/v2.29.3...v2.29.4
[2.29.3]: https://github.com/mamertofabian/maid-runner/compare/v2.29.2...v2.29.3
[2.29.2]: https://github.com/mamertofabian/maid-runner/compare/v2.29.1...v2.29.2
[2.29.1]: https://github.com/mamertofabian/maid-runner/compare/v2.29.0...v2.29.1
[2.29.0]: https://github.com/mamertofabian/maid-runner/compare/v2.28.1...v2.29.0
[2.28.1]: https://github.com/mamertofabian/maid-runner/compare/v2.28.0...v2.28.1
[2.28.0]: https://github.com/mamertofabian/maid-runner/compare/v2.27.6...v2.28.0
[2.27.5]: https://github.com/mamertofabian/maid-runner/compare/v2.27.4...v2.27.5
[2.27.4]: https://github.com/mamertofabian/maid-runner/compare/v2.27.3...v2.27.4
[2.27.3]: https://github.com/mamertofabian/maid-runner/compare/v2.27.2...v2.27.3
[2.27.2]: https://github.com/mamertofabian/maid-runner/compare/v2.27.1...v2.27.2
[2.27.1]: https://github.com/mamertofabian/maid-runner/compare/v2.27.0...v2.27.1
[2.27.0]: https://github.com/mamertofabian/maid-runner/compare/v2.26.0...v2.27.0
[2.26.0]: https://github.com/mamertofabian/maid-runner/compare/v2.25.0...v2.26.0
[2.25.0]: https://github.com/mamertofabian/maid-runner/compare/v2.24.0...v2.25.0
[2.24.0]: https://github.com/mamertofabian/maid-runner/compare/v2.23.2...v2.24.0
[2.23.2]: https://github.com/mamertofabian/maid-runner/compare/v2.23.1...v2.23.2
[2.23.1]: https://github.com/mamertofabian/maid-runner/compare/v2.23.0...v2.23.1
[2.23.0]: https://github.com/mamertofabian/maid-runner/compare/v2.22.0...v2.23.0
[2.22.0]: https://github.com/mamertofabian/maid-runner/compare/v2.21.1...v2.22.0
[2.21.1]: https://github.com/mamertofabian/maid-runner/compare/v2.21.0...v2.21.1
[2.21.0]: https://github.com/mamertofabian/maid-runner/compare/v2.20.0...v2.21.0
[2.20.0]: https://github.com/mamertofabian/maid-runner/compare/v2.19.1...v2.20.0
[2.19.1]: https://github.com/mamertofabian/maid-runner/compare/v2.19.0...v2.19.1
[2.19.0]: https://github.com/mamertofabian/maid-runner/compare/v2.18.0...v2.19.0
[2.18.0]: https://github.com/mamertofabian/maid-runner/compare/v2.17.1...v2.18.0
[2.17.1]: https://github.com/mamertofabian/maid-runner/compare/v2.17.0...v2.17.1
[2.17.0]: https://github.com/mamertofabian/maid-runner/compare/v2.16.3...v2.17.0
[2.16.3]: https://github.com/mamertofabian/maid-runner/compare/v2.16.2...v2.16.3
[2.16.2]: https://github.com/mamertofabian/maid-runner/compare/v2.16.1...v2.16.2
[2.16.1]: https://github.com/mamertofabian/maid-runner/compare/v2.16.0...v2.16.1
[2.16.0]: https://github.com/mamertofabian/maid-runner/compare/v2.15.0...v2.16.0
[2.15.0]: https://github.com/mamertofabian/maid-runner/compare/v2.14.0...v2.15.0
[2.14.0]: https://github.com/mamertofabian/maid-runner/compare/v2.13.0...v2.14.0
[2.13.0]: https://github.com/mamertofabian/maid-runner/compare/v2.12.0...v2.13.0
[2.12.0]: https://github.com/mamertofabian/maid-runner/compare/v2.11.0...v2.12.0
[2.8.3]: https://github.com/mamertofabian/maid-runner/compare/v2.8.2...v2.8.3
[2.8.2]: https://github.com/mamertofabian/maid-runner/compare/v2.8.1...v2.8.2
[2.8.1]: https://github.com/mamertofabian/maid-runner/compare/v2.8.0...v2.8.1
[2.5.1]: https://github.com/mamertofabian/maid-runner/compare/v2.5.0...v2.5.1
[2.5.0]: https://github.com/mamertofabian/maid-runner/compare/v2.4.0...v2.5.0
[2.4.0]: https://github.com/mamertofabian/maid-runner/compare/v2.3.1...v2.4.0
[2.3.1]: https://github.com/mamertofabian/maid-runner/compare/v2.3.0...v2.3.1
[2.3.0]: https://github.com/mamertofabian/maid-runner/compare/v2.2.4...v2.3.0
[2.2.4]: https://github.com/mamertofabian/maid-runner/compare/v2.2.3...v2.2.4
[2.2.3]: https://github.com/mamertofabian/maid-runner/compare/v2.2.0...v2.2.3
[2.2.0]: https://github.com/mamertofabian/maid-runner/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/mamertofabian/maid-runner/compare/v0.11.4...v2.1.0
[0.11.3]: https://github.com/mamertofabian/maid-runner/compare/v0.11.2...v0.11.3
[0.11.2]: https://github.com/mamertofabian/maid-runner/compare/v0.11.1...v0.11.2
[0.11.1]: https://github.com/mamertofabian/maid-runner/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/mamertofabian/maid-runner/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/mamertofabian/maid-runner/compare/v0.9.4...v0.10.0
[0.9.4]: https://github.com/mamertofabian/maid-runner/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/mamertofabian/maid-runner/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/mamertofabian/maid-runner/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/mamertofabian/maid-runner/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/mamertofabian/maid-runner/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/mamertofabian/maid-runner/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/mamertofabian/maid-runner/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/mamertofabian/maid-runner/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mamertofabian/maid-runner/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/mamertofabian/maid-runner/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/mamertofabian/maid-runner/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/mamertofabian/maid-runner/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/mamertofabian/maid-runner/compare/v0.2.9...v0.3.0
[0.2.9]: https://github.com/mamertofabian/maid-runner/compare/v0.2.8...v0.2.9
[0.2.8]: https://github.com/mamertofabian/maid-runner/compare/v0.2.6...v0.2.8
[0.2.6]: https://github.com/mamertofabian/maid-runner/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/mamertofabian/maid-runner/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/mamertofabian/maid-runner/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/mamertofabian/maid-runner/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/mamertofabian/maid-runner/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/mamertofabian/maid-runner/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/mamertofabian/maid-runner/compare/v0.1.3...v0.2.0
[0.1.3]: https://github.com/mamertofabian/maid-runner/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/mamertofabian/maid-runner/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/mamertofabian/maid-runner/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/mamertofabian/maid-runner/releases/tag/v0.1.0
[2.8.0]: https://github.com/mamertofabian/maid-runner/compare/v2.7.3...v2.8.0
[2.7.3]: https://github.com/mamertofabian/maid-runner/compare/v2.7.2...v2.7.3
[2.7.2]: https://github.com/mamertofabian/maid-runner/compare/v2.7.1...v2.7.2
[2.7.1]: https://github.com/mamertofabian/maid-runner/compare/v2.7.0...v2.7.1
[2.7.0]: https://github.com/mamertofabian/maid-runner/compare/v2.6.0...v2.7.0
[2.6.0]: https://github.com/mamertofabian/maid-runner/compare/v2.5.2...v2.6.0
[2.5.2]: https://github.com/mamertofabian/maid-runner/compare/v2.5.1...v2.5.2
