# Epic 135 checkpoint

Resume on `feat/typescript-semantic-verification`. The nine approved drafts landed in
`6603ea1a`, which is the baseline for the entire epic. The parent remains in
planning until all nine children pass their acceptance gates.
The checkpoint commit skipped the repository-wide MAID verification hook at the user’s request. Run the full gates before closing the epic.

## What this checkpoint covers

Children 01–06 cover parity fixtures, regular wheel installations, source and
installed CLI handoffs, paired maximum repairs, discount and state examples,
and cache and evidence freshness. The promoted manifests carry the locks'
validation history and Outcomes. No runtime package changes were needed.

* The four ordinary examples pass on the faulty maximum in both languages.
  Exhaustive checks found 256 distinct failing pairs out of 65,536, then 255
  after the single-case repair and zero after the complete repair.
* The discount missed only the member at subtotal 100. The withdrawal had
  six, then five, then zero preservation failures among 12 eligible cases.
  The Kit consumer can fail even while its standalone leaf passes.
* A regular uv launcher passed under long paths and punctuation. One test-only
  relocation helper still uses shell quoting that may omit the quotes on a
  long space-free path. Use a short temporary root when repeating this check.
  If changing the helper, account for both the 02 and 03 test pins.

Recreate the offline profiles using [the local wheel procedure](semantic-verification.md#verify-a-local-wheel).
Use CPython 3.12, Node 26, TypeScript 5.9.3, Vitest 4.1.7 and Hypothesis 6.177.1.
Provision the root and Kit lockfiles. Export `MAID_SEMANTIC_INSTALLATIONS` for
the live installation lanes. A skipped lane cannot establish acceptance.

## Resume the performance work

Child 07 is complete in `fb490b52`. Its manifest holds the locks, Outcome and
measured results. Draft 09 remains. Three fixes landed alongside it, each
under its own manifest:

* `08405d32` reaps supervised descendants on kernels without per-task
  `children` files.
* `912fd174` reports real exit codes when the caller ignores `SIGCHLD`. Other
  subprocess calls made by such a caller still lose their statuses.
* `52d4081a` selects TypeScript contract impact precisely on Linux arm64. The
  x64 identities are unchanged. That change was not run on x64 hardware.

With these fixes `uv run maid test` passes on a Linux arm64 host with
`umask 022`. On a loaded machine the large pytest batch can reach its 600 s
limit and the 65,536-case transition test its 30 s deadline.

The partial 09 implementation and `measure_trial.py` described below exist only
in `$HOME/.maid/handoffs/maid-runner-135-6603ea1a` on the original machine. Its
`unfinished.patch` also contains older versions of 07 and 08, so do not apply it
whole on top of this branch. Without that directory, start 09 from its draft via
`maid-implement-draft` and follow the normal test-first promotion workflow.
Never reconstruct red evidence from completed code.

1. **07 — resource qualification.** Complete. The memory guard control now
   requires proof that the guard itself fired.
2. **08 — Python comparison.** Implemented in
   `tools/measure_semantic_adoption.py`. Results and measurements are in its
   manifest's Outcome. Tracing needs `strace` on PATH. Without it the tool
   exits 2 and most of its tests skip.
   Assessment of a clean tree makes one more manifest scan and 19 more git
   starts than `b5b309a9`. The non-Git handoff makes four more scans. The
   maintainer accepted these on 2026-12-25 as an exception to the epic's rule
   against repeated scans. The tool fails anything above them.
3. **09 — TypeScript comparison.** The restored implementation still accepts
   only the Python suite. The TypeScript tests are intentionally red. Use the
   local `measure_trial.py` only as a reference for the TypeScript sections.
   It predates the final 08 tool and assumes the checkout root as cwd. Retain
   the newer stage, trace, module-origin and inventory checks when integrating.
   Pilot runs exercised the native oracle, transition replay, filtered generation,
   graph selection and independent Kit failure. Complete the operator guide,
   test reordered and missing observations, run the full comparison and
   obtain independent review. Historical baselines are listed in draft 09.

For each revision check `maid plan dependents` first. Child 09 also pins the
07 and 08 performance tests. Use in-place MAID revision with independent
planning review and genuine red evidence for changed behavioral tests.
Avoid running the TypeScript acceptance command until 09 is implemented.

```bash
uv run python -m tools.check_typescript_budgets --full
uv run python -m tools.measure_semantic_adoption --suite python --repeat 3
uv run python -m tools.measure_semantic_adoption --suite typescript --repeat 3
```

Run each measurement alone. Before closing the epic, check every lock and
red result, run focused regression and lint/type checks, then run
`uv run maid validate`, `uv run maid test`, and `uv run maid assess --since 6603ea1a`.
Run the exact recommended verification in isolation. Resolve review findings,
record the remaining Outcomes, update the parent and refresh `uv run maid learn`.
A checkpoint commit does not close the epic.
