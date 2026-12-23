# Semantic verification

Start with the [runnable examples](reference/examples.rst) for a maximum function, a payment gateway and a bank withdrawal. Use a version of MAID whose `maid schema --version 2` includes `contract`. The Python examples use pytest. The TypeScript example uses Node and Vitest. Semantic workers need Linux with procfs.

Run verification and replay only in trusted projects. The worker runs project code with your permissions, including imports and package initializers. Its time and output limits provide no sandbox. Use synthetic fixtures. Treat saved reports and failure packets as sensitive local data.

## Inspect the evidence

In the maximum example, run these commands from the project root.

```sh
maid obligations manifests/math.manifest.yaml
maid verify --summary --obligations manifests/math.manifest.yaml --json > ../summary.json
maid obligations manifests/math.manifest.yaml --report ../summary.json
```

The first command lists obligations without running the target. The second runs verification and selects the manifest's evidence for display. The verdict still covers the whole run. The last command checks a trusted local report without rerunning the target. Store reports outside the project so the output file does not invalidate the project snapshot.

At the manifest level, `verification: {require: [runtime]}` requires runtime evidence for production callables. Add `verification: {require: [knockout]}` on one artifact to require detection of its removal as well. Requirements combine with the profile. Supported kinds are structural, behavioral, runtime, knockout and property. Missing or inconclusive required evidence blocks success.

Declare external assumptions at the manifest root and link affected artifacts with `assumption_ids: [gateway]`.

```yaml
assumptions:
  - id: gateway
    dependency: Fake bank
    guarantee: A successful response means settlement
    evidence: mocked
```

The test observes the fake response. Actual settlement remains an assumption.

## Check a pure function

Add this artifact under the Python file's `artifacts` list. A contract automatically requires property evidence. Use a direct synchronous function and imports that resolve from the project root.

```yaml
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
```

The default exhaustive strategy checks all 65,536 pairs. A defect that returns `max(a, b) + 1` whenever `a == 42` violates membership on 256 pairs. The result covers only the declared bounds.

For sampled evidence install the optional backend with `uv sync --extra generated` in a checkout and add these fields inside the scalar contract before locking it.

```yaml
strategy: generated
generation: {seed: 42, examples: 100, max_attempts: 1000, shrink_steps: 50}
```

Only distinct eligible inputs count toward the sample. A successful sample can miss a defect. Exhausting the attempt budget is inconclusive.

## Check a state transition

For `withdraw(account: dict, amount: int) -> bool`, use this contract on the function artifact. Each eligible invocation receives a fresh dictionary. The debit rule compares the final balance with its initial value and the preservation rule checks that the owner stays the same.

```yaml
contract:
  mode: transition
  state:
    parameter: account
    shape: dict
    fields:
      - {name: balance, type: int, min: 0, max: 3}
      - {name: owner, type: int, min: 7, max: 8}
  domains: {amount: {min: 0, max: 4}}
  requires: ["amount > 0 and amount <= account.balance"]
  ensures:
    - {id: accepted, expression: "result == True"}
    - {id: debit, expression: "account.balance == old(account.balance) - amount"}
  preserves:
    - {id: owner-fixed, path: account.owner}
```

Transitions use exhaustive enumeration of a single step. See the [withdrawal example](reference/examples.rst#one-withdrawal-per-fixture) for the implementation, test and replay.

## Replay a failure

For non-sensitive data, set `counterexample_inputs: true` inside the contract before plan approval and locking. Follow the [worked repair](reference/examples.rst) to capture red evidence. Run the following in that fixture.

```sh
maid verify --no-changed-scope --require-plan-lock --require-red-evidence --packet --json
```

Choose a record with a witness for the intended manifest and property from `counterexamples.records` in `.maid/last-failure-packet.json`. Set `CASE_ID` to its `counterexample_id` and run `maid replay "$CASE_ID" --json`. Repeat after the repair, then rerun the original verification command. A single passing witness can leave 255 other failing pairs. Changes to the contract or test pins require renewed planning and evidence.

## Recheck consumers

Run `maid assess --since HEAD` for uncommitted changes or `maid assess --base-ref main` to compare with the merge base. Run the recommended verification command. A provider contract change can require unchanged consumer tests. Inspect `contract_impact.owners` and `contract_impact.reasons` in JSON for candidates and paths from both snapshots. Import and ownership links identify possible dependencies. Incomplete history or ambiguous resolution can expand checks to all active owners. Expanded verification leaves write permissions unchanged.

## Check a TypeScript function

[Repair a TypeScript maximum](reference/examples.rst#repair-a-typescript-maximum)
walks through a local NodeNext project, approval and a complete recheck.
Use a trusted synchronous named export in a single import-free ESM TypeScript
file. The example uses Linux with procfs, Node 26, local TypeScript 5.9.3
and Vitest 4.1.7. Install MAID's Python `typescript` extra for structural
checks and the optional `generated` extra for seeded Hypothesis samples.
In a checkout use `uv sync --extra typescript --extra generated`.
Python-only checks need no Node installation.

Bound `number` inputs to safe integers. Numeric inputs and results must be
exact integers from −9007199254740991 to 9007199254740991. Negative zero,
fractions, infinities and NaN are unavailable as evidence. Use `boolean`
for true and false. The shared property evaluator checks bounded integer
operations. It cannot certify intermediate JavaScript arithmetic or
floating-point behavior. This profile covers scalar functions. It provides
no Svelte execution, state transition, runtime coverage or knockout evidence.

Exhaustive verification visits every eligible tuple. Generated verification
uses a bounded sample and records the generator version, seed and budgets.
A passing sample can miss a defect. To capture a failure, approve
`counterexample_inputs: true` in the contract and request an explicit local
packet. Keep the raw inputs and results private. The report carries counts.
Version 9 generated reports can be inspected without executing the target.
Preserve the environment and store reports and packets outside the project.
A changed compiler, worker, configuration or dependency can invalidate them.

## Verify a TypeScript object transition

[Verify a TypeScript withdrawal](reference/examples.rst#verify-a-typescript-withdrawal)
uses the same TypeScript tooling with one private, flat type alias and
one synchronous named export. Use `mode: transition`, `shape: object` and
an argument whose type names that alias. Declare required mutable fields
in source order. Integers use `number` with explicit safe initial bounds.
A `boolean` field needs no bounds. The combined product of fields and
other parameters must fit 65,536 cases before filtering.

Preconditions use the initial record. In postconditions use
`old(account.balance)` for its original value and `account.balance` for
the final value. Each eligible invocation receives a fresh object.
MAID inspects own data descriptors on that same reference without calling
getters. Missing fields, additional keys, invalid descriptors and prototype
changes can fail `state-shape`. A bad result fails `return-shape`.
Independently evaluable rules keep their own verdicts.

Version 10 obligations reports contain counts and declared field labels.
Inspection checks consistency and local inputs. It cannot establish an
execution occurred. Keep snapshots private unless disclosure has been
approved for synthetic local data. This profile covers one final state
per invocation. It excludes classes, proxies, nested records, async work,
transaction histories and generated transition sampling.

## Recheck TypeScript consumers

The [contract impact example](reference/examples.rst#typescript-contract-impact)
changes only a provider's behavioral requirement. MAID compares the pinned
Git tree with the working tree, follows dependencies in both directions
across continuing files, and adds reachable owners to the ordinary task.
A test import, re-export or declared read can make an owner a candidate.
An import alone does not prove that a call ran. An acceptance dependency
can select a consumer, but verification runs its declared validation stream.
Existing write scope and plan locks still apply.

Precise selection currently requires the supported Linux x64 GNU toolchain,
a local TypeScript 5.9.3 and Vitest 4.1.7 installation matching the pinned
npm v3 lock and runner dependencies, and compatible static ESM projects.
Mixed histories, executable configuration, unresolved imports and unsupported
workspaces widen selection to all active owners or block verification when
the inventory cannot be established. The graph does not enable multi-file
semantic execution, Svelte reactivity, runtime coverage or knockout evidence.

A precise TypeScript graph uses version 11 of the obligations report, even
for a behavioral requirement alone. Inspection recomputes the selection from
local inputs and the recorded edges without running Node. The label
`historical-unverified` means the report cannot establish that all edges
were recorded or that a run occurred. Run live verification for a handoff.
Successful compiler results can be reused for a final check within one run
after checking both snapshots, their configuration, owners and installed
tools again. The next invocation resolves independently.

## Svelte and SvelteKit boundaries

[Check a SvelteKit price](reference/examples.rst#sveltekit-pricing)
runs a standalone contract and a separate application build. Both must pass.
An import or a structural reference alone establishes neither result.

| Target | MAID evidence available | What the pricing app runs | Boundary |
| --- | --- | --- | --- |
| Ordinary TypeScript, e.g. `pricing.ts` | Eligible for the ordinary NodeNext leaf profile | A local compiler build and a Kit build | A Kit config alone does not establish equivalent execution. |
| Shared helper in `src/lib` | The same profile for a self-contained named export | The server bundle uses the real pricing export | Resolve to a physical path first. An unresolved `$lib` alias is not a target. |
| Server-only utility in `src/lib/server` or `price.server.ts` | An import-free utility can qualify on its own | The prerender calls discount through the server helper | An SSR request, server globals, secrets or an injected context require separate evidence. |
| Kit routes, hooks and remote entry points | Structural checks and application tests | The page server load runs at build time. No hooks are tested. | Conventional `src/routes/+page.server.ts`, `src/hooks.server/index.ts`, and `src/**/*.remote.ts` are outside leaf execution. |
| Svelte 5 rune module `cart.svelte.ts` | Structural and behavioral references | No rune module | The compound suffix excludes the module even without runes. |
| Component module script | Module exports can be collected from `.svelte` | No component module script | Extracting TypeScript loses the component runtime. |
| Component instance script | Instance declarations and supported `$props()` bindings | The price page projects its server data during prerender | Instance creation and lifecycle are unverified by extraction. |
| Reactive behavior and DOM interaction | A separate application or browser test can exercise them | Only static HTML observations | The price example checks selected prerendered values only. |
| `.svelte.js` and ordinary JavaScript | Existing structural and test checks where available | No JavaScript target | Neither is a TypeScript property target. |

For example, a `Card.svelte` instance script can declare
`let { title }: { title: string } = $props()`. The structural check
can find `Card.title`, and a test importing `Card` from `./Card.svelte`
and asserting on the component and the title can satisfy behavioral
reference checks. Both can pass even though attaching a semantic
property to the component is unsupported. Neither check determines
what a user sees when the title changes.

An invalid declaration fails at the contract field. Examples include
`.svelte-kit/generated/pricing.ts`, `$types.ts` and `virtual:pricing.ts`.
A physical `.ts` declaration can still be ineligible at execution because
it imports `$app/server` or uses a framework global. Required evidence
then remains unmet. TypeScript runtime coverage and knockout requirements
remain independently blocking when unsupported.

A test importing `./price.svelte` cannot stand in for one importing its
plain `price.ts` sibling. MAID keeps extensionless module names but checks
the actual source when they collide. An unresolved collision can yield
E200. Incomplete dependency graphs widen verification to all active owners
or block it. Widening never adds write authority.

Future rune execution would require suitable TypeScript preprocessing,
the official [Svelte compiler](https://svelte.dev/docs/svelte/svelte-compiler)
and `compileModule` with the relevant runtime. Components need preprocessing
where applicable, `compile`, a server or client environment and lifecycle
tests. Rendering, hydration, reactivity and interactions need independent
evidence, including browser tests for client behavior. See the Kit docs on
[routing](https://svelte.dev/docs/kit/routing),
[server-only modules](https://svelte.dev/docs/kit/server-only-modules) and
[prerendering](https://svelte.dev/docs/kit/page-options#prerender).
