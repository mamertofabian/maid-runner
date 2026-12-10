# MAID benchmarks: Support Triage

Last updated: 2026-12-10. Every run used the MAID workflow on one task and was graded on hidden checks. Generated from the leaderboard at https://maidrunner.dev/benchmarks/.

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

- GPT-6.2 Astra: best completed run is XHigh effort (91.71/100). Also completed: High (87.82), Max (83.45).
- Claude Sonnet 5.5: best completed run is High effort (89.67/100). Also completed: XHigh (87.75), Medium (84.64), Low (79.63). Did not complete: Max (timed out).
- Gemini 4 Hydrogen: best completed run is XHigh effort (88.89/100). Also completed: High (88.35), Medium (79.04), Low (63.19).
- Gemini 4 Carbon: best completed run is Low effort (88.53/100). Also completed: High (86.28). Did not complete: Medium (quota exhausted).
- Claude Opus 5.5: best completed run is Low effort (88.44/100). Also completed: Medium (87.21), XHigh (85.11), High (83.84). Did not complete: Max (timed out).
- Claude Fable 5.2: best completed run is Medium effort (87.78/100). Also completed: Low (84.88). Did not complete: High (timed out), XHigh (timed out), Max (timed out).
- GPT-6 Sol: best completed run is Max effort (87.37/100).
- Gemini 4 Argon: best completed run is High effort (87.15/100).
- GPT-6.1 Sol: best completed run is Max effort (87.15/100).
- Gemini 4 Neon: best completed run is Medium effort (86.53/100). Also completed: High (85.73), Low (79.25), XHigh (79.12).
- Claude Haiku 5.5: best completed run is High effort (85.59/100). Did not complete: Medium (needs discussion), XHigh (timed out), Max (quota exhausted).
- GPT-6.2 Sol: best completed run is XHigh effort (85.53/100). Also completed: Max (83.71), High (83.29), Medium (81.39).
- GPT-6 Astra: best completed run is Max effort (83.54/100).
- GPT-6.1 Terra: best completed run is Max effort (74.27/100).
- Qwen4-35B-A3B: best completed run is Off effort (73.01/100). Also completed: XHigh (71.12, latest of 4 attempts), High (68.32, latest of 4 attempts), Low (65.28, latest of 7 attempts).
- GPT-6 Luna: best completed run is Max effort (71.35/100).

## Current runs

| Model | Effort | Outcome | Checks | Composite | Active time | Fresh tokens | Run id |
| --- | --- | --- | --- | --- | --- | --- | --- |
| GPT-6.2 Astra | XHigh | Fixed after final review | 14/15 | 91.71 | 24m 02s | 105,941 | gpt-6-2-astra-xhigh-20261209t073803z |
| Claude Sonnet 5.5 | High | Ready, invalid journal | 13/15 | 89.67 | 12m 50s | 208,914 | claude-sonnet-high |
| Gemini 4 Hydrogen | XHigh | Fixed after final review | 14/15 | 88.89 | 33m 29s | 880,284 | gemini-4-hydrogen-xhigh-20261209t104136z |
| Gemini 4 Carbon | Low | Ready | 12/15 | 88.53 | 17m 52s | 240,432 | gemini-4-carbon-low-20261205t232659z |
| Claude Opus 5.5 | Low | Ready | 11/15 | 88.44 | 4m 01s | 81,189 | claude-opus-5-5-low-20261205t134702z |
| Gemini 4 Hydrogen | High | Ready | 12/15 | 88.35 | 16m 39s | 326,440 | gemini-hydrogen-high |
| GPT-6.2 Astra | High | Fixed after final review | 12/15 | 87.82 | 13m 49s | 96,082 | gpt-6-2-astra-high |
| Claude Fable 5.2 | Medium | Fixed after final review | 13/15 | 87.78 | 27m 58s | 307,101 | claude-fable-5-2-medium-20261209t124051z |
| Claude Sonnet 5.5 | XHigh | Ready | 13/15 | 87.75 | 45m 06s | 434,693 | claude-sonnet-xhigh |
| GPT-6 Sol | Max | Fixed after final review | 13/15 | 87.37 | 36m 56s | 188,350 | gpt-6-sol-max-20261209t080218z |
| Claude Opus 5.5 | Medium | Ready | 11/15 | 87.21 | 9m 52s | 165,078 | claude-opus-5-5-medium-20261209t121729z |
| Gemini 4 Argon | High | Ready | 12/15 | 87.15 | 29m 08s | 311,243 | gemini-argon-high |
| GPT-6.1 Sol | Max | Fixed after final review | 13/15 | 87.15 | 35m 06s | 281,332 | gpt-6-1-sol-max-20261205t072026z |
| Gemini 4 Neon | Medium | Ready | 11/15 | 86.53 | 13m 59s | 214,900 | gemini-4-neon-medium-20261205t223330z |
| Gemini 4 Carbon | High | Ready | 13/15 | 86.28 | 55m 44s | 739,179 | gemini-carbon-high |
| Gemini 4 Neon | High | Ready | 12/15 | 85.73 | 37m 32s | 610,858 | gemini-neon-high |
| Claude Haiku 5.5 | High | Ready | 11/15 | 85.59 | 19m 31s | 318,402 | claude-haiku-high |
| GPT-6.2 Sol | XHigh | Fixed after final review | 12/15 | 85.53 | 25m 37s | 302,454 | gpt-6-2-sol-xhigh |
| Claude Opus 5.5 | XHigh | Ready, invalid journal | 13/15 | 85.11 | 51m 20s | 444,426 | claude-opus-xhigh |
| Claude Fable 5.2 | Low | Fixed after final review | 11/15 | 84.88 | 13m 00s | 167,151 | claude-fable-5-2-low-20261209t122736z |
| Claude Sonnet 5.5 | Medium | Ready | 12/15 | 84.64 | 4m 42s | 97,772 | claude-sonnet-medium |
| Claude Opus 5.5 | High | Final review requested changes | 13/15 | 83.84 | 35m 30s | 375,431 | claude-opus-high |
| GPT-6.2 Sol | Max | Fixed after final review | 12/15 | 83.71 | 43m 33s | 309,848 | gpt-6-2-sol-max-20261205t061438z |
| GPT-6 Astra | Max | Ready | 12/15 | 83.54 | 16m 23s | 90,690 | gpt-6-astra-max-20261205t075548z |
| GPT-6.2 Astra | Max | Fixed after final review | 12/15 | 83.45 | 51m 30s | 181,769 | gpt-6-2-astra-max-20261209t064624z |
| GPT-6.2 Sol | High | Fixed after final review | 11/15 | 83.29 | 26m 41s | 207,742 | gpt-6-2-sol-high |
| GPT-6.2 Sol | Medium | Fixed after final review | 10/15 | 81.39 | 21m 40s | 189,008 | gpt-6-2-sol-medium-20261205t065830z |
| Claude Sonnet 5.5 | Low | Ready | 10/15 | 79.63 | 4m 52s | 97,421 | claude-sonnet-5-5-low-20261205t135118z |
| Gemini 4 Neon | Low | Ready | 10/15 | 79.25 | 5m 57s | 131,018 | gemini-4-neon-low-20261209t103518z |
| Gemini 4 Neon | XHigh | Fixed after final review | 11/15 | 79.12 | 57m 47s | 688,763 | gemini-neon-xhigh |
| Gemini 4 Hydrogen | Medium | Ready | 10/15 | 79.04 | 5m 25s | 171,045 | gemini-4-hydrogen-medium-20261209t102936z |
| GPT-6.1 Terra | Max | Fixed after final review | 10/15 | 74.27 | 33m 42s | 162,284 | gpt-6-1-terra-max |
| Qwen4-35B-A3B | Off | Ready | 9/15 | 73.01 | 21m 41s | 3,057,028 | qwen4-35b-a3b-off-20261207t005831z |
| GPT-6 Luna | Max | Ready, invalid journal | 9/15 | 71.35 | 33m 38s | 248,978 | gpt-6-luna-max-20261205t084238z |
| Qwen4-35B-A3B | XHigh | Ready, invalid journal | 9/15 | 71.12 | 24m 36s | 1,033,281 | qwen4-35b-a3b-xhigh-20261210t031203z |
| Qwen4-35B-A3B | High | Ready | 9/15 | 68.32 | 15m 50s | 564,509 | qwen4-35b-a3b-high-20261207t040338z |
| Qwen4-35B-A3B | Low | Ready, invalid journal | 9/15 | 65.28 | 22m 18s | 1,032,356 | qwen4-35b-a3b-low-20261210t020831z |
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

Each row identifies the selected attempt and summarizes all completed attempts for that model and effort.

- Qwen4-35B-A3B, XHigh: latest of 4 attempts (4 completed). Composite median 76.88, range 71.12 to 80.79. Checks passed median 10.5, range 9 to 12 of 15.
- Qwen4-35B-A3B, High: latest of 4 attempts (4 completed). Composite median 71.00, range 66.35 to 73.74. Checks passed median 9, range 9 to 10 of 15.
- Qwen4-35B-A3B, Low: latest of 7 attempts (7 completed). Composite median 76.72, range 65.28 to 90.11. Checks passed median 11, range 9 to 13 of 15.

## Local model settings: Qwen4-35B-A3B

Qwen4-35B-A3B ran on one desktop GPU with OpenCode and llama.cpp. Some tensors stayed on the CPU. Both batches used the same model file and a 16,384-token thinking budget. The server restarted between the December 6–7 study and the December 10 reruns. The original study took the six sampling defaults from machine configuration. OpenCode can override them, and that study does not record whether OpenCode did so. The December 10 XHigh run recorded the defaults for the server used by both reruns. All 139 Low and 151 XHigh requests sent no sampler overrides.

Run record means a run file or its per-request receipts document the value for the batch identified in the settings summary. Machine configuration means the value comes from the benchmark machine, such as the server configuration or the machine's own hardware for the GPU.

| Setting | Group | Value | Recorded in |
| --- | --- | --- | --- |
| Model file | Model | Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf | Run record |
| Parameters | Model | 35B | Machine configuration |
| Quantization | Model | UD-Q4_K_XL (Unsloth dynamic 4-bit GGUF) | Machine configuration |
| Context size | Model | 262,144 tokens, one request at a time | Machine configuration |
| Temperature | Sampling (server default) | 1.0 | Run record |
| Top-p | Sampling (server default) | 0.95 | Run record |
| Top-k | Sampling (server default) | 20 | Run record |
| Min-p | Sampling (server default) | 0.0 | Run record |
| Repeat penalty | Sampling (server default) | 1.0 (off) | Run record |
| Presence penalty | Sampling (server default) | 0.0 | Run record |
| Thinking budget | Reasoning | 16,384 tokens per completion, the same at Low, High, and XHigh | Run record |
| Effort levels | Reasoning | Low, High, and XHigh are passed to the chat template as the reasoning effort on every request; the server confirmed the effort on each one | Run record |
| Off | Reasoning | Requested effort off, confirmed by the server on every request; the effort receipts record a closed thinking block before generation | Run record |
| Server default effort | Reasoning | High on December 6–7 and Low on December 10. Each run requested its own effort. | Run record |
| Reasoning preserve | Reasoning | On (llama-server --reasoning-preserve) | Machine configuration |
| llama.cpp build | Server | b12977-1579b0254 | Run record |
| Chat template sha256 | Server | December 6–7: be4dba15c3bba9271f2d5362cc145efc1c4e39ff7128c3c6d146df5b0acea36b. December 10: c53d3c21fb7d4f9ab74e9199e778638bc86128fddeeac58459a369c766a87d4a. | Run record |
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

- The leaderboard shows the latest recording for each model and effort on Support Triage. A configuration keeps its last-tested date until it runs again.
- Qwen’s repeat tables show every attempt, the median and the range. Before December 10 its leaderboard rows showed the highest completed composite per effort. The December 10 weekly comparisons use those previously published scores.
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
