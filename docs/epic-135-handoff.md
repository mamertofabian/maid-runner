# Epic 135 handoff

All nine children of the epic are complete on
`feat/typescript-semantic-verification`. The approved drafts landed in
`6603ea1a`, which is the baseline for the entire epic. Each promoted manifest
holds its lock, red evidence, Outcome and measured results.

## Parity, installation and examples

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

## Performance work

* **07, resource budgets:** `fb490b52`. The memory guard control requires proof
  that the guard itself fired.
* **08, Python comparison:** `3ceff761`. Compares the current runner with
  `b5b309a9`, the one before the backend split.
* **09, TypeScript comparison:** `0ac9fd59`. Compares each workload with the
  first release that supported it. No workload was slower.

Three fixes landed alongside, each under its own manifest:

* `08405d32` reaps supervised descendants on kernels without per-task
  `children` files.
* `912fd174` reports real exit codes when the caller ignores `SIGCHLD`. Other
  subprocess calls made by such a caller still lose their statuses.
* `52d4081a` selects TypeScript contract impact precisely on Linux arm64. The
  x64 identities are unchanged.

### Accepted exceptions

The epic forbids repeated inventory scans. The maintainer accepted these
amounts, and the comparison tool fails anything above them:

| Command | Project | Extra work | Accepted |
|---|---|---|---|
| `maid assess` on a clean tree | Python only | 1 scan, 19 Git starts | 2026-12-25 |
| Handoff outside Git | Python only | 4 scans | 2026-12-25 |
| `maid assess` on a clean tree | With TypeScript contracts | 3 scans, 26 process starts | 2026-12-26 |
| Handoff outside Git | With TypeScript contracts | 6 scans | 2026-12-26 |

## How the epic was verified

* All 12 locks and their red evidence are valid, for the nine children and the
  three fixes. `uv run maid validate` passed for all 465 active manifests.
* `uv run maid test` passed 369 of 370 commands. The remaining one, for the
  maximum transitions of child 132-06, reached its 30 s deadline under load and
  passed alone on a quiet machine.
* The deep profile passed for 07, 08, 09 and the three fixes, each from its own
  baseline.
* The deep profile for the whole epic, `--since 6603ea1a`, **did not pass**.
  Five knockout commands reached their 300 s limit on a loaded machine. It was
  not repeated. Four of the five had already passed in the runs above. The
  fifth, `mixed_parity_project` of child 03, was checked separately: with its
  body removed 5 of 8 handoff tests fail, and all 8 pass unmodified.

## Known limits

* The timings in this epic come from arm64. Hosted CI runs the tests, the
  full-size checks and the small Python comparison on x64, but not the full
  comparisons. The `graph` and `consumers` workloads have no baseline on arm64,
  because `1b9b29d4` pins x64 packages only.
* A transition with 16 fields over all 65,536 cases took 22 to 38 s on hosted
  four-core runners, so it can miss the 30 s limit there. GitHub skips this
  check. See [the CI guide](github-actions.md#full-size-typescript-checks).
* Several limits are sensitive to load: 30 s for a verification worker, 300 s
  for a knockout command and 600 s for a `maid test` command. The hosted jobs of
  this repository allow 2,400 s for the last one.
  `.maidrc.yaml` allows eight knockout jobs, which can overload a machine with
  fewer cores.

## Repeat the measurements

Follow [Measure the runners](semantic-verification.md#measure-the-runners).
Run each command alone on an idle machine:

```bash
uv run python -m tools.check_typescript_budgets --full
uv run python -m tools.measure_semantic_adoption --suite python --repeat 3
uv run python -m tools.measure_semantic_adoption --suite typescript --repeat 3
```

Check `maid plan dependents` before changing a performance test. Child 09 also
pins the tests of 07 and 08.
