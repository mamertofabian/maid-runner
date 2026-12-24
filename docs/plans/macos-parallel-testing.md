# Parallel pytest commands on macOS

For projects with independent tests, enable automatic scheduling in
`.maidrc.yaml` and run `maid test` or `maid verify --profile deep`.

```yaml
test_execution:
  macos_parallel: true
  max_processes: 4
```

On macOS the example schedules up to four commands per stage, limited by
the logical CPU count. Omitting the process limit gives a default budget
of up to eight. Unknown CPU counts default to one. Explicit
`test_execution.command_jobs`, `artifact_coverage.fallback_jobs` and
`knockout_execution.jobs` override their stage defaults within the budget.
The flag has no effect on Linux. Existing explicit parallel coverage settings
on Darwin also use portable change detection.

With multiple jobs, ordinary tests run in the project directory. They must
be independent of shared files, ports and other mutable state. After normal
deduplication and pruning, MAID keeps separate pytest invocations available
for scheduling. Fail-fast retains existing batching. Configuring pytest
workers above one or auto leaves ordinary command jobs at one by default
to respect nested worker limits. Use the default of one pytest worker for
command-level parallelism.

Each strict coverage or knockout worker still requires the macOS sandbox
probe and cannot spawn subprocesses. Declare separate test files or selectors
in separate commands to expose independent work. One broad invocation stays
together to preserve fixture lifetimes. Remove explicit xdist arguments from
strict commands.

## Evidence and scheduling

The original coverage workers used Linux inotify. In a two-command simulation
without it, zero isolated calls ran and both commands requested serial replay.
On Darwin, MAID now compares each lane's material files against its initial
snapshot after every command. Changes to contents, permissions or symlinks
and observation failures trigger conservative replay. Scanning large trees
can outweigh parallel speedups. This comparison detects persistent changes
inside the snapshot. It cannot observe transient writes restored before
return or changes outside that tree.

Successful isolated batches save command durations in the local pytest timing
cache. For the same commands and input digest, workers pull longer tasks
first. Every command still runs. Missing or stale history falls back to the
existing work estimate.

## Measuring a project

Run the synthetic benchmark from the repository root with an idle machine.

```sh
MAID_MAC_BENCH=1 uv run python -m pytest -qs tests/core/test_macos_parallel_testing.py -k benchmark
```

The benchmark compares eight independent pytest commands at 1, 2, 4 and
8 workers. It checks equivalent findings and requires zero serial replays
for parallel runs. Linux uses a simulated sandbox launcher. Only macOS
exercises the native sandbox. Repeat on representative workloads before
choosing an explicit process limit.

### Native Darwin arm64 results

In one user-reported run of the packaged checks on 2026-12-24, all ten
checks passed in 12.89 seconds. Parallel coverage matched the serial
findings without replaying any commands.

| Workers | Elapsed | Speedup over serial |
| ---: | ---: | ---: |
| 1 | 2.209 s | 1.00× |
| 2 | 2.908 s | 0.76× |
| 4 | 1.651 s | 1.34× |
| 8 | 1.136 s | 1.94× |

Eight workers finished fastest on this workload. Two took longer than
one. These timings cover the eight-command coverage benchmark only.
