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
