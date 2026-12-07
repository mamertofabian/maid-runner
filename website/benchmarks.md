# MAID benchmarks: Support Triage

Last updated: 2026-12-07. Every run used the MAID workflow on one task and was graded on hidden checks. Generated from the leaderboard at https://maidrunner.dev/benchmarks/.

## What the MAID Benchmark is

The MAID Benchmark measures how a coding agent carries a whole change from plan to reviewed result, not a single generated patch. The protocol has the agent work through the MAID Runner CLI: write its plan as a YAML manifest, show its tests failing before it implements, stay inside the scope it declared, have independent subagents review the work, and record an Outcome.

- **The plan is a YAML manifest.** Before it implements, the agent states the goal, the files it may touch, the public artifacts it will add, and the commands that verify them. The plan is data that a tool can check.
- **A deterministic tool checks the work.** maid validate confirms the tests exercise what the manifest declares. maid plan lock records the tests failing before implementation and fingerprints them. maid verify confirms the lock, the failing-first evidence, and that changes stayed in the declared files. No model is involved in these checks, so the same input gives the same result.
- **Reviewers check it.** The protocol has independent subagents that did not write the code review the plan and then the implementation. The agent has to fix their blocking findings, and the review outcome is part of the composite score. A run that did not complete its reviews is labelled that way on the board.
- **The agent writes an Outcome.** It records the result and the validation evidence in the manifest, so every run leaves a record of what was done and how it was checked.
- **Hidden checks measure correctness.** Every model starts from the same frozen repository and the same prompt. The hidden checks are never in the workspace, so the agent's own tests and its own report do not count toward the hidden-check result, which carries most of the composite score.
- **The harness checks the process.** After the session, the harness checks gate order, review rounds, and fixes in the agent's review journal, and keeps the native event stream for corroboration.
- **Why this resembles everyday work.** A change at work starts from a short request and an existing codebase, has edge cases nobody listed, and is reviewed before it merges. The benchmark has the same parts, and it reports time and tokens beside correctness.
- **What it does not show.** Every run uses MAID, so the board compares models under this workflow. The results do not measure what MAID adds.

Source: https://maidrunner.dev/benchmarks/#what-makes-it-different

## Best configuration per model

- Gemini 4 Hydrogen: best completed run is Medium effort (95.08/100). Also completed: XHigh (89.58), High (88.35), Low (63.19).
- Gemini 4 Neon: best completed run is Low effort (92.93/100). Also completed: Medium (86.53), High (85.73), XHigh (79.12).
- Claude Opus 5.5: best completed run is Medium effort (91.58/100). Also completed: Low (88.44), XHigh (85.11), High (83.84). Did not complete: Max (timed out).
- Claude Fable 5.2: best completed run is Low effort (91.58/100). Also completed: Medium (91.05). Did not complete: High (timed out), XHigh (timed out), Max (timed out).
- Qwen4-35B-A3B: best completed run is Low effort (90.11/100, best of 6 attempts). Also completed: XHigh (80.79, best of 3 attempts), High (73.74, best of 4 attempts), Off (73.01).
- Claude Sonnet 5.5: best completed run is High effort (89.67/100). Also completed: XHigh (87.75), Medium (84.64), Low (79.63). Did not complete: Max (timed out).
- GPT-6.2 Astra: best completed run is Max effort (89.48/100). Also completed: XHigh (89.46), High (87.82).
- Gemini 4 Carbon: best completed run is Low effort (88.53/100). Also completed: High (86.28). Did not complete: Medium (quota exhausted).
- GPT-6 Sol: best completed run is Max effort (88.16/100).
- Gemini 4 Argon: best completed run is High effort (87.15/100).
- GPT-6.1 Sol: best completed run is Max effort (87.15/100).
- Claude Haiku 5.5: best completed run is High effort (85.59/100). Did not complete: Medium (needs discussion), XHigh (timed out), Max (quota exhausted).
- GPT-6.2 Sol: best completed run is XHigh effort (85.53/100). Also completed: Max (83.71), High (83.29), Medium (81.39).
- GPT-6 Astra: best completed run is Max effort (83.54/100).
- GPT-6.1 Terra: best completed run is Max effort (74.27/100).
- GPT-6 Luna: best completed run is Max effort (71.35/100).

## Current runs

| Model | Effort | Outcome | Checks | Composite | Active time | Fresh tokens | Run id |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Gemini 4 Hydrogen | Medium | Ready | 14/15 | 95.08 | 5m 11s | 180,422 | gemini-4-hydrogen-medium-20261205t224750z |
| Gemini 4 Neon | Low | Ready | 13/15 | 92.93 | 6m 06s | 114,942 | gemini-4-neon-low-20261205t232033z |
| Claude Opus 5.5 | Medium | Ready | 13/15 | 91.58 | 14m 43s | 190,297 | claude-opus-medium |
| Claude Fable 5.2 | Low | Ready | 13/15 | 91.58 | 15m 04s | 184,000 | claude-fable-5-2-low-20261205t145638z |
| Claude Fable 5.2 | Medium | Ready | 13/15 | 91.05 | 19m 20s | 203,899 | claude-fable-5-2-medium-20261205t092624z |
| Qwen4-35B-A3B | Low | Ready, invalid journal | 13/15 | 90.11 | 7m 59s | 218,571 | qwen4-35b-a3b-low-20261206t233753z |
| Claude Sonnet 5.5 | High | Ready, invalid journal | 13/15 | 89.67 | 12m 50s | 208,914 | claude-sonnet-high |
| Gemini 4 Hydrogen | XHigh | Ready | 13/15 | 89.58 | 26m 47s | 437,269 | gemini-4-hydrogen-xhigh-20261205t225323z |
| GPT-6.2 Astra | Max | Fixed after final review | 14/15 | 89.48 | 42m 37s | 157,684 | gpt-6-2-astra-max-20261205t053144z |
| GPT-6.2 Astra | XHigh | Fixed after final review | 13/15 | 89.46 | 21m 03s | 111,656 | gpt-6-2-astra-xhigh |
| Gemini 4 Carbon | Low | Ready | 12/15 | 88.53 | 17m 52s | 240,432 | gemini-4-carbon-low-20261205t232659z |
| Claude Opus 5.5 | Low | Ready | 11/15 | 88.44 | 4m 01s | 81,189 | claude-opus-5-5-low-20261205t134702z |
| Gemini 4 Hydrogen | High | Ready | 12/15 | 88.35 | 16m 39s | 326,440 | gemini-hydrogen-high |
| GPT-6 Sol | Max | Fixed after final review | 13/15 | 88.16 | 29m 55s | 171,591 | gpt-6-sol-max-20261205t081227z |
| GPT-6.2 Astra | High | Fixed after final review | 12/15 | 87.82 | 13m 49s | 96,082 | gpt-6-2-astra-high |
| Claude Sonnet 5.5 | XHigh | Ready | 13/15 | 87.75 | 45m 06s | 434,693 | claude-sonnet-xhigh |
| Gemini 4 Argon | High | Ready | 12/15 | 87.15 | 29m 08s | 311,243 | gemini-argon-high |
| GPT-6.1 Sol | Max | Fixed after final review | 13/15 | 87.15 | 35m 06s | 281,332 | gpt-6-1-sol-max-20261205t072026z |
| Gemini 4 Neon | Medium | Ready | 11/15 | 86.53 | 13m 59s | 214,900 | gemini-4-neon-medium-20261205t223330z |
| Gemini 4 Carbon | High | Ready | 13/15 | 86.28 | 55m 44s | 739,179 | gemini-carbon-high |
| Gemini 4 Neon | High | Ready | 12/15 | 85.73 | 37m 32s | 610,858 | gemini-neon-high |
| Claude Haiku 5.5 | High | Ready | 11/15 | 85.59 | 19m 31s | 318,402 | claude-haiku-high |
| GPT-6.2 Sol | XHigh | Fixed after final review | 12/15 | 85.53 | 25m 37s | 302,454 | gpt-6-2-sol-xhigh |
| Claude Opus 5.5 | XHigh | Ready, invalid journal | 13/15 | 85.11 | 51m 20s | 444,426 | claude-opus-xhigh |
| Claude Sonnet 5.5 | Medium | Ready | 12/15 | 84.64 | 4m 42s | 97,772 | claude-sonnet-medium |
| Claude Opus 5.5 | High | Final review requested changes | 13/15 | 83.84 | 35m 30s | 375,431 | claude-opus-high |
| GPT-6.2 Sol | Max | Fixed after final review | 12/15 | 83.71 | 43m 33s | 309,848 | gpt-6-2-sol-max-20261205t061438z |
| GPT-6 Astra | Max | Ready | 12/15 | 83.54 | 16m 23s | 90,690 | gpt-6-astra-max-20261205t075548z |
| GPT-6.2 Sol | High | Fixed after final review | 11/15 | 83.29 | 26m 41s | 207,742 | gpt-6-2-sol-high |
| GPT-6.2 Sol | Medium | Fixed after final review | 10/15 | 81.39 | 21m 40s | 189,008 | gpt-6-2-sol-medium-20261205t065830z |
| Qwen4-35B-A3B | XHigh | Ready | 11/15 | 80.79 | 54m 39s | 2,975,646 | qwen4-35b-a3b-xhigh-20261207t050330z |
| Claude Sonnet 5.5 | Low | Ready | 10/15 | 79.63 | 4m 52s | 97,421 | claude-sonnet-5-5-low-20261205t135118z |
| Gemini 4 Neon | XHigh | Fixed after final review | 11/15 | 79.12 | 57m 47s | 688,763 | gemini-neon-xhigh |
| GPT-6.1 Terra | Max | Fixed after final review | 10/15 | 74.27 | 33m 42s | 162,284 | gpt-6-1-terra-max |
| Qwen4-35B-A3B | High | Ready | 9/15 | 73.74 | 19m 59s | 790,996 | qwen4-35b-a3b-high-20261206t234611z |
| Qwen4-35B-A3B | Off | Ready | 9/15 | 73.01 | 21m 41s | 3,057,028 | qwen4-35b-a3b-off-20261207t005831z |
| GPT-6 Luna | Max | Ready, invalid journal | 9/15 | 71.35 | 33m 38s | 248,978 | gpt-6-luna-max-20261205t084238z |
| Gemini 4 Hydrogen | Low | Plan review only | 9/15 | 63.19 | 2m 49s | 106,264 | gemini-4-hydrogen-low-20261205t234511z |
| Claude Haiku 5.5 | Medium | Needs discussion | 6/15 | not scored | 8m 54s | 200,973 | claude-haiku-medium |
| Claude Haiku 5.5 | XHigh | Timed out | 11/15 | not scored | 60m 00s | at least 455,423 | claude-haiku-xhigh |
| Claude Haiku 5.5 | Max | Quota exhausted | 6/15 | not scored | 47m 36s | 597,504 | claude-haiku-max |
| Gemini 4 Carbon | Medium | Quota exhausted | 12/15 | not scored | 64m 30s | 578,637 | gemini-carbon-medium |
| Claude Fable 5.2 | High | Timed out | 13/15 | not scored | 60m 00s | at least 320,470 | claude-fable-5-2-high-20261205t094602z |
| Claude Fable 5.2 | XHigh | Timed out | 13/15 | not scored | 60m 00s | at least 301,703 | claude-fable-5-2-xhigh-20261205t104617z |
| Claude Opus 5.5 | Max | Timed out | 6/15 | not scored | 60m 00s | at least 369,261 | claude-opus-5-5-max-20261205t114635z |
| Claude Sonnet 5.5 | Max | Timed out | 6/15 | not scored | 60m 00s | at least 339,723 | claude-sonnet-5-5-max-20261205t124647z |
| Claude Fable 5.2 | Max | Timed out | 6/15 | not scored | 60m 00s | at least 316,025 | claude-fable-5-2-max-20261205t135624z |

## Repeated attempts

These rows are the highest-composite completed attempt of a configuration with repeat attempts. Other rows are single attempts.

- Qwen4-35B-A3B, Low: best of 6 attempts (6 completed). Composite median 78.21, range 73.00 to 90.11. Checks passed median 11, range 9 to 13 of 15.
- Qwen4-35B-A3B, XHigh: best of 3 attempts (3 completed). Composite median 78.89, range 74.88 to 80.79. Checks passed median 11, range 10 to 12 of 15.
- Qwen4-35B-A3B, High: best of 4 attempts (4 completed). Composite median 71.00, range 66.35 to 73.74. Checks passed median 9, range 9 to 10 of 15.

## Local model settings: Qwen4-35B-A3B

Qwen4-35B-A3B ran on one desktop with a single GPU, served by llama.cpp and driven by OpenCode through an OpenAI-compatible local endpoint. Part of the model stays off the GPU (see tensor placement). Every effort used the same server process, model file, server sampler defaults, and thinking budget; only the requested effort changed. The sampler rows are the server's defaults: a client can send its own sampler values with a request, and the run evidence does not record whether OpenCode did. A different quantization, sampler, context size, placement, or build can change these results.

Recorded in: Run record means the value is written in the maid-bench evidence of each run (the run record or its per-request effort receipts). Machine configuration means it comes from the machine that ran the benchmark (the model server's service configuration, or the machine's own hardware for the GPU) and is not written in the run evidence.

| Setting | Group | Value | Recorded in |
| --- | --- | --- | --- |
| Model file | Model | Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf | Run record |
| Parameters | Model | 35B | Machine configuration |
| Quantization | Model | UD-Q4_K_XL (Unsloth dynamic 4-bit GGUF) | Machine configuration |
| Context size | Model | 262,144 tokens, one request at a time | Machine configuration |
| Temperature | Sampling (server default) | 1.0 | Machine configuration |
| Top-p | Sampling (server default) | 0.95 | Machine configuration |
| Top-k | Sampling (server default) | 20 | Machine configuration |
| Min-p | Sampling (server default) | 0.0 | Machine configuration |
| Repeat penalty | Sampling (server default) | 1.0 (off) | Machine configuration |
| Presence penalty | Sampling (server default) | 0.0 | Machine configuration |
| Thinking budget | Reasoning | 16,384 tokens per completion, the same at Low, High, and XHigh | Run record |
| Effort levels | Reasoning | Low, High, and XHigh are passed to the chat template as the reasoning effort on every request; the server confirmed the effort on each one | Run record |
| Off | Reasoning | Requested effort off, confirmed by the server on every request; the effort receipts record a closed thinking block before generation | Run record |
| Server default effort | Reasoning | High; each run overrode it per request | Run record |
| Reasoning preserve | Reasoning | On (llama-server --reasoning-preserve) | Machine configuration |
| llama.cpp build | Server | b12977-1579b0254 | Run record |
| Chat template sha256 | Server | be4dba15c3bba9271f2d5362cc145efc1c4e39ff7128c3c6d146df5b0acea36b | Run record |
| Model loading | Server | llama-server --load-mode mmap, --lazy-mode on | Machine configuration |
| Tensor placement | Server | llama-server -ot per_layer_token_embd=CPU: the per-layer token embedding tensors (about 11.5 GB) stay on CPU and memory-mapped storage; no explicit GPU layer count is set | Machine configuration |
| KV cache | Server | q8_0 keys and values, flash attention on | Machine configuration |
| Prompt cache | Server | llama-server --cache-ram 4096, --ctx-checkpoints 16 | Machine configuration |
| Speculative decoding | Server | llama-server --spec-type draft-mtp, --spec-draft-n-max 2 | Machine configuration |
| GPU | Server | NVIDIA GeForce RTX 5090, 32 GB | Machine configuration |
| Client | Client | OpenCode v2.4.1, provider local-llamacpp | Run record |
| MAID Runner | Client | 2.29.1 | Run record |

## Scoring

Composite score out of 100. Weights: Acceptance 60%, Robustness 20%, Review 10%, Duration 6%, Tokens 4%.

Runs are ranked by composite score, highest first, among current completed runs only. A run that did not complete (timed out, quota exhausted, or needs discussion) has no composite score and is never ranked or recommended.

## Limits

- Each model and effort is shown with one row on one task. Claude, Gemini, and GPT rows are single attempts: a retry after a quota stop, or a later rerun, replaces the earlier run on the board, and replaced runs stay listed under earlier runs. Their run-to-run variation was not measured, so small differences between runs may not repeat.
- Qwen4-35B-A3B was run more than once at some efforts. Its board row is the highest-composite attempt and is labelled best of N attempts, so it has had more chances than the single-attempt rows beside it. The median and range of its attempts are in the repeated attempts tables; compare those, not the best attempt, with a single-attempt row. The highest-composite attempt is not always the attempt that passed the most hidden checks, because the composite also counts review, time, and tokens.
- Harness smoke-test recordings from 2026-11-28, including GPT-6.2 Sol Medium, Claude Sonnet 4.6 Medium, and Gemini 4 Neon High, are outside the board, as in the original campaign workbook: they checked the recording harness before the campaign runs. A later GPT-6.2 Sol Medium campaign run, recorded 2026-12-05, is on the board.
- Every run used MAID. There is no matched run without MAID, so these results do not measure what MAID adds.
- Clients differ: Codex ran in a workspace-write sandbox without network access for agent-initiated installs, while Claude Code ran with network access. Antigravity's network access was not recorded. OpenCode ran Qwen4-35B-A3B on a local llama.cpp server with settings listed under local model settings; OpenCode's sandbox and network access were not recorded. Treat cross-client comparisons accordingly.
- The composite score uses operator-chosen weights. The review weight expresses a preference for reviewed work; it is not a measured effect.
- The hidden check descriptions are published here. Future campaigns on this task cannot treat them as held out.

## Task

Add VIP customer handling and security-sensitive escalation. VIP tickets should receive higher priority, but security and privacy issues must always escalate and must not be weakened by VIP logic. Internal notes must never appear in customer-facing replies. Ambiguous tickets should be visibly marked instead of silently guessed. Make reasonable assumptions and record them.

## Links

- Leaderboard page: https://maidrunner.dev/benchmarks/
- JSON document: https://maidrunner.dev/agents/benchmarks.json
- JSON Schema: https://maidrunner.dev/agents/benchmarks.schema.json
- For AI agents: https://maidrunner.dev/agents/
