Usage Examples
==============

Validate One Manifest
---------------------

:func:`maid_runner.validate` validates a single manifest file and returns a
:class:`maid_runner.ValidationResult`.

.. code-block:: python

   from maid_runner import ValidationResult, validate

   result: ValidationResult = validate("manifests/add-auth.manifest.yaml")
   if not result.success:
       for error in result.errors:
           print(f"{error.code}: {error.message}")

Validate A Manifest Directory
-----------------------------

:func:`maid_runner.validate_all` validates every active manifest in a directory
and returns a :class:`maid_runner.BatchValidationResult`.

.. code-block:: python

   from maid_runner import BatchValidationResult, validate_all

   batch: BatchValidationResult = validate_all("manifests/")
   print(f"{batch.passed}/{batch.total_manifests} manifests passed")

Load, Edit, And Save A Manifest
-------------------------------

:func:`maid_runner.load_manifest` and :func:`maid_runner.save_manifest` expose
the manifest parser and writer used by the CLI.

.. code-block:: python

   from maid_runner import Manifest, load_manifest, save_manifest

   manifest: Manifest = load_manifest("manifests/add-auth.manifest.yaml")
   manifest.metadata["reviewed_by"] = "api-reference-example"
   save_manifest(manifest, "manifests/add-auth.manifest.yaml")

Use The Validation Engine
-------------------------

:class:`maid_runner.ValidationEngine` is the lower-level entry point when an
application needs to reuse a configured engine across calls.

.. code-block:: python

   from maid_runner import ValidationEngine

   engine = ValidationEngine(project_root=".")
   result = engine.validate("manifests/add-auth.manifest.yaml")
   print(result.success)

Work With Manifest Chains
-------------------------

:class:`maid_runner.ManifestChain` gives callers direct access to manifest-chain
resolution when they need to inspect effective task history.

.. code-block:: python

   from maid_runner import ManifestChain

   chain = ManifestChain("manifests")
   active_manifests = chain.active_manifests()
   print([manifest.source_path for manifest in active_manifests])

Generate A Snapshot
-------------------

:func:`maid_runner.generate_snapshot` creates a manifest-style snapshot from an
existing source file.

.. code-block:: python

   from maid_runner import generate_snapshot

   snapshot = generate_snapshot("maid_runner/core/validate.py")
   print(snapshot.files_snapshot[0].path)

Register Validators
-------------------

:class:`maid_runner.ValidatorRegistry` stores the language validators used by
validation flows.

.. code-block:: python

   from maid_runner import ValidatorRegistry

   registry = ValidatorRegistry.with_builtin_validators()
   print(sorted(registry.supported_extensions()))

Verification requirements
-------------------------

The first release with verification strength support is required. MAID Runner
2.30.0 and earlier cannot load these v2 declarations. Use ``maid schema --version 2``
to check for the verification definition. The ``verification_require`` tuple on
``Manifest`` and ``ArtifactSpec`` preserves local declaration order. Omission
leaves the tuple empty. The supported kinds are structural, behavioral,
runtime, knockout and property.

.. code-block:: yaml

   schema: "2"
   type: feature
   goal: Check prices
   verification:
     require: [runtime]
   files:
     edit:
       - path: price.py
         artifacts:
           - kind: function
             name: price
             args: []
             returns: int
             verification:
               require: [knockout]
     read: [tests/test_price.py]
   validate:
     - python -m pytest tests/test_price.py

Here handoff requires runtime execution for each production function and
knockout detection for ``price``. Artifact declarations add to the manifest
and profile gates. A passing structural check cannot replace either observation.
Missing, skipped, failed, unsupported or inconclusive required evidence blocks
verification. Property checks remain unsupported until a backend is available.

Run ``maid verify --profile handoff --summary --obligations manifests/price.manifest.yaml --json``
to inspect origins and results. The selected view retains the whole-run
verdict. Store the report outside the project and use ``maid obligations``
with ``--report`` for trusted local inspection. Policy reports use version 2.
A successful gate returns 0, unmet requirements return 1 and invalid inspection
input returns 2. Old reports cannot prove newly declared requirements.

Report freshness covers project files, the test command environment, the
interpreter and validate-command tools. It ignores ``SHLVL``, ``_`` and
``OLDPWD``, which can differ between equivalent shell invocations such as
piped and unpiped commands; tests that read those variables are not
protected by freshness. The interpreter is identified by its resolved path,
content and resolved environment prefix, so ``python`` and ``python3`` links
to one binary match when they belong to the same environment. Reports saved by
runners before this rule are stale once and must be regenerated.

Trust assumptions
-----------------

Use the optional v2 ``assumptions`` list to state dependencies that checks
cannot establish. Each ID starts with a lowercase ASCII letter and contains
up to 64 lowercase letters, digits or hyphens. Set ``evidence`` to ``mocked``,
``external`` or ``unverified``. Write non-sensitive single-line labels for
``dependency`` (128 characters maximum) and ``guarantee`` (512 maximum).

An artifact's ``assumption_ids`` list refers to IDs in its own manifest.
Unreferenced assumptions apply to the whole manifest. Omit empty lists.
Changing declarations or links requires fresh plan evidence. Check
``maid schema --version 2`` for support before using these fields.

Mocked settlement
~~~~~~~~~~~~~~~~~

Create the following three files in a clean local project. The fake gateway
returns a successful response without contacting a bank. The response is
observable in the test. Settlement and rollback remain author assumptions.

``manifests/pay.manifest.yaml``

.. settlement-file manifests/pay.manifest.yaml

.. code-block:: yaml

   schema: "2"
   goal: Exercise payment authorization and capture
   type: feature
   verification:
     require: [runtime]
   assumptions:
     - id: gateway
       dependency: Fake bank
       guarantee: A successful response means settlement
       evidence: mocked
     - id: rollback
       dependency: Ledger
       guarantee: Rollback is atomic
       evidence: external
   files:
     create:
       - path: pay.py
         artifacts:
           - kind: function
             name: authorize
             args: []
             returns: bool
             assumption_ids: [gateway]
           - kind: function
             name: capture
             args: []
             returns: bool
             assumption_ids: [gateway, rollback]
     read: [test_pay.py]
   validate: [python -m pytest test_pay.py -q]

.. end-settlement-file

``pay.py``

.. settlement-file pay.py

.. code-block:: python

   def _fake_gateway():
       return {"accepted": True}

   def authorize() -> bool:
       return _fake_gateway()["accepted"]

   def capture() -> bool:
       return _fake_gateway()["accepted"]

.. end-settlement-file

``test_pay.py``

.. settlement-file test_pay.py

.. code-block:: python

   from pay import authorize, capture

   def test_payment():
       assert authorize()
       assert capture()

.. end-settlement-file

Run ``maid verify --no-changed-scope --summary``. Expect one mocked gateway
and one external rollback assumption. The two references to ``gateway``
count once. Replace ``assert capture()`` with ``assert callable(capture)``
and run ``maid verify --no-changed-scope --json --packet``. The test still
passes, but verification exits 1 because capture did not run. The packet
links the missing coverage to ``gateway`` and ``rollback``. Restore the
original assertion and repeat the command to clear the failure.

A trust section records the local ID, owner, category, scope keys, linked
obligations and failing IDs. It omits dependency and guarantee text. The
attribution is ``artifact``, ``manifest-only``, ``mixed`` or ``unknown``.
The section adds at most 16 KiB to the persisted packet. Check ``total``
and ``omitted`` for whole declarations left out of the packet. Entries with
unsafe paths or opaque artifact keys are omitted to avoid disclosing local
data. Packet keys support qualified identifiers and simple parenthesized
type lists such as ``(int,str)``. In scope labels, percent signs and control
characters are escaped as a percent sign followed by six hexadecimal digits.

Bounded semantic contracts
--------------------------

Use a runner whose v2 schema includes ``contract``. Earlier strict readers
reject this field. A declared contract requires property evidence even when
``verification.require`` is absent. This artifact fragment checks a finite
domain of 65,536 pairs for a pure synchronous Python function.

.. code-block:: yaml

   kind: function
   name: maximum
   args: [{name: a, type: int}, {name: b, type: int}]
   returns: int
   contract:
     domains: {a: {min: 0, max: 255}, b: {min: 0, max: 255}}
     requires: []
     ensures:
       - {id: lower-a, expression: "result >= a"}
       - {id: lower-b, expression: "result >= b"}
       - {id: member, expression: "result == a or result == b"}

Integer bounds are inclusive. Boolean parameters take both values automatically.
Set ``args: []`` for a nullary function. Changing a bound, precondition or
property requires fresh plan evidence.

Predicates use names, decimal integers, True and False, parentheses,
comparisons, ``and``, ``or``, ``not``, addition, subtraction and multiplication.
Only postconditions may reference ``result``. The runner checks types and
every branch before execution. All preconditions must hold. Expressions
cannot call functions, access attributes, index values or import modules.

The limits are 16 parameters, 32 predicates, 1024 UTF-8 bytes per expression,
16 levels each of expression depth and parenthesis nesting, 128 expression
nodes, signed 64-bit integers and 65,536 candidate tuples before filtering.
Overflow in a predicate prevents a successful check.

Use ``maid verify --summary`` only on trusted project code. MAID checks the
declared pure function in a fresh supervised interpreter on Linux with procfs.
The worker limits runtime to 30 seconds and combined output to 64 KiB per
function. It does not sandbox filesystem, network or other side effects.
Unsupported supervision, empty eligibility and interrupted enumeration
cannot establish success. Verification also runs ordinary validation and tests.

For the example, ``return 0 if a == 42 else max(a, b)`` passes examples
using (1, 2) and (3, 2). Exhaustive checking reports 65,280 passes and 256
violating tuples. The lower-a rule first fails at (42, 0), while lower-b
and member first fail at (42, 1). Returning ``max(a, b)`` passes all 65,536
pairs. This establishes results only within the specified bounds.

Use ``maid verify --summary --obligations manifests/example.manifest.yaml --json``
to save a v4 report outside the project. The report contains scalar
counterexamples. Use non-sensitive fixtures. The provenance digest binds
the context digest, verdict and report body using compact sorted JSON.
It checks freshness, not authenticity. Inspect trusted reports with
``maid obligations manifests/example.manifest.yaml --report PATH``.
Inspection validates counts and witnesses without executing target code.

Generated semantic checks
-------------------------

Install the optional ``generated`` extra (for a checkout, use
``uv sync --extra generated``). The default strategy stays exhaustive.
To sample larger finite domains, add these fields to ``contract``:

.. code-block:: yaml

   strategy: generated
   generation: {seed: 42, examples: 100, max_attempts: 1000, shrink_steps: 50}

The worker tries the lower corner first, then draws with the recorded
Hypothesis version and seed. Rejected and repeated inputs consume attempts.
Only distinct eligible inputs count toward the requested sample size.
Search exhaustion is inconclusive. A missing backend is unsupported.
After the first violation, bounded simplification keeps the same failing
rule and reason. A smaller witness is not necessarily minimal.
Version 5 inspection validates generated and mixed runs passively.
Sampled success covers only the observed inputs.

Counterexample repair
---------------------

Use a fresh directory for each exercise with MAID, Python and pytest on
PATH. The example runs trusted Python on Linux with procfs. Use synthetic,
non-sensitive inputs. A local packet is data, not permission to execute
a project. Do not use a packet from an untrusted source.

Lock an example
~~~~~~~~~~~~~~~

Create ``manifests/math.manifest.yaml``. The disclosure flag explicitly
allows the following scalar fixtures to be copied into the local packet.

.. repair-example manifest

.. code-block:: yaml

   schema: "2"
   type: feature
   goal: Return the larger integer
   files:
     create:
       - path: calc.py
         artifacts:
           - kind: function
             name: maximum
             args: [{name: a, type: int}, {name: b, type: int}]
             returns: int
             contract:
               counterexample_inputs: true
               domains: {a: {min: 0, max: 255}, b: {min: 0, max: 255}}
               ensures:
                 - {id: lower-a, expression: "result >= a"}
                 - {id: lower-b, expression: "result >= b"}
                 - {id: member, expression: "result == a or result == b"}
     read: [test_calc.py]
   validate: [python -m pytest -q test_calc.py]

.. end-repair-example

Save these examples as ``test_calc.py``.

.. repair-example test

.. code-block:: python

   from calc import maximum

   def test_both_orders():
       assert maximum(1, 2) == 2
       assert maximum(3, 2) == 3

.. end-repair-example

Start ``calc.py`` with a deliberately failing implementation. Confirm that
``python -m pytest -q test_calc.py`` fails for the intended reason.

.. repair-example red

.. code-block:: python

   def maximum(a: int, b: int) -> int:
       return -1

.. end-repair-example

After reviewing the contract, capture red evidence.

.. repair-example lock

.. code-block:: console

   maid plan lock manifests/math.manifest.yaml

.. end-repair-example

Reproduce the defect
~~~~~~~~~~~~~~~~~~~~

Replace only ``calc.py``. Both examples now pass, but the special case
violates the contract on 256 input pairs.

.. repair-example faulty

.. code-block:: python

   def maximum(a: int, b: int) -> int:
       return 0 if a == 42 else max(a, b)

.. end-repair-example

Run the same command after each edit. The first run exits 1.

.. repair-example verify

.. code-block:: console

   maid verify --no-changed-scope --require-plan-lock --require-red-evidence --packet --json

.. end-repair-example

Save the selector below outside the project as ``../select_case.py``.
Run it from the project root. Look for a non-null witness before replay.
When disclosure is disabled, missing or stale, the record can instead
contain a redaction reason. Stop there and review the current approval.

.. repair-example selector

.. code-block:: python

   import json
   from pathlib import Path

   packet = json.loads(Path(".maid/last-failure-packet.json").read_text())
   entry = next(r for r in packet["counterexamples"]["records"]
                if r["manifest_path"] == "manifests/math.manifest.yaml"
                and r["property_id"] == "lower-a" and r["role"] == "original")
   print(entry["counterexample_id"])

.. end-repair-example

In a POSIX shell, set ``CASE_ID=$(python ../select_case.py)``. This case
uses (42, 0). Expect actual zero and exit 1.

.. repair-example replay

.. code-block:: console

   maid replay "$CASE_ID" --json

.. end-repair-example

Try this intentionally incomplete repair to see why replay alone cannot
close the task.

.. repair-example partial

.. code-block:: python

   def maximum(a: int, b: int) -> int:
       return 0 if a == 42 and b != 0 else max(a, b)

.. end-repair-example

Replay the same ID. It returns 42 and exits 0 without clearing the packet.
Run the full verify command again. It still exits 1 with 255 violations.
Refresh CASE_ID using the replacement packet and reproduce (42, 1).
Now apply the general repair.

.. repair-example fixed

.. code-block:: python

   def maximum(a: int, b: int) -> int:
       return max(a, b)

.. end-repair-example

Replay the new ID and repeat verification. All 65,536 pairs pass. The
packet is cleared in place and the old ID is no longer replayable.

Other domains and permanent tests
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In a separate fresh copy, replace only the domains before locking.

.. repair-example singleton

.. code-block:: yaml

   domains: {a: {min: 42, max: 42}, b: {min: 10, max: 10}}

.. end-repair-example

Repeat the lock, faulty implementation, verify and selection steps.
The single witness (42, 10) returns zero. Apply the general repair and
observe 42 on replay. Run the full gate. A changed contract or test pin
invalidates the previous approval and replay exits 2.

With the generated extra installed, start another copy and set these
contract fields before locking. Every eligible pair exposes the defect.

.. repair-example generated

.. code-block:: yaml

   strategy: generated
   generation: {seed: 11, examples: 3, max_attempts: 10, shrink_steps: 25}
   domains: {a: {min: 42, max: 42}, b: {min: -100, max: -5}}

.. end-repair-example

Look for original (42, -100) and minimized (42, -5) records for lower-a.
Missing Hypothesis leaves generation unsupported. Approved existing IDs
still replay without search. A successful sample is not exhaustive proof.

For an otherwise authorized retry, this example takes the number of
completed repair attempts as its argument. Apply earlier escalation rules
from the agent retry protocol first.

.. repair-example stop

.. code-block:: python

   import sys
   print("escalate-human" if int(sys.argv[1]) >= 5 else "retry")

.. end-repair-example

To retain a permanent test, use a separate approved revision of the
singleton project with the faulty implementation in place. Append to
the already declared ``test_calc.py``.

.. repair-example regression

.. code-block:: python

   def test_regression():
       assert maximum(42, 10) == 42

.. end-repair-example

Confirm the new test fails with zero instead of 42. Capture fresh red
evidence with that test in place.

.. repair-example revise

.. code-block:: console

   maid plan revise manifests/math.manifest.yaml --reason "Pin the singleton regression"

.. end-repair-example

Check the revised test pin with ``maid plan status manifests/math.manifest.yaml``.
Then repair the function and rerun the full verify command.

One withdrawal per fixture
--------------------------

Use a transition contract for a synchronous function that mutates one flat
dictionary or plain local dataclass. Use synthetic data in a trusted local
project. The supervised worker bounds execution on Linux with procfs and
runs project code with your permissions.

Save this as ``manifests/bank.manifest.yaml``.

.. code-block:: yaml

   schema: "2"
   type: feature
   goal: Debit the account without changing its owner or currency
   files:
     create:
       - path: bank.py
         artifacts:
           - kind: function
             name: withdraw
             args: [{name: account, type: dict}, {name: amount, type: int}]
             returns: bool
             contract:
               mode: transition
               counterexample_inputs: true
               state:
                 parameter: account
                 shape: dict
                 fields:
                   - {name: balance, type: int, min: 0, max: 3}
                   - {name: owner, type: int, min: 7, max: 8}
                   - {name: currency, type: int, min: 1, max: 2}
               domains: {amount: {min: 0, max: 4}}
               requires: ["amount > 0 and amount <= account.balance"]
               ensures:
                 - {id: accepted, expression: "result == True"}
                 - {id: debit, expression: "account.balance == old(account.balance) - amount"}
               preserves:
                 - {id: owner-fixed, path: account.owner}
                 - {id: currency-fixed, path: account.currency}
     read: [test_bank.py]
   validate:
     - python -m pytest test_bank.py -q

Start ``bank.py`` with a failing implementation.

.. code-block:: python

   def withdraw(account: dict, amount: int) -> bool:
       return False

Save this example as ``test_bank.py``. It exercises the return value.

.. code-block:: python

   from bank import withdraw

   def test_example():
       assert withdraw(dict(balance=2, owner=7, currency=1), 1)

Run ``maid plan lock manifests/bank.manifest.yaml`` to capture the failure.
Replace the function with this faulty debit.

.. code-block:: python

   def withdraw(account: dict, amount: int) -> bool:
       account["owner"] = 918279
       account["balance"] -= amount + 1
       return True

Run ``maid verify --no-changed-scope --packet ../withdrawal.json``.
Of 80 candidates, 56 fail the precondition. Each of the 24 eligible calls
violates both ``debit`` and ``owner-fixed``. Select the debit record from
``counterexamples.records`` and run
``maid replay <counterexample_id> --packet ../withdrawal.json``.
Remove ``+ 1`` and replay it again. The debit now passes. Full verification
still blocks on the owner change. Remove the owner assignment and rerun
the original verify command. All 24 cases pass and the packet is cleared
in place.

A precondition reads initial fields. A postcondition reads final fields
and may use ``old(account.balance)`` for the initial value. Missing or
mistyped fields fail ``state-shape`` and dependent rules. Invalid returns
fail ``return-shape``. Bounds apply to initial inputs. The combined limit
is 16 scalar slots, 32 authored predicates including preservation rules
and 65,536 candidates before filtering. Boolean fields omit numeric bounds.

For a dataclass, set ``shape: dataclass``, use the local class name as the
parameter type and declare the class and its fields as artifacts. Use
ordinary instance storage without inheritance, slots, factories or custom
hooks. Each call gets fresh state. Generated strategies, nested state,
external effects and multi-step histories are outside this contract.

Contract changes and dependent verification
-------------------------------------------

Suppose a provider changes its precondition from ``x >= 0`` to ``x > 0``.
The Python implementation and the consumer manifests are unchanged. From
the project root, assess against the commit before the edit.

.. code-block:: console

   $ maid assess --since HEAD
   $ maid assess --since HEAD --json

Use ``--base-ref main`` instead to compare against the merge base with
``main``. Run the verification command printed by assessment. Verification
recomputes the comparison and adds affected owners to the ordinary task
selection. A failing dependent blocks the run even if the provider passes.
Inspect ``contract_impact.owners`` for the selected candidates and
``contract_impact.reasons`` for the paths through declarations and imports.
The paths label historical and current edges separately, so removing an
import in the same edit still exposes the old dependency.

Candidates indicate possible dependencies. Only separate runtime evidence
can establish observed calls. The current resolver follows Python imports,
declared reads and ownership links. It can narrow test selection for direct
pytest commands with explicit file or directory targets. Shell wrappers,
implicit discovery, ambiguous imports, an incomplete graph or unavailable
history can require all active checks. The resolver treats imports outside
the snapshot conservatively, including standard-library modules that can
load local code. It follows local package initializers and ancestor pytest
collection hooks. Explicit pytest configuration and plugin settings can
also require a full run. Inspect
``widening_reasons`` when this happens. Mandatory baseline and scope errors
still block verification. Formatting alone adds no semantic candidates.
Each attempt to reuse evidence remains subject to the existing project,
source, command and environment freshness checks.

Expanded verification grants no additional write access. Keep the provider's
approved scope and the consumers' test pins intact. A consumer repair that
requires new write permissions needs a separate planning decision.

A saved obligations report with dependent candidates or a full-scope
fallback uses version 7. Passive inspection reconstructs the comparison
against the pinned local commit and checks that the selected dependent
policies and trust links are still present. Keep the baseline available
when sharing reports inside a checkout. Reports without added candidates
or widening retain their existing format.

Repair a TypeScript maximum
---------------------------

Use an empty disposable directory on Linux with procfs, Python 3.10 or
newer and this version of MAID installed in the active Python environment.
Keep the same environment throughout. Use Node 22.12+, 24 or 26 within
those major versions, npm, local TypeScript 5.9.3 and Vitest 4.1.7.
The verification worker runs trusted project code with your permissions.
Use only nonsensitive fixtures and keep the parent directory private.
Install MAID's Python ``typescript`` extra for the structural checks. It
supplies tree-sitter and tree-sitter-typescript. The optional ``generated``
extra supplies Hypothesis for the sampling exercise. In a MAID checkout,
run ``uv sync --extra typescript --extra generated`` and activate its
environment before entering the example directory.

Create ``src``, ``tests`` and ``manifests``. Save this ``package.json``.

.. ts-repair-example package

.. code-block:: json

   {
     "private": true,
     "type": "module",
     "devDependencies": {"typescript": "5.9.3", "vitest": "4.1.7"}
   }

.. end-ts-repair-example

Run ``npm install`` once and keep ``package-lock.json`` for subsequent
``npm ci`` installs. Use this ``tsconfig.json``. Only the implementation
belongs to the semantic compiler project.

.. ts-repair-example config

.. code-block:: json

   {
     "files": ["src/math.ts"],
     "compilerOptions": {
       "module": "NodeNext", "moduleResolution": "NodeNext",
       "strict": true, "target": "ES2022", "types": [], "skipLibCheck": true
     }
   }

.. end-ts-repair-example

Save ``manifests/math.manifest.yaml``. These ``number`` arguments range
over safe integers only. A ``boolean`` argument has its own two values.
There is no conversion between booleans and numbers.

.. ts-repair-example manifest

.. code-block:: yaml

   schema: "2"
   type: feature
   goal: Return the larger of two bounded integers
   files:
     create:
       - path: src/math.ts
         artifacts:
           - kind: function
             name: maximum
             args: [{name: a, type: number}, {name: b, type: number}]
             returns: number
             contract:
               domains:
                 a: {min: 0, max: 255}
                 b: {min: 0, max: 255}
               ensures:
                 - {id: lower-a, expression: "result >= a"}
                 - {id: lower-b, expression: "result >= b"}
                 - {id: member, expression: "result == a or result == b"}
     read: [tests/math.test.ts]
   validate:
     - npx vitest run tests/math.test.ts

.. end-ts-repair-example

Save ``tests/math.test.ts``.

.. ts-repair-example test

.. code-block:: typescript

   import { expect, test } from 'vitest';
   import { maximum } from '../src/math';

   test('ordinary orders', () => {
     expect(maximum(5, 10)).toBe(10);
     expect(maximum(10, 5)).toBe(10);
     expect(maximum(-5, -10)).toBe(-5);
     expect(maximum(3, 3)).toBe(3);
   });

.. end-ts-repair-example

Start ``src/math.ts`` with the following deliberately incorrect result.

.. ts-repair-example red

.. code-block:: typescript

   export function maximum(a: number, b: number): number {
     return -1;
   }

.. end-ts-repair-example

Run the ordinary tests and confirm that the assertions fail.

.. ts-repair-example ordinary

.. code-block:: bash

   npx vitest run tests/math.test.ts

.. end-ts-repair-example

After review and approval, lock this red plan. MAID reruns Vitest
and records the failures. Stop on installation or compilation errors.

.. ts-repair-example lock

.. code-block:: bash

   maid plan lock manifests/math.manifest.yaml

.. end-ts-repair-example

Replace ``src/math.ts`` with this faulty implementation.

.. ts-repair-example faulty

.. code-block:: typescript

   export function maximum(a: number, b: number): number {
     return a !== 42 ? Math.max(a, b) : 0;
   }

.. end-ts-repair-example

Rerun the ordinary tests. All four assertions now pass. Check structure
and behavior with MAID.

.. ts-repair-example validate

.. code-block:: bash

   maid validate manifests/math.manifest.yaml

.. end-ts-repair-example

Use the following **full command** after each implementation change.
Keep both files outside the project so writing them cannot invalidate the
project fingerprint. The default in-project packet can change that fingerprint.

.. ts-repair-example verify

.. code-block:: bash

   maid verify --no-changed-scope --require-plan-lock --require-red-evidence --summary --obligations manifests/math.manifest.yaml --packet ../math.packet.json --json > ../math.report.json

.. end-ts-repair-example

Expect exit 1. In ``obligations.semantic_checks[0].evidence``, ``checked``
is 65,536 and ``violating`` is 256. All pairs with ``a == 42`` fail.
Several properties can fail on one pair. The default packet contains no
replayable TypeScript witnesses.

Approve local disclosure
~~~~~~~~~~~~~~~~~~~~~~~~

In this disposable project return to the initial red source. Add the
following field inside ``contract``. An approved packet can contain
sensitive inputs and actual results. Keep the packet local.

.. ts-repair-example disclose

.. code-block:: yaml

   counterexample_inputs: true

.. end-ts-repair-example

Confirm the tests fail again, review the disclosure change and obtain
approval before revising the lock.

.. ts-repair-example approve

.. code-block:: bash

   maid plan revise manifests/math.manifest.yaml --reason "Approve local TypeScript case disclosure"

.. end-ts-repair-example

Restore the faulty implementation and repeat the full command. Exit 1
now produces a v3 counterexample section. Inspect the saved report.

.. ts-repair-example inspect

.. code-block:: bash

   maid obligations manifests/math.manifest.yaml --report ../math.report.json --json

.. end-ts-repair-example

The historical failure also exits 1. Inspection checks the saved evidence
without invoking the target or updating the packet. ``historical-unverified``
does not certify the current implementation.

Save this selector as ``../select_case.py``. Run it from the project root
using the same Python environment.

.. ts-repair-example selector

.. code-block:: python

   from pathlib import Path
   from maid_runner.core.counterexamples import read_counterexamples

   packet = Path.cwd().parent / "math.packet.json"
   case, = (
       r for r in read_counterexamples(packet)
       if r.manifest_path == "manifests/math.manifest.yaml"
       and r.file_path == "src/math.ts" and r.function_name == "maximum"
       and r.property_id == "lower-a" and r.role == "original"
       and r.witness is not None
   )
   print(case.counterexample_id)

.. end-ts-repair-example

Set ``CASE_ID=$(python ../select_case.py)``. Stop if selection fails.
Replay the approved original for ``lower-a``, with inputs ``(42, 0)``.

.. ts-repair-example replay

.. code-block:: bash

   maid replay "$CASE_ID" --packet ../math.packet.json --json

.. end-ts-repair-example

Expect ``reproduced``, actual 0 and exit 1. Replay checks one rule on one
tuple. An invalid or unavailable case exits 2. Stop and check project
identity, approval and dependency drift before attempting another repair.

Compare the repairs
~~~~~~~~~~~~~~~~~~~

With permission to edit only ``src/math.ts``, try this partial repair.

.. ts-repair-example partial

.. code-block:: typescript

   export function maximum(a: number, b: number): number {
     return a !== 42 || b === 0 ? Math.max(a, b) : 0;
   }

.. end-ts-repair-example

The same replay exits 0 with ``satisfied``. The packet remains unchanged.
Rerun the full command. Exit 1 now reports 255 violating pairs. Select
again from the replacement packet. The first ``lower-a`` failure is
``(42, 1)``. Use this complete implementation.

.. ts-repair-example fixed

.. code-block:: typescript

   export function maximum(a: number, b: number): number {
     return Math.max(a, b);
   }

.. end-ts-repair-example

Rerun the full command. Exit 0 requires 65,536 checked pairs and zero
violations. The cleared packet no longer supplies a case, so replay of
the old ID exits 2. The manifest, lock and test pins stay unchanged across
source-only repairs. Count each full repair attempt toward the limit of
five. Escalate sooner on an approval problem, a scope change or untrusted
evidence.

Compare generated evidence
~~~~~~~~~~~~~~~~~~~~~~~~~~

Use two fresh copies of the initial fixture, each with the initial red
source. Apply one mapping below per copy inside ``contract`` before
review, approval and locking. Replace the original ``domains`` mapping
when a new one is supplied. In each copy confirm the ordinary failure,
lock, restore the faulty implementation and run the same full command.
Use separate private parent directories for the two reports and packets.

.. ts-repair-example generated

.. code-block:: yaml

   strategy: generated
   counterexample_inputs: true
   generation: {seed: 11, examples: 3, max_attempts: 10, shrink_steps: 25}
   domains:
     a: {min: 42, max: 42}
     b: {min: -100, max: -5}

.. end-ts-repair-example

Exit 1 follows the first draw. Inspect ``lower-a`` by role. The original
is ``(42, -100)`` and the reduced case is ``(42, -5)``. Both ``lower-a``
and ``member`` consume one reduction step, separate from the sample count.
The reduced case need not be globally minimal. Pin the Hypothesis version
for reproduction. Without the generated extra, generation is unsupported
and the required check blocks verification. Install the extra and rerun.

.. ts-repair-example miss

.. code-block:: yaml

   strategy: generated
   generation: {seed: 11, examples: 1, max_attempts: 1, shrink_steps: 0}

.. end-ts-repair-example

Keep the initial 0 through 255 bounds for this copy. The single lower
corner ``(0, 0)`` passes even with the defect. Exit 0 here covers one
sample. Only the exhaustive strategy checks all 65,536 pairs.

Pin a permanent regression
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Start a separate disposable copy at the approved disclosure step with a
fresh lock and the faulty source. After obtaining permission to change
tests, append this case to ``tests/math.test.ts``.

.. ts-repair-example regression

.. code-block:: typescript

   test('the first lower-a failure', () => {
     expect(maximum(42, 0)).toBe(42);
   });

.. end-ts-repair-example

Run Vitest to confirm this assertion fails. Review the revised plan and
obtain approval to change the pin before repairing the implementation.

.. ts-repair-example revise

.. code-block:: bash

   maid plan revise manifests/math.manifest.yaml --reason "Pin the approved maximum regression"

.. end-ts-repair-example

Confirm fresh red evidence, then apply the complete implementation and
repeat the full command. A successful replay alone cannot authorize a pin
change or establish full verification.

Verify a TypeScript withdrawal
------------------------------

A successful return can hide a change to the account owner. This example
checks the caller's object after one synchronous invocation. Each case
starts with a fresh object. MAID observes the original reference even
when the function reassigns its parameter. The evidence covers final
state only. It cannot certify intermediate writes or transaction histories.

Use a private disposable directory on Linux with procfs, Python 3.10+
and Node 22.12 or later within major 22, 24 or 26. From a MAID checkout
run ``uv sync --no-dev --extra typescript`` and activate that environment
before switching to the example directory. Use trusted code and synthetic
data. Project code runs with your permissions. Create ``manifests``, ``src``
and ``tests``. Save ``package.json`` and run ``npm install`` once.
Retain the resulting lockfile for ``npm ci``.

.. ts-withdrawal package

.. code-block:: json

   {
     "private": true,
     "type": "module",
     "devDependencies": {"typescript": "5.9.3", "vitest": "4.1.7"}
   }

.. end-ts-withdrawal

Use this single-file ``tsconfig.json``.

.. ts-withdrawal config

.. code-block:: json

   {
     "files": ["src/bank.ts"],
     "compilerOptions": {
       "module": "NodeNext", "moduleResolution": "NodeNext",
       "target": "ES2022", "strict": true, "types": [], "skipLibCheck": true
     }
   }

.. end-ts-withdrawal

Save ``manifests/bank.manifest.yaml``. The explicit opt-in allows local
disclosure of confirmed inputs, initial and final state, and results
after approval. Omit it for private count-only verification.

.. ts-withdrawal manifest

.. code-block:: yaml

   schema: "2"
   goal: Debit an affordable withdrawal and preserve the owner
   type: feature
   files:
     create:
       - path: src/bank.ts
         artifacts:
           - kind: function
             name: withdraw
             args:
               - {name: account, type: Account}
               - {name: amount, type: number}
             returns: boolean
             contract:
               mode: transition
               counterexample_inputs: true
               state:
                 parameter: account
                 shape: object
                 fields:
                   - {name: balance, type: number, min: 0, max: 3}
                   - {name: owner, type: number, min: 7, max: 8}
               domains: {amount: {min: 0, max: 4}}
               requires: ["amount > 0 and amount <= account.balance"]
               ensures:
                 - {id: accepted, expression: "result == True"}
                 - {id: debit, expression: "account.balance == old(account.balance) - amount"}
               preserves:
                 - {id: owner-fixed, path: account.owner}
     read: [tests/bank.test.ts]
   validate:
     - npx vitest run tests/bank.test.ts

.. end-ts-withdrawal

Save ``tests/bank.test.ts``.

.. ts-withdrawal test

.. code-block:: typescript

   import { expect, test } from 'vitest';
   import { withdraw } from '../src/bank';

   test('ordinary withdrawal', () => {
     const account = { balance: 3, owner: 7 };
     expect(withdraw(account, 2)).toBe(true);
     expect(account).toEqual({ balance: 1, owner: 7 });
   });

.. end-ts-withdrawal

Start ``src/bank.ts`` with a deliberately failing implementation.

.. ts-withdrawal red

.. code-block:: typescript

   type Account = { balance: number; owner: number };
   export function withdraw(account: Account, amount: number): boolean {
     return false;
   }

.. end-ts-withdrawal

Confirm the ordinary example fails on the returned boolean.

.. ts-withdrawal ordinary

.. code-block:: bash

   npx vitest run tests/bank.test.ts

.. end-ts-withdrawal

Have the contract and disclosure reviewed and approved. Lock the plan
with the failing source still in place. MAID records fresh red evidence.

.. ts-withdrawal lock

.. code-block:: bash

   maid plan lock manifests/bank.manifest.yaml

.. end-ts-withdrawal

Replace ``src/bank.ts`` with this implementation. Vitest now passes
because the example withdraws two units.

.. ts-withdrawal faulty

.. code-block:: typescript

   type Account = { balance: number; owner: number };
   export function withdraw(account: Account, amount: number): boolean {
     account.balance = account.balance - amount;
     if (amount === 1) account.owner = 0;
     return true;
   }

.. end-ts-withdrawal

Repeat this **full gate** after each change. Use a private packet
outside the project so its creation cannot invalidate the report.

.. ts-withdrawal verify

.. code-block:: bash

   maid verify --no-changed-scope --require-plan-lock --require-red-evidence --packet ../withdrawal.packet.json --json

.. end-ts-withdrawal

Expect exit 1. Four balances, two owners and five amounts give 40
candidates. The precondition excludes 28. Six of the 12 eligible
withdrawals fail ``owner-fixed``. The other four rules pass, including
automatic checks ``state-shape`` and ``return-shape``. Field bounds
limit initial values. A final owner of zero is a valid integer which
violates preservation.

Save ``../select_withdrawal.py`` and run it from the project root.

.. ts-withdrawal selector

.. code-block:: python

   from pathlib import Path
   from maid_runner.core.counterexamples import read_counterexamples

   packet = Path.cwd().parent / "withdrawal.packet.json"
   case, = (
       r for r in read_counterexamples(packet)
       if r.manifest_path == "manifests/bank.manifest.yaml"
       and r.file_path == "src/bank.ts" and r.function_name == "withdraw"
       and r.property_id == "owner-fixed" and r.role == "original"
       and r.method == "transition" and r.counterexample_id.startswith("ce4-")
       and r.witness is not None
   )
   print(case.counterexample_id)

.. end-ts-withdrawal

Set ``CASE_ID=$(python ../select_withdrawal.py)``. Stop if selection
fails. Replay this case on the current implementation.

.. ts-withdrawal replay

.. code-block:: bash

   maid replay "$CASE_ID" --packet ../withdrawal.packet.json --json

.. end-ts-withdrawal

Replay exits 1 with ``reproduced``. The selected case starts at balance
1, owner 7 and withdraws 1. Replay checks just one rule and leaves the
packet unchanged. Try this intentionally incomplete repair.

.. ts-withdrawal partial

.. code-block:: typescript

   type Account = { balance: number; owner: number };
   export function withdraw(account: Account, amount: number): boolean {
     if (amount === 1 && !(account.balance === 1 && account.owner === 7))
       account.owner = 0;
     account.balance = account.balance - amount;
     return true;
   }

.. end-ts-withdrawal

Replay the same ID. It now exits 0, but the full gate still exits 1
with five violating withdrawals. The replacement packet supplies a new
ID. Select again and keep that ID while applying the general repair.

.. ts-withdrawal fixed

.. code-block:: typescript

   type Account = { balance: number; owner: number };
   export function withdraw(account: Account, amount: number): boolean {
     account.balance = account.balance - amount;
     return true;
   }

.. end-ts-withdrawal

Repeat the full gate. Exit 0 means all 12 eligible cases passed and
the packet was cleared. Replaying the previous ID now exits 2. No
test, contract or approval changed during the repairs.

The supported record has one local alias with exact, flat, mutable
``number`` or ``boolean`` fields. A number must be a safe integer.
This exhaustive check excludes generated transitions, nested aliases,
classes, proxies, asynchronous work, external services, Svelte reactivity
and DOM behavior.

.. _typescript-contract-impact:

Recheck consumers of a TypeScript contract
-------------------------------------------

Changing P's required evidence can break a handoff even when no source
file changed. A imports P through a barrel. B declares P as a read.
C imports A, B and E. D imports C, and E's test imports D. This gives
two paths to C and a cycle. U has no path to P. Import edges identify
possible consumers. They do not establish that a function was called.

Use a trusted MAID Runner checkout on Linux x64 or arm64 GNU with procfs,
Git and Node 22.12+ on the 22 line, 24 or 26. Run the following from its root.
The example uses this checkout's exact npm lock and installed packages.
Install them in a disposable checkout because npm ci replaces node_modules.

.. code-block:: bash

   uv sync --group dev --extra typescript
   source .venv/bin/activate
   npm ci

Run the following Python block in that environment, with the checkout
as the current directory. It creates one temporary Git repository and runs
local Vitest offline. The example assumes review of the seven tiny identity
functions and their tests, followed by approval of the evidence requirement
for P alone. Each lock captures a real failure before the function is
corrected. The local commit records a deliberately broken E for comparison.

.. code-block:: python

   import json
   import os
   import shutil
   import subprocess
   import tempfile
   from pathlib import Path

   checkout = Path.cwd()
   os.environ["npm_config_offline"] = "true"

   with tempfile.TemporaryDirectory() as scratch:
       root = Path(scratch) / "project"
       root.mkdir()

       def run(*args, code=0):
           process = subprocess.run(args, cwd=root, text=True, capture_output=True)
           if process.returncode != code:
               raise RuntimeError((args, process.stdout, process.stderr))
           return process.stdout

       def save(name, value):
           path = root / name
           path.parent.mkdir(parents=True, exist_ok=True)
           path.write_text(value if isinstance(value, str) else json.dumps(value))

       def commit():
           run("git", "add", ".")
           run("git", "-c", "user.name=Example", "-c", "user.email=dev@example.org",
               "commit", "-qm", "Example comparison point")

       run("git", "init", "-q")
       save(".gitignore", "node_modules/\n.maid/\n")
       shutil.copytree(checkout / "node_modules", root / "node_modules",
                       symlinks=True, ignore=shutil.ignore_patterns(".vite", ".cache"))
       deps = {"typescript": "5.9.3", "vitest": "4.1.7"}
       package = dict(name="fixture", private=True, type="module", devDependencies=deps)
       save("package.json", package)
       lock = json.loads((checkout / "package-lock.json").read_text())
       lock["name"] = "fixture"
       lock["packages"][""] = dict(name="fixture", devDependencies=deps)
       save("package-lock.json", lock)
       save("tsconfig.json", dict(compilerOptions=dict(
           target="ES2022", module="NodeNext", moduleResolution="NodeNext",
           strict=True, noEmit=True, types=[]), include=["**/*.ts"]))

       def owner(n):
           return f"manifests/{n}.manifest.yaml"

       def source(n, expression, imports=""):
           save(f"src/{n}.ts", imports + f"""
           export function {n}(x: number): number {{return {expression};}}
           """)

       def approve(n, *operation):
           source(n, "x+1")
           run("maid", "plan", *operation, owner(n))
           evidence = json.loads((root / f".maid/plan-locks/{n}.lock.json").read_text())
           assert evidence["red_evidence"]["red"]
           source(n, "x")

       save("src/bridge.ts", "export {p} from './p.js'")
       for n in "pabcdeu":
           test = f"tests/{n}.test.ts"
           imports = "import {d} from '../src/d.js';" if n == "e" else ""
           extra = "expect(d(1)).toBe(1);" if n == "e" else ""
           save(test, f"""
           import {{test,expect}} from 'vitest';
           import {{{n}}} from '../src/{n}.js';
           {imports}
           test('{n}',()=>{{expect({n}(1)).toBe(1);{extra}}});
           """)
           read = [test] + {"p": ["src/bridge.ts"], "b": ["src/p.ts"]}.get(n, [])
           fn = dict(kind="function", name=n, returns="number",
                     args=[dict(name="x", type="number")])
           create = [dict(path=f"src/{n}.ts", artifacts=[fn])]
           save(owner(n), dict(schema="2", type="feature", goal=f"Check {n}",
                files=dict(create=create, read=read), validate=[f"npx vitest run {test}"]))
           approve(n, "lock")

       source("a", "p(x)", "import {p} from './bridge.js';")
       source("c", "b(a(x))", "import {a} from './a.js'; import {b} from './b.js'; import './e.js';")
       source("d", "c(x)", "import {c} from './c.js';")
       source("e", "x+1")  # Pre-existing failing consumer
       commit()

       import yaml
       provider = yaml.safe_load((root / owner("p")).read_text())
       provider["verification"] = dict(require=["behavioral"])
       save(owner("p"), provider)
       approve("p", "revise", "--reason", "Require behavioral evidence")
       assert run("git", "diff", "--name-only").strip() == owner("p")

       def assess():
           return json.loads(run("maid", "assess", "--since", "HEAD", "--json"))

       assessment = assess()
       impact = assessment["contract_impact"]
       six = sorted(owner(n) for n in "pabcde")
       assert impact["owners"] == six and not impact["full_scope"]
       print(six, assessment["verify_command"])
       handoff = ["maid", "verify", "--profile", "handoff",
                  "--file-tracking-scope", "task", "--since", "HEAD"]
       for command in (assessment["verify_argv"], handoff):
           result = json.loads(run(*command, "--json", code=1))
           assert "tests" in str(result["findings"]) and "plan_lock" in str(result["passed_stages"])
       print("blocked E")

       source("e", "x")  # Separate authorization for the repair
       report = Path(scratch) / "saved.json"
       report.write_text(run(*handoff, "--summary", "--obligations", owner("p"), "--json"))
       inspect = ["maid", "obligations", owner("p"), "--report", str(report), "--json"]
       assert json.loads(run(*inspect))["obligations"]["inspection"] == "historical-unverified"
       print("repaired")

       source("a", "x")  # Separately authorized removal of A's import
       run(*inspect, code=2)
       result = json.loads(run(*handoff, "--json"))
       assert result["contract_impact"]["owners"] == six
       assert any("baseline" in r["snapshots"] and "src/a.ts" in r["nodes"]
                  for r in result["contract_impact"]["reasons"])
       print("historical edge")

       deps["typescript"] = "^5.9.3"  # Remove exact tool identity
       save("package.json", package)
       result = json.loads(run(*handoff, "--json"))
       fallback = result["contract_impact"]
       assert fallback["full_scope"] and owner("u") in fallback["owners"]
       print("full scope", fallback["widening_reasons"])

.. end-impact-example

Expect six candidates, followed by ``blocked E``, ``repaired``,
``historical edge`` and ``full scope``. The explicit handoff uses
``maid verify --profile handoff --file-tracking-scope task --since HEAD``
because the barrel is read-only. Assessment prints its own complete
command, which can request the deep profile. MAID selects each reachable
validation once and may batch compatible Vitest commands. A shared
command still needs evidence for each required owner.

The separate edits to E and A require their own write authority.
Rechecking consumers never grants it. Removing A's import retains the
previous dependency until the comparison baseline moves. Unpinning the
compiler widens the check to include U. A historical report can explain
an earlier selection, but only a fresh verification can establish a
current verdict. These imports extend dependency analysis only. The
bounded TypeScript execution profile still requires a supported leaf
target.

.. _sveltekit-pricing:

Check a SvelteKit price
-----------------------

The checkout fixture charges members 10 less when the subtotal is at
least 100. Its three ordinary tests miss the exact boundary for members.
A separate Kit defect adds one at that boundary even when the leaf is
correct. Both the leaf verdict and the real application verdict are
required. The example asserts the expected failures to demonstrate them.

Use a trusted, disposable MAID Runner checkout on Linux x64 GNU with
procfs, Git, Node 26 and npm. From the checkout root install the development
tools once. The second npm install has its own lock for Svelte 5.63.0,
Kit 2.70.4, vite-plugin-svelte 7.4.0, adapter-static 3.0.11, Vite 8.4.5,
TypeScript 5.9.3 and Vitest 4.1.7. Python-only projects can omit these tools.

.. code-block:: bash

   uv sync --group dev --extra typescript --extra svelte
   source .venv/bin/activate
   npm ci
   npm ci --prefix tests/fixtures/sveltekit-pricing

Run the Python block from this same directory with the environment
active. It uses the checkout factories, local offline tools and two
temporary verification roots. Review the synthetic contracts, test pins
and commands before running them. The script assumes separate approval
for the initial red locks, the provider requirement edit and both repairs.
It commits only a temporary example baseline. The non-Git standalone
package uses repository file tracking and has no changed-scope baseline.

The leaf lock pins ``tests/pricing.test.ts`` within the standalone root.
The provider lock pins ``src/lib/tests/pricing.test.ts`` in the app.
The approval helper temporarily returns -1 so the ordinary assertions
fail against a real defect. The lock records this red evidence along
with the approved test hashes. The helper then restores the source.
The consumer pins ``tests/kit.test.ts``. The baseline helper already
charges 91 instead of 90, so the real comparison provides its red
evidence without introducing another defect. Only the provider plan
is revised for the later behavioral requirement.

.. code-block:: python

   import json
   import os
   import shutil
   import subprocess
   import tempfile
   from pathlib import Path

   import yaml
   from tools.sveltekit_pricing import (
       pricing_leaf_project, sveltekit_pricing_project, sveltekit_impact_manifests,
   )

   checkout = Path.cwd()
   kit = checkout / "tests/fixtures/sveltekit-pricing"
   if (not all(shutil.which(c) for c in ("git", "node", "npx", "maid"))
           or not (kit / "node_modules/@sveltejs/kit").is_dir()
           or not (checkout / "node_modules/typescript").is_dir()):
       raise SystemExit("Missing tools. Complete the checkout and Kit setup first.")
   os.environ["npm_config_offline"] = "true"

   def run(root, *args, expected=0):
       result = subprocess.run(args, cwd=root, text=True, capture_output=True, timeout=120)
       if result.returncode != expected:
           raise RuntimeError((args, result.returncode, result.stderr[-1000:], result.stdout[-1000:]))
       return result.stdout

   def write(root, tree):
       for name, text in tree.items():
           path = root / name
           path.parent.mkdir(parents=True, exist_ok=True)
           path.write_text(text)

   def provision(source, target):
       shutil.copytree(source / "node_modules", target / "node_modules",
                       symlinks=True, ignore=shutil.ignore_patterns(".vite", ".vite-temp"))

   def approve(root, plan, target, broken, revise=False):
       original = target.read_bytes()
       target.write_text(broken)
       try:
           action = ["revise", plan, "--reason", "Require behavioral evidence"] if revise else ["lock", plan]
           run(root, "maid", "plan", *action)
       finally:
           target.write_bytes(original)

   with tempfile.TemporaryDirectory() as tmp:
       app = Path(tmp) / "shop"
       leaf = Path(tmp) / "standalone/src/lib"
       provider = "manifests/provider.manifest.yaml"
       consumer = "manifests/consumer.manifest.yaml"
       price = app / "src/lib/pricing.ts"
       helper = app / "src/lib/server/discount.ts"
       broken = "export function price(subtotal:number, member:boolean):number {return -1;}"
       write(app, sveltekit_pricing_project("divergent"))
       write(app, sveltekit_impact_manifests())
       provision(kit, app)

       # Stage only the five approved inputs, keeping server wiring outside the leaf.
       names = pricing_leaf_project("correct").keys()
       write(leaf, {n: (app / "src/lib" / n).read_text() for n in names})
       provision(checkout, leaf)
       approve(leaf, "manifests/pricing.manifest.yaml", leaf / "pricing.ts", broken)
       def check_leaf(violations):
           report = json.loads(run(leaf, "maid", "verify", "--no-changed-scope",
               "--require-plan-lock", "--require-red-evidence", "--json", expected=violations))
           evidence = report["semantic_checks"][0]["evidence"]
           assert (evidence["checked"], evidence["violating"]) == (302, violations)
           print("Leaf checked 302, violations", violations)

       (leaf / "pricing.ts").write_text(pricing_leaf_project("exclusive")["pricing.ts"])
       check_leaf(1)
       (leaf / "pricing.ts").write_bytes(price.read_bytes())
       check_leaf(0)

       run(app, "git", "init", "-q")
       approve(app, provider, price, broken)
       approve(app, consumer, helper, helper.read_text())  # This baseline already fails.
       run(app, "git", "add", ".")
       run(app, "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
           "commit", "-qm", "Record the Kit-only defect")
       plan = yaml.safe_load((app / provider).read_text())
       plan["verification"] = {"require": ["behavioral"]}
       write(app, {provider: yaml.safe_dump(plan)})
       approve(app, provider, price, broken, revise=True)
       assert run(app, "git", "diff", "--name-only").strip() == provider
       assessment = json.loads(run(app, "maid", "assess", "--since", "HEAD", "--json"))
       impact = assessment["contract_impact"]
       assert impact["full_scope"] and set(impact["owners"]) == {provider, consumer}
       print(impact["widening_reasons"], assessment["verify_command"])

       def check_app(expected):
           for n in names:
               assert (leaf / n).read_bytes() == (app / "src/lib" / n).read_bytes()
           result = json.loads(run(app, *assessment["verify_argv"], "--json", expected=expected))
           if expected:
               assert any(row["name"] == "tests" for row in result["findings"]["blocking"])
           else:
               assert result["success"]
           for n in names:
               assert (leaf / n).read_bytes() == (app / "src/lib" / n).read_bytes()
           print("Kit exit", expected)

       check_app(1)
       helper.write_text(sveltekit_pricing_project("correct")["src/lib/server/discount.ts"])
       check_leaf(0)
       check_app(0)

.. end-pricing-program

Expect leaf violation counts of 1 and 0. The initial application handoff
exits 1 in the tests stage. After repairing the server helper the leaf
again reports zero violations and the app exits 0. The Kit graph widens
with ``incomplete-dependency-graph`` because the current
profile cannot model the framework build. This rechecks the consumer
without changing ownership or test pins. The command can be reused for
the same baseline, but a cached success or historical report cannot
authorize a later run.

The Kit lane compares the actual prerender to local compiler output and
an independent price rule for all 302 inputs. A matching table provides
no general evidence about component lifecycle or browser interactions.

.. end-sveltekit-pricing

.. _maximum-repair-parity:

Compare maximum repairs in Python and TypeScript
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run this block with ``uv run python`` at the trusted checkout root after
``uv sync --group dev`` and ``npm ci`` with the TypeScript parser, Node and
local TypeScript tools available. It uses the preceding examples as fixtures.
The deliberate constant result establishes failing ordinary tests before
each local approval. Only the synthetic third plan allows case disclosure.
Keep packets, raw reports and ordinary logs private. Python observations
can contain values even when the packet withholds them.

Both languages should print 65,536 checked on each semantic run, with
256, 256, 255 and finally 0 failing pairs. The lower-a, lower-b and
member counts of 256, 255 and 255 overlap. One input can fail several
rules. The first two semantic runs differ only in disclosure policy. Replay after the first repair checks only the selected case.
Rerun the entire block to repeat the experiment in fresh directories.

.. code-block:: python

   import json, os, shutil, subprocess, tempfile
   from pathlib import Path
   import yaml
   from tools.semantic_parity import python_parity_project, typescript_parity_project

   def compare(base, lang, factory):
       root = base / lang
       ts = lang == "ts"
       packet = base / (lang + ".packet")
       files = factory("maximum")
       if not ts:
           files["test_calc.py"] += (
               "\ndef test_four_orders():\n"
               "    assert maximum(5, 10) == 10\n"
               "    assert maximum(10, 5) == 10\n"
               "    assert maximum(-5, -10) == -5\n"
               "    assert maximum(3, 3) == 3\n"
           )
       for name, text in files.items():
           path = root / name
           path.parent.mkdir(parents=True, exist_ok=True)
           path.write_text(text)
       if ts:
           shutil.copytree("node_modules", root / "node_modules", symlinks=True,
                           ignore=shutil.ignore_patterns(".vite*", ".cache"))
       source = root / ("src/math.ts" if ts else "calc.py")
       original = source.read_text()
       faulty = "a !== 42 ? Math.max(a, b) : 0" if ts else "0 if a == 42 else max(a, b)"
       name = "manifests/math.manifest.yaml"
       plan = yaml.safe_load(files[name])
       art = plan["files"]["create"][0]["artifacts"][0]
       contract = art.pop("contract")
       contract.pop("counterexample_inputs", None)

       def run(expected, *args):
           process = subprocess.run(["maid", *args], cwd=root, timeout=90,
                                    env=dict(os.environ, npm_config_offline="true"),
                                    capture_output=True)
           if process.returncode != expected:
               raise RuntimeError((lang, args[0], process.returncode))
           if "--json" in args:
               return json.loads(process.stdout)

       gate = ["verify", "--no-changed-scope", "--require-plan-lock",
               "--require-red-evidence", "--packet", str(packet), "--json"]

       def approve(*args):
           (root / name).write_text(yaml.safe_dump(plan, sort_keys=False))
           source.write_text(original.replace(faulty, "-1"))
           run(0, "plan", *args)
           source.write_text(original)

       def check(count):
           report = run(int(count != 0), *gate)
           e = report["semantic_checks"][0]["evidence"]
           assert e["checked"] == e["eligible"] == 65536 and e["violating"] == count
           print(lang, e["checked"], count)

       approve("lock", name)
       ordinary = run(0, *gate)
       assert ordinary["success"]
       art["contract"] = contract
       approve("revise", name, "--reason", "Check both bounds and membership")
       check(256)
       private = json.loads(packet.read_text()).get("counterexamples", {})
       assert all(r["witness"] is None for r in private.get("records", []))
       contract["counterexample_inputs"] = True
       approve("revise", name, "--reason", "Approve synthetic case disclosure")
       check(256)
       records = json.loads(packet.read_text())["counterexamples"]["records"]
       [case] = [r for r in records if r["property_id"] == "lower-a"
                 and r["role"] == "original"]
       replay = ["replay", case["counterexample_id"], "--packet", str(packet), "--json"]
       observation = run(1, *replay)
       assert observation["status"] == "reproduced"
       partial = ("a !== 42 || b === 0 ? Math.max(a, b) : 0" if ts
                  else "0 if a == 42 and b != 0 else max(a, b)")
       source.write_text(original.replace(faulty, partial))
       observation = run(0, *replay)
       assert observation["status"] == "satisfied"
       check(255)
       source.write_text(original.replace(faulty, "Math.max(a, b)" if ts else "max(a, b)"))
       check(0)
       stale = run(2, *replay)
       assert "error" in stale

   with tempfile.TemporaryDirectory() as d:
       compare(Path(d), "py", python_parity_project)
       compare(Path(d), "ts", typescript_parity_project)

.. end-maximum-parity

.. _checkout-discount:

Check a member discount at the threshold
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the same provisioned checkout run this block with ``uv run python``.
The ordinary examples cover a member on either side and a guest at 100.
The independent Node grid identifies the missed member at 100. The private
MAID result supplies counts only. Subtract the discount from the subtotal
to get the payable price in :ref:`sveltekit-pricing`. The standalone
approval covers the leaf alone. The Kit build also checks the application
helper, which can diverge even with a passing leaf. Neither a component
nor a rune module is an eligible replacement. These checks make no DOM,
lifecycle or general rendering claim.

Repeat the `withdrawal exercise <#verify-a-typescript-withdrawal>`_
to test state separately. Of 40 candidates, 28 are excluded and 12 are
checked. A successful return can still break ``owner-fixed`` in 6 cases.
Replay after one repair leaves 5 failures in full verification. The full
repair clears them. State shape has its own checks.

.. code-block:: python

   import json, os, shutil, subprocess, tempfile
   from pathlib import Path
   from tools.semantic_parity import discount_project

   def demonstrate(base):
       root = base / "checkout"
       packet = base / "discount.packet"
       files = discount_project("exclusive")
       for name, text in files.items():
           path = root / name
           path.parent.mkdir(parents=True, exist_ok=True)
           path.write_text(text)
       shutil.copytree("node_modules", root / "node_modules", symlinks=True,
                       ignore=shutil.ignore_patterns(".vite*", ".cache"))
       source = root / "discount.ts"
       source.write_text(files["discount.ts"].replace("? 10", "? 9"))
       env = dict(os.environ, npm_config_offline="true")
       subprocess.run(["maid", "plan", "lock", "manifests/discount.manifest.yaml"],
                      env=env, cwd=root, check=True, capture_output=True, timeout=60)
       grids = []
       for scenario, count in [("exclusive", 1), ("correct", 0)]:
           source.write_text(discount_project(scenario)["discount.ts"])
           run = subprocess.run(["maid", "verify", "--no-changed-scope",
                                 "--require-plan-lock", "--require-red-evidence",
                                 "--packet", str(packet), "--json"],
                                env=env, cwd=root, capture_output=True, timeout=90)
           assert run.returncode == count
           evidence = json.loads(run.stdout)["semantic_checks"][0]["evidence"]
           assert evidence["checked"] == 302 and evidence["violating"] == count
           with tempfile.TemporaryDirectory() as output:
               subprocess.run(["node", "node_modules/typescript/bin/tsc", "--outDir", output],
                              cwd=root, check=True, timeout=30)
               shutil.copyfile(root / "package.json", Path(output) / "package.json")
               grid = json.loads(subprocess.check_output(
                   ["node", "--input-type=module", "-e", """
                   import {discount} from './discount.js';
                   const rows = [];
                   for (let n=0; n<=150; ++n)
                     for (const m of [false,true]) rows.push([n,m,discount(n,m)]);
                   console.log(JSON.stringify(rows));
                   """], cwd=output, timeout=10))
           missed = [(n,m) for n,m,v in grid if v != (10 if m and n >= 100 else 0)]
           assert missed == ([(100, True)] if count else [])
           grids.append(grid)
           print(scenario, evidence["checked"], count)
       return grids

   if __name__ == "__main__":
       with tempfile.TemporaryDirectory() as tmp:
           demonstrate(Path(tmp))

.. end-checkout-discount
