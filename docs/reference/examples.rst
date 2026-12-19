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
