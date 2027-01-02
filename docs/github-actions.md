# GitHub Actions

<!-- _github_actions_setup_guide -->

MAID Runner ships reusable GitHub Actions workflow templates for repositories
that want CI gates around manifest validation, manifest-declared tests, and
coverage reporting. This repository calls those templates from `publish.yml`.
Through `workflow_call`, downstream callers can still invoke them from either `pull_request` or `push`.

## CI for this repository

Every pull request receives a **CI** check. For a website-only PR, CI regenerates the benchmark
and agent pages, checks for drift, runs the website and Chromium tests, and verifies the changed
MAID contracts. Changes to the benchmark importer, either renderer, or the practice stats tool
also run the focused tool tests on Python 3.10. Vercel supplies its preview separately.

The classifier reads the complete merge-base diff, including both paths of a rename. Eligible
paths are listed in `scripts/classify_website_ci.py`. Website tests, static assets, and accompanying
website manifests qualify. In both Git revisions, each accompanying contract must cover a changed site
file and declare only website writes. Superseding contracts select full CI. A changed plan lock needs
its matching manifest. Metadata alone,
installers, mixed changes, unknown paths, and unavailable diff information select full CI.
Full CI runs the Python 3.10–3.12 matrix, package build, MAID validation, tests and coverage,
and Windows portability. Changes to the bootstrap installers or their workflow also require successful
Linux, macOS, and Windows installer smoke checks. Release tags run full CI before publishing. The **CI** check fails if
any job selected for the change fails, is cancelled, or is unexpectedly skipped.

### Isolated Python imports

The Python matrix and MAID jobs in this repository import `jsonschema` and `yaml` with
`python -I` before parallel checks. Isolated Python ignores `PYTHONPYCACHEPREFIX`.
Preparing these imports keeps wheel tests from writing bytecode into the shared
environment while knockout checks that its dependencies are unchanged.

### Full-size TypeScript checks

Some tests execute all 65,536 cases of a TypeScript contract. Each such check needs about four cores
to finish within its 30 second limit, so with four pytest workers on a hosted runner they time out.
These tests are listed in `tests/support/full_domain_tests.txt`. The `full-domain-checks` job of
`maid-test.yml` runs them one at a time on Python 3.12. The Python matrix, MAID validation, and MAID
test jobs of this repository set `MAID_FULL_DOMAIN_CHECKS=separate` and skip them. Local runs leave
the variable unset and run every test, and so do forks and callers in other repositories. When you
add a test of this size, add it to the list and update the count in
`tests/ci/test_full_domain_checks.py`.

No hosted job runs the checks in `tests/support/local_only_tests.txt`. Jobs with
`MAID_FULL_DOMAIN_CHECKS=separate` skip them too, with a reason of their own. The list has one
entry, a transition of an object with 16 fields over all 65,536 cases. It took 22 to 29 seconds on
some hosted processors and 34 to 38 seconds on others, so its result depended on the processor that
GitHub assigned. Run it locally after a change to TypeScript execution:

```bash
uv run python -m pytest @tests/support/local_only_tests.txt
```

`full_domain_tests.txt` also holds the resource budget tests in
`tests/performance/test_typescript_verification_budgets.py`. They are smaller, but they watch the
memory of every worker process, and parallel tests can keep them from seeing a short-lived worker.

This job installs Node 26, the version that [semantic verification](semantic-verification.md) is
measured with. The older Node of the hosted runner needs much more processor time for each case. The
other jobs keep the runner's Node.

## Validation Gate

Use the validation template when a pull request or push should prove that the
active manifest chain, file-tracking checks, changed-scope checks, and declared
tests still hold.

```yaml
name: MAID Validation

on:
  pull_request:
  push:
    branches: [main]

jobs:
  maid-validation:
    uses: mamertofabian/maid-runner/.github/workflows/maid-validation.yml@main
    with:
      python-version: "3.12"
      install-command: uv sync --group dev
      manifest-dir: manifests/
      test-jobs: 2
```

For `pull_request` runs, the template fetches the base branch and runs
`maid verify --base-ref origin/<base> --json`. That explicit base ref is
important in CI because changed-scope validation should compare the pull
request against the branch it targets, not against whatever local Git metadata
happens to be available.

For direct `push` runs, the template runs the full repository gate with
`--no-changed-scope`. Push validation should validate all active manifests
without requiring a pull-request base branch.

If a caller needs a custom comparison base, pass `base-ref`:

```yaml
jobs:
  maid-validation:
    uses: mamertofabian/maid-runner/.github/workflows/maid-validation.yml@main
    with:
      base-ref: origin/dev
```

The workflow writes `.maid/maid-verify.json`, uploads it as the
`maid-verify-report` artifact, and appends a concise status block to
`$GITHUB_STEP_SUMMARY`. A non-zero `maid verify` exit code fails the job, so the
workflow can be used as a PR validation gate.

### SARIF Code Scanning Upload

<!-- _sarif_upload_guidance -->

Set `upload-sarif: true` when the validation workflow should also upload a
SARIF report to GitHub code scanning. The reusable workflow still fails or
passes on the `maid verify` exit code; SARIF is an additional report generated
from the same validation result. The SARIF artifact and code-scanning upload run
with `if: always()`, so failed validation can still produce inline annotations.

```yaml
name: MAID Validation

on:
  pull_request:
  push:
    branches: [main]

permissions:
  actions: read
  contents: read
  security-events: write

jobs:
  maid-validation:
    uses: mamertofabian/maid-runner/.github/workflows/maid-validation.yml@main
    with:
      python-version: "3.12"
      install-command: uv sync --group dev
      manifest-dir: manifests/
      test-jobs: 2
      upload-sarif: true
```

GitHub requires `security-events: write` for
`github/codeql-action/upload-sarif`. For private repositories, the workflow also
requires `actions: read` and `contents: read`, and code scanning for private
repositories requires GitHub Advanced Security. Leave `upload-sarif` at its
default `false` value when that permission or product access is not available.

## Test And Coverage Gate

Use the test template when CI should run the manifest-declared test commands
and then publish a conventional coverage report.

```yaml
name: MAID Test

on:
  pull_request:
  push:
    branches: [main]

jobs:
  maid-test:
    uses: mamertofabian/maid-runner/.github/workflows/maid-test.yml@main
    with:
      python-version: "3.12"
      install-command: uv sync --group dev
      manifest-dir: manifests/
      test-jobs: 2
      coverage-command: uv run python -m pytest tests/ --cov --cov-report=xml
```

The template runs `maid test --json` before coverage. This keeps MAID's
manifest-declared test contract as the gate and treats coverage as a separate,
overridable reporting command. Set `coverage-command` to the command your
project already uses, or leave the default when `pytest-cov` is available.

The workflow writes `.maid/maid-test.json`, uploads it as the `maid-test-report`
artifact, uploads `coverage.xml` as the `coverage-report` artifact when present,
and appends the MAID test status to `$GITHUB_STEP_SUMMARY`.

The examples use `@main` because this repository publishes exact release tags
such as `v2.16.1`, not a moving `v2` major tag. Pin to an exact release tag
after the templates are released if your project needs immutable CI behavior.

## Inputs

Both templates accept:

- `python-version`: Python version installed by `actions/setup-python`.
- `install-command`: Dependency installation command, usually `uv sync` or
  `uv sync --group dev`.
- `manifest-dir`: Manifest directory passed to MAID.
- `test-jobs`: Parallel MAID test jobs.
- `pytest-workers`: Pytest-xdist workers used inside manifest test commands.

<!-- _github_actions_pytest_worker_guidance -->
Direct CI runs in this repository default to four pytest workers to match
GitHub-hosted runner capacity. Reusable-workflow callers that omit
`pytest-workers` retain their own repository worker policy; callers can provide
an explicit supported override. This does not change maid-runner's
eight-worker local default.

`maid test` joins compatible pytest commands of all manifests into one command. In this repository
that command can need more than the default 600 seconds on a hosted runner, so these jobs pass
`--command-timeout 2400` to `maid test` and `--test-command-timeout 2400` to `maid verify`. Callers
in other repositories keep the default. They can pass `--test-command-timeout` to `maid verify`
through `extra-verify-args`. `maid-test.yml` has no input for the limit.

`maid-validation.yml` also accepts:

- `base-ref`: Explicit comparison base for `maid verify --base-ref`.
- `extra-verify-args`: Extra flags for local policy, such as `--advisory`.
- `upload-sarif`: Generate `.maid/maid-verify.sarif` and upload it to GitHub
  code scanning through `github/codeql-action/upload-sarif`. Defaults to
  `false`.

`maid-test.yml` also accepts:

- `coverage-command`: Follow-up coverage command run after `maid test --json`.
