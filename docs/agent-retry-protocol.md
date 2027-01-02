# Agent Retry Protocol

This protocol defines how MAID-aware agent loop tools retry failed gates with a
self-contained failure packet. It is a loop contract for reference tools under
`tools/`, not a new orchestrator product.

## Loop Contract

1. Run the gate with `--packet`, for example:

   ```bash
   uv run maid verify --packet .maid/last-failure-packet.json
   ```

2. If the gate passes, stop. At a recognizable existing packet path, a passing
   packet-aware gate replaces stale failure state with a version-1 marker whose
   `exit_code: 0` and failure sections are empty. The loop must use the gate
   result and packet `exit_code`; it must not use packet-file existence as a failure signal
   or replay this cleared marker as an older failure.

3. If the gate fails, read the packet from `.maid/last-failure-packet.json` or
   the configured packet path.

4. Pass the parsed packet to the next agent attempt. The agent applies
   `next_action`-guided fixes within the active manifest scope, then the loop
   must re-run the same gate.

5. The default 5 attempt bound prevents silent endless retry. If the gate still
   fails after the bound, stop and escalate to a human with the final packet path
   and final packet content.

The loop must not reinterpret `next_action` kinds. If a packet names
`edit-tests`, `edit-manifest`, `revise-plan`, or `escalate-human`, that action
is surfaced to the agent as the packet's explicit instruction. Contract changes
stay loud through plan revision; the loop does not silently weaken tests or
manifests to make a gate pass.

## Packet Schema

Failure packets use these eight base keys and may carry the optional extensions below.

- `packet_version`: integer schema version.
- `command`: command argv list for the failed gate.
- `exit_code`: gate exit code; failure packets use 1, while a successfully
  cleared stale packet uses 0.
- `project_root`: absolute project root path.
- `manifest`: failed manifest entries, including path, goal, type, declared
  files, artifact lists, and validate commands.
- `diagnostics`: ordered errors and warnings with code, message, file, line
  where available, suggestion, and `next_action`.
- `test_output`: failed validate command output with exit code and bounded tail.
- `environment`: MAID and Python version details.

The packet contains retry context, not arbitrary repository contents. File
contents and full logs stay out of the packet so it remains prompt-sized.

## Escalation

Escalation is required when the attempt bound is exhausted, when the packet
explicitly requests `escalate-human`, or when the agent cannot act within the
manifest scope. Escalation output includes the final packet path and final
packet content so a human can inspect the exact failing gate state without
rerunning discovery.

### Semantic counterexamples

An explicit failed `maid verify --packet PATH` may add `counterexamples` to
a version-1 packet alongside `requirements` and `trust_boundaries`. The
section has its own version, total, omitted count and ordered records. Its
32 KiB budget includes JSON escaping and indentation. Clearing the packet
removes all three extensions. An implicit profile packet does not trigger
additional executions.

Use `contract.counterexample_inputs: true` only for non-sensitive scalar
fixtures. This authorizes local export of inputs and results under a current
lock, matching test pins and valid red evidence. Leave it absent to withhold
those values. Redacted records have a null witness and a fixed reason. Report
inspection, ordinary verification and successful gates do not reproduce
counterexamples. The disclosure flag concerns this packet section. Verify
reports and ordinary command logs may still contain test data.

Each record identifies the local project, locked manifest, artifact, property,
contract, source and backend. Its ID binds those fields and the witness role.
Original and minimized observations must reproduce before export. A digest
detects drift and is not authentication. Treat packets as trusted local data,
keep them out of version control and never execute embedded commands.

### Repair a single witness

Follow the [executable maximum example](reference/examples.rst#counterexample-repair)
in a trusted local project. Select an approved record by owner, property ID
and role. A null witness is redacted. Never reconstruct it from logs.
Run `maid replay <counterexample-id> --packet PATH --json`. It executes one
tuple against the current local function. It ignores command strings and
environment data from the packet. It does not run the suite or clear the
packet. A changed source digest identifies a fresh repair attempt.

Exit 1 signals a reproduced or changed failure. Exit 2 means the replay
was invalid or unavailable. Check the owner, red evidence and pinned tests
before proceeding. Exit 0 means the selected property held on this input.
After an authorized implementation edit, replay and rerun the original gate.
Read the replacement packet when that gate still fails. Count full repair
attempts toward the default limit of five. Escalate sooner on an explicit
human action, loss of scope or an untrusted packet. Adding a permanent
regression test requires a separate approved revision with fresh red evidence.

### Replay a state transition

For [withdrawals](reference/examples.rst#one-withdrawal-per-fixture),
version 6 reports cover transitions and mixed runs. Transition failures use
version 2 of the counterexamples section. Disclosure requires a current
plan lock with `counterexample_inputs: true`, pinned tests and red evidence
even for transition report values. Without approval, use rule IDs and
counts to diagnose the failure. Passive inspection rejects a redacted
failure as incomplete witness evidence. Rerun verification locally.

Replay rebuilds one fresh fixture from approved initial fields and arguments.
The observed final fields serve only as evidence. Check the selected rule,
source change and failure reason, then run the full gate to check sibling
rules and every other eligible tuple. Keep ordinary test logs free of secrets.

### Replay a TypeScript property

Follow [the TypeScript maximum example](reference/examples.rst#repair-a-typescript-maximum).
Use a private, explicit packet outside the project. Without current locked
disclosure, matching pins and positive red evidence for each executing group,
the TypeScript collector withholds witnesses. The v3 section includes
confirmed cases identified by `ce3-` IDs. Select by owner, target, property
and role. A minimized case requires its original. Never infer inputs from a
report or include sensitive packet contents in agent messages.

Replay executes trusted local code with user permissions. It recompiles the
current target and checks one approved rule. A source-only repair may change
the result. Replay leaves the packet, plan and verification state unchanged.
A stale environment, invalid packet or approval mismatch requires investigation.
Repeat the full verification command even after exit 0 from replay and select
any next case from the replacement packet. Stop after five repair attempts
or earlier if human approval, broader scope or a new test pin is needed.

### Replay a TypeScript transition

Use the [withdrawal workflow](reference/examples.rst#verify-a-typescript-withdrawal)
with the same approval and privacy controls. An explicit local failure
packet may include v4 records with `ce4-` IDs. Transition witnesses are
originals only. Protect both snapshots, arguments and results. Never copy
their values into public logs or messages.

Replay rebuilds one fresh object and compares the selected property on the
current export. Version 4 replay JSON sets `selected_rule_only` to true.
Its failed IDs cover only that selection. A changed final state can yield
`changed-failure` even when the return value is identical. Exit 0 still
requires a complete recheck. Rerun the original gate after every repair,
use only the replacement packet and keep the existing five-attempt limit.
Escalate loss of approval, unexpected dependency drift or a scope change.

## Compare maximum repairs in Python and TypeScript

One repaired maximum case can pass replay while 255 pairs still fail. Keep raw observations private and run the complete approved gate after every repair. See the [executable comparison](reference/examples.rst#maximum-repair-parity).

## Retry a mixed verification after input drift

Run the following with `uv run python` in a trusted, provisioned checkout
after `npm ci`. This example changes a branch in a six-pair domain.
It uses an external private report for passive inspection. Each live run starts Vitest and the semantic worker, including the
unchanged second run. The per-run validation command cache does not
persist between invocations. Exercise persistent Python coverage and
knockout evidence separately with these checkout commands.

~~~sh
uv run python -m pytest -q tests/cli/test_artifact_coverage_evidence_cache.py
uv run python -m pytest -q tests/cli/test_enforce_contract_impact.py::test_warm_coverage_knockout_and_test_caches_cannot_hide_changed_provider
~~~

If a test pin changes, stop for renewed approval. On a package,
compiler or dependency change, repeat assessment and follow its current
recommendation, including wider checks for uncertain resolution.
Use an approved packet for a narrow reproduction only. The full gate
must still pass before handoff.

<!-- retry-freshness -->
~~~python
import json, os, shutil, subprocess, tempfile
from pathlib import Path
from tools.semantic_parity import mixed_parity_project

owner = "manifests/math.manifest.yaml"

def cli(root, code, *args):
    p = subprocess.run(["maid", *args], cwd=root, capture_output=True,
                       env=dict(os.environ, npm_config_offline="true"), timeout=90)
    if p.returncode != code:
        raise RuntimeError((args[0], p.returncode, code))
    if "--json" in args:
        return json.loads(p.stdout)

def prepare(root):
    for name, text in mixed_parity_project().items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    shutil.copytree("node_modules", root / "node_modules", symlinks=True,
                    ignore=shutil.ignore_patterns(".vite*", ".cache"))
    for manifest, target, red in [
        (owner, "src/math.ts", "export function maximum(a:number,b:number):number{return -1;}"),
        ("manifests/z.manifest.yaml", "calc.py", "def maximum(a:int,b:int)->int:return -1\n")
    ]:
        source = root / target
        good = source.read_text().replace("!== 42", "!== 41")
        source.write_text(red)
        cli(root, 0, "plan", "lock", manifest)
        source.write_text(good)

def verify(root, code, packet=None):
    extra = ["--packet", str(packet)] if packet else []
    return cli(root, code, "verify", "--no-changed-scope", "--keep-going",
               "--summary", "--obligations", owner, "--json",
               "--require-red-evidence", "--require-plan-lock", *extra)

def inspect(root, report, code):
    return cli(root, code, "obligations", owner, "--report", str(report), "--json")

def show(report):
    [check] = [c for c in report["obligations"]["semantic_checks"] if c["manifest_path"] == owner]
    print(check["evidence"]["status"])

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "demo"
        prepare(root)
        show(verify(root, 0))
        warm = verify(root, 0)
        show(warm)
        report = Path(d) / "view.json"
        report.write_text(json.dumps(warm))
        print(inspect(root, report, 0)["obligations"]["inspection"])
        target = root / "src/math.ts"
        before = target.read_text()
        target.write_text(before.replace("!== 41", "!== 42"))
        show(verify(root, 1))
        target.write_text(before)
        show(verify(root, 0))
~~~
