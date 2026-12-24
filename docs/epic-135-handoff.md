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

The branch retains drafts 07–09. On the original machine the local checkpoint
directory contains `unfinished.patch`, an exact copy of the **uncommitted**
promotions, locks, tests and checkout tools for those children. It also holds
the measured JSON and a separate experimental TypeScript driver. These files
are local only. From the clean checkpoint, inspect the patch before restoring
the already promoted work once.

```bash
resume="$HOME/.maid/handoffs/maid-runner-135-6603ea1a"
git status --short --branch
git apply --stat "$resume/unfinished.patch"
git apply --check "$resume/unfinished.patch"
git apply "$resume/unfinished.patch"
uv run maid task start manifests/135-07-*.manifest.yaml
```

If that local checkpoint is unavailable, start with draft 07 via
`maid-implement-draft` and follow the normal test-first promotion workflow.
Never reconstruct red evidence from completed code.

1. **07 — resource qualification.** The supervised and loaded runs in
   `results7` finished inside the budgets. Review still requires a specific
   observation that the disposable one-byte RSS guard fired. An unrelated
   launch timeout currently satisfies the negative control. Add a test for
   that failure, record the guard trip privately in the disposable worker,
   and require no partial results. Keep the production worker unchanged.
   Repeat the declared tests and the full acceptance run in isolation.
2. **08 — Python comparison.** The saved `results8` covers three cold and
   three warm trials for each of eight workloads and both runners, with zero
   Node starts. On the matched Git corpus, both parsed one contract snapshot.
   Candidate assessment made one additional freshness traversal, 803 more
   manifest opens and 19 more process starts. Cold assessment medians were
   17.50 s and 17.41 s. Investigate the extra work and repeat any material
   slowdowns, especially generated verification (0.87 s to 1.00 s), before
   concluding parity. The new stage and process-trace controls passed the
   declared suite. Final independent implementation review is outstanding.
3. **09 — TypeScript comparison.** The restored implementation still accepts
   only the Python suite. The TypeScript tests are intentionally red. Use the
   local `measure_trial.py` only as a reference for the TypeScript sections.
   It predates final 08 changes and assumes the checkout root as cwd. Retain
   the newer stage, trace, module-origin and inventory checks when integrating.
   Pilot runs exercised the native oracle, transition replay, filtered generation,
   graph selection and independent Kit failure. Complete the operator guide,
   test reordered and missing observations, run the full comparison and
   obtain independent review. Historical baselines are listed in draft 09.

For each revision check `maid plan dependents` first. Child 09 also pins the
07 and 08 performance tests. Use in-place MAID revision with independent
planning review and genuine red evidence for changed behavioral tests.
After restoring the patch, avoid running the TypeScript acceptance command
until 09 is implemented.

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
