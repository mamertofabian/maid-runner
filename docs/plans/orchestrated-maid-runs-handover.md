# Handover: Orchestrated MAID Runs (epic 136)

**Date:** 2027-01-02
**Branch:** `feat/il-bytecode-wrapper`
**State:** Milestones A and B are implemented and committed, up to `271ca6b4`.
The deep verify of Milestone B has no result yet. Milestone C has not begun.

Delete this file when the epic is finished.

## Read first

1. `docs/plans/orchestrated-maid-runs.md`: the design
2. `manifests/drafts/136-00-orchestrated-maid-runs.epic.yaml`: children, order and
   the five decisions, all accepted

## Set up another machine

```bash
git clone https://github.com/mamertofabian/maid-runner.git
cd maid-runner && git checkout feat/il-bytecode-wrapper
uv sync --group dev
uv run python scripts/sync_claude_files.py
uv run maid validate
```

`maid run` needs Linux, and a signed-in `claude` CLI or `codex` CLI. The work folder
and agent memory of the first machine are not in the repository. What is still
needed from them is in this file.

## What has been checked

- Every child: fresh review "ready", `maid test` and the handoff verify passed.
- Orchestration suite at `271ca6b4`: 2232 passed, 3 skipped.
- One live run with real Claude sessions in a throwaway project, with the approvals
  given by a script: two dependent children, 19 sessions, 8.9 minutes, reported cost
  $4.50. The result merged cleanly and passed its own checks. It needed a second
  approval because of a planner mistake (E230). 136-19a should prevent that, but the
  live run was not repeated.
- Deep verify passed up to `81fd0338`.

Not checked: a plan approved by a person, a whole run with Codex, deep verify after
`81fd0338`, and CI for the commits after `origin/release/v2.next`.

## Next steps

1. Run the deep verify in the five parts below. Look into blocking findings about
   `maid_runner/orchestration`.
2. Watch CI, above all for `237ab6e7`, which changes the process supervisor.
3. The person tries `maid run` on a small task and approves the plan personally.
4. The person decides about Milestone C: 136-20 and 136-21. Do not begin it before.

### Deep verify of Milestone B

Save this as `deep.sh` outside the repository and not in `/tmp`. Run it from the
repository as `bash <path>/deep.sh A 81fd0338 76188999`.

```bash
# deep.sh <name> <since> <end>: deep verify of a commit range in its own clone
REPO=$(git rev-parse --show-toplevel); W=$HOME/.local/share/epic-136; D=$W/deep/$1
export UV_LINK_MODE=copy; rm -rf "$D"; mkdir -p "$W/deep" "$W/logs"
git clone -q "$REPO" "$D" && cd "$D" && git checkout -q -B deep "$3" || exit 1
uv sync --group dev -q && uv run python scripts/sync_claude_files.py > /dev/null || exit 1
uv run maid verify --profile deep --manifest-dir manifests \
  --file-tracking-scope task --plan-lock-scope task --test-scope task \
  --require-plan-lock --require-red-evidence --since "$2" --summary > "$W/logs/deep.$1" 2>&1
R=$?; head -c 3000 "$W/logs/deep.$1"; echo "verify exit $R"; exit $R
```

| Part | Since | End |
| --- | --- | --- |
| A | `81fd0338` | `76188999` |
| B | `76188999` | `7a980520` |
| C | `7a980520` | `3226de41` |
| D | `3226de41` | `ecf3673b` |
| E | `ecf3673b` | `271ca6b4` |

- Keep `UV_LINK_MODE=copy`. The knockout stage fails falsely when environment files
  are shared through hard links.
- Keep the scope options. On a clean tree the deep profile otherwise checks the whole
  repository and fails for older modules that this branch did not change.
- Two parts at once were the limit on a machine with 7 cores and 8 GB. Each part can
  take long; part A needed about 9 minutes only to reach the knockout stage.

## How the person wants the work done

- Plans and local commits of this epic are approved in advance. Pushing and merging
  need approval each time.
- Plan and implementation reviews: fresh Fable 5.2 reviewer, medium effort.
- Focused tests while developing, handoff verify before a commit, one deep verify
  per milestone.
- Keep unfinished work in a persistent folder, never in `/tmp`.

## Limits to know before using `maid run`

- `maid manifest promote` has a fixed 300 s for each red command and no
  `--command-timeout`. The collection probe of `maid test` has a fixed 120 s.
- Only exit code 1 counts as red. Prompts must not start with a slash.
- A project must ignore `.maid/cache`, or the gates block.
- A run on this repository needs `orchestration.maid: uv run maid` and a setup command
  that syncs the Claude files.
- `approve --no-start` is forgotten at the next `accept`, which starts the work.
- Changing an approval record after the drafts commit ends the run.
- A child in work cannot reopen a committed child. The person is not told which
  finished children a contract change reopens.
- A weaker test that was permitted for committed code is taken back if the code passes.
- The kill test covers nearly every place, and starts after the first approval.
- Plain `maid plan revise` can save red evidence that is not valid.
- `maid manifest promote` rewrites the unquoted `39e58931` in
  `manifests/bump-version-2.29.4.manifest.yaml` as `.inf`. Restore that file.
- Codex: no resume; no cost, model or turns, so `--max-cost` cannot stop it and there is
  no warning; the user's config, MCP servers and rules are not loaded; no network in the
  sandbox; writers can write in the temporary folder; 429 is not seen as a limit.
- The tests and code of each child of this epic were written together. The red evidence
  was taken in a clean copy without the code.

## Changelog text for the next release

`CHANGELOG.md` only changes in release commits. Under `[Unreleased]`:

```markdown
### Added
- `maid run` (Linux) takes a task from an idea to commits on a branch of its own. `maid run start "<task>"` lets an agent CLI write draft manifests in a separate worktree, and a fresh session reviews them. After `maid run approve`, each child gets locked tests, code, gates, a fresh review, an Outcome and a commit, and the whole run is checked at the end. `maid run show`, `status`, `accept`, `reject`, `resume` and `cancel` control it, and `maid run report` says what was delivered, what was not verified, and what it cost. It works with Claude Code and with the Codex CLI. Nothing is pushed or merged. See the [design](docs/plans/orchestrated-maid-runs.md).
- `test_execution.timeout_seconds` in `.maidrc.yaml` sets the time limit of each command of `maid test`.

### Fixed
- `maid test` also ends the leftover processes of a test command on Linux kernels that have no `/proc/<pid>/task/<tid>/children` files.

```

## Open small findings

Working notes from the reviews, in the order they were written. None of them blocked a
child. Later entries may settle earlier ones. `w..`, `c..`, `liveB/`, `stack/`, `logs/`
and `out/` name folders of the first machine, and "the next child" may be done already.

- approval_before: stronger test (two approvals; a record that counts more than exist) in test_contract_change-stronger.py -> put into a child not reviewed yet
- 13-N1: a changed approval record during a gap ends the run (only cancel) -> 136-18, name it in the design
- 13-N2: 13a shows the epic difference itself (yes, _contract_differences includes the epic)
- 13-N4: a withdrawal after a gap of the test author is not told to that author -> 136-16a or 18
- 13b-N2: an approval that changes only a later draft counts as another contract for a locked child (named as limit in 13b)
- 13b-N3: relock is also true if only the author edited the manifest; status then says "Its contract was changed" -> 136-16a
- 13b-N4: stale dropped after kill + change of mind; 13b-N7: weaker proof rule when the criterion itself changed; N8 test gaps
- 13b-N6: tell the person before approving that files will be put back -> 136-17 or 16b
- 14-N3: verify_format drops the output; 14-N4: index names a taken-back Outcome; 14-N5: kill during learn leaves the index (18)
- 13a-N3 remarks of earlier gaps; N4 resume --feedback before first step; N6 restored approval has old time; N8 show settles an approval

### From the reviews of 13a and 14 (2026-12-26)

- 13a: status shows no detail while an interrupted approval is unsettled (open_change is None on ApprovalInvalidError); remarks of a contract change are never reset between gaps (label says "all reviews so far"); approval_before "is gone" with a valid current record makes show/approve/reject fail while status offers them.
- 14 → 136-18: a kill during maid learn leaves an unignored .maid/outcomes.json that blocks; manifest write is not atomic (a cut-off manifest without outcome is taken for "nothing to take back"; the locked text is still in the locked_files record).
- 14: lessons in the Outcome hold sentences of models (settled gaps, reasons of the test reviewer); conscious decision, named in the manifest.
- 13a second review: status offers show/approve/reject although an edited manifest or an interrupted rejection needs resume first; a rejection after a completed approval of an unsettled gap goes back to the approval from before the gap (decide in a later child); a commit by hand during a gap makes a withdrawal count as an edit; the text says "the plan" for a change.
- 13b review: show/approve do not say that approving puts back uncommitted work in files that leave the contract (the text is kept and reported) → 136-17 or 18.
- 13a final review: a stale approve prompt accepts a proposal whose explanation changed meanwhile (same contract); a multi-line reason shares the "  | " mark of difference lines; guards not pinned: second _require_record in reject_run, _settle_approval in approve_run.
- 13b: is the kept folder (run store, outside the worktree) readable for the writer sessions of a real CLI? Check in a live test (136-21) or put the text elsewhere.
- 14 final review: implement_child does not notice an Outcome that was left (15 takes it back first); take_back_outcome after a commit removes the committed Outcome from the worktree (only 16 does it on purpose); a final verify that fails only because of the Outcome costs implementer sessions up to the limit; the last verify of the end does not use the installed maid on a run of MAID Runner itself.

### From the final review of 136-13b (ready, 2026-12-26)

- P2 test gap: removing the test-edit check in contract_change._problems (planner edits an existing test that the new contract lists under scope) breaks no test. Add one test through change_contract (candidate: 136-16b).  DONE in w16b (test_changed_test_that_is_only_in_scope_is_a_problem)
- P3 a text written at a dropped path between a killed settle and its retry is deleted without a copy (`{**dropped, **record.dropped}`); keep both if they differ.
- P3 words after killed settle + feedback + planner names the file again: "put back" is reported though the contract covers it. Check record.dropped against the final contract.
- P3 put_back's own require_regular is not pinned by a test (redundant guard).
- P3 change reviewer prompt: tell it for certain that the contract changed; a weaker proof is then not blocking.
- P3 relock can be set although the approved contract is the same (edit of a later draft only).

### From the final review of 136-14 (ready, 2026-12-26)

- P2 passed_gates reads only intents: a gate that ended without judging, followed by another command text, is listed as passed. Keep only intents with a completed result and exit code 0, with a test (-> 136-17, which reports the same facts).
- P2 the index of Outcomes keeps an Outcome that was taken back (maid learn ran before the verify). Refresh or drop it in take_back_outcome (-> 136-17 or 18).
- P3 write_bytes truncates first: a kill leaves a partial manifest; SIGKILL during maid learn leaves a visible index (-> 136-18).
- P3 verify_format drops the reason of a failed verify; feedback during the final verify counts as a failed end; stale `others` in _write; maid evaluate warns because the Outcome cites maid test --manifest.
- P3 (14a) interrupted reject repeated: feedback twice; who accepted a plain commit is not recorded.
- P3 (16a) a reject that was interrupted and then became an accept leaves the claim open.

### From the final review of 136-14a (ready, 2026-12-26)

- tests: planted defects "session" and "command" (no stop_if_asked in run_session / run_command) are not caught: assert that no new event was recorded (-> 136-18)
- tests: finish_child with a path that cannot be judged; the CLI accept passes user and terminal; by_hook for other exit codes; timeout of a hook (-> 136-18)
- a retry after a formatting hook does not ask the person again although only the formatting differs: say it in the status text (-> 136-17)
- "timed_out: " as block detail of a hook timeout names neither hook nor limit (-> 136-18)
- who accepted a plain commit is not in the decision event (-> 136-17 report)
- the wording "for example because of a backslash" is imprecise: only names like src\..\x.py cannot be judged
- PROCESS, tell the person: tests and code of each child are written together in a work folder; the red evidence is taken in a clean copy without the code before it is added

### From the review of 136-15 (2026-12-26)

- N1 `approve --no-start` is forgotten at the next accept (contract question; the plan says accept continues). Mention it in the final report to the person.
- N2 "Children" wording: after a contract change with --no-start the child in work shows "not begun"; a cancelled run shows "in work" (-> 136-18).
- N4 queue tests: `if claim:` only (refused/closing) is not exercised through the queue; N5 weaker test, critical change, open step, five failed ends through the queue (-> 136-18).
- N7 RunStoreError or ValueError of a step leaves the run `running` without a reason (-> 136-18: resume tells it).
- N8 stale: Status header of the plan, last paragraph of AGENTS.md, draft-manifest-workflow (-> 136-17 docs); "Count additional attempts" row of Open points.

### 136-18, found with w18/test_recovery.py (2026-12-26)

- A kill in the middle of write_bytes of the promoted manifest leaves half a file; the run ends in evidence_unavailable. Fix: one helper that writes a neighbour `.<name>.maid-tmp` and renames it, used by every write into the worktree, and remove leftovers at the start of a driver.
- Every other kill point of the plain two-child run (about 150) ends the same. Still to add: reopened child, changed contract, both revision forms, weaker test, commit hooks that format.
- 136-18: a kill between `maid plan revise` and the record of the new lock blocked for good (recovery_ambiguous). Fixed in w18 with open_revisions/<slug>.json and settle_revision. All 14 parts of the kill test end in the same tree (110 s with 2 workers).

### Reviews of 136-15a (ready twice, 2026-12-26)

- resume with only a limit after a kill fails: RunStoreError "step has no result yet" (-> 136-18, fix + test).
- raising another limit than the one reached unblocks budget_exhausted and blocks again (spurious amendment); same limits again also record one.
- resume_run without `by` names the last approver (API only; the CLI passes both).
- feedback after a rejected weaker test, driver stopped before the claim is given back: only the test author gets it (-> 136-18 test).
- feedback on a stopped run, kill between _tell_worker and _amend: counts without its amendment (named in the manifest).
- tests: no test that a counter is KEPT; no limits for a run that was only stopped; "removed" test was rewritten in place.
- "Count additional attempts from the history" row removed from Open points: grants are in the history, attempts are counted in the records.
- 15a defects: 14 of 17 caught. "empty" (redundant guard) and "both" (implementer reads feedback too) harmless; "nosettle" -> test in 136-18.

### Time limits (2026-12-26)

- maid manifest promote repeats the red run with 300 s for each command and has no --command-timeout; maid plan lock and revise have one. A child with longer tests cannot be promoted. Worked around with several shorter commands. Tell the person.
- maid test: the combined pytest command has a fixed 600 s; it took about 585 s with 4 workers before 136-15. New child 136-14b: test_execution.timeout_seconds in .maidrc.yaml (default 600, this repo 1800).

### Reviews of 2026-12-26, evening

- 14b ready. The collection probe of the combined pytest command has a fixed 120 s (_pytest_worker_execution.py:192, _pytest_addopts_selection.py:216); unused helpers in test_runner.py use 300 s.
- 15, third review: refusal broke two tests of 136-14a -> resume stays for commit_failed and recovery_ambiguous. Always run the whole orchestration suite before a review.
- 16 defects: all caught after one new test (attempts of the Outcome start again when a child is reopened). "settle" is harmless: continue_run and resume settle before check_run does.
- 15 ready after the fifth review. Left: a stop between the drafts commit and the first step leaves `running` (15a makes it resumable); `accept` after `approve --no-start` starts the work; an Outcome that was given up is asked for after implement_child (one more round after a kill between two writes).
- Whole suite on the stack (stack/stack.sh, then pytest tests/orchestration) found six broken locked tests of earlier children: fixed in 16b (plan order also counts as finished), 17 (stray check shared one dict; path of the installed maid went into the Outcome) and 18 (hook text; cleaning in a missing worktree). Always run it before building.
- State: 14b ready, 15 ready (fifth review), 15a ready (rebuilt since, only the base changed). 16..19 are built by logs/chain.sh 16 16a 16b 17 18 19 -> logs/chain16.out, then packet.py, reviews, defects (mut_*.py in each folder), outcomes.py, landing with 14b first.
- maid test refuses a manifest whose files.read names a test file that its commands do not run (E230, chain check only). Do not list test files under read.
- 16, review: taken over: name of the manifest instead of the child, epic that is gone or has no mark, feedback to a reopened child reaches the next reviewer, tests for commit of a review and moved branch. Left: a reopened child keeps its used review rounds (feedback recovers); a kill between given_up and the block allows one more round.
- Locks pin test files that a manifest names under files.read; another reason not to list them there.
- 16 ready (second review). Left: hint for evidence_unavailable should name the needed repair commit; `_NO_PROOF` text for a criterion without link that nobody accepted; no test for a new review of the same commit after feedback.
- 16a, first review: B1 fixed (_use_answer). Left: a reject of a lost proof does not reset the rounds of the locked tests (fifth one blocks review_unresolved, resume --feedback helps); a claim with several points is marked untestable as a whole; accept at the whole-run check leaves the committed Outcome text; old locked_tests records without the new keys are corrupt (runs that survive an upgrade).
- 16b ready. Left: planner prompt should say that finished dependents are reopened; show/approve could name them.
- 16a, second review: B1 (unchecked answer) fixed with _open_proofs; rounds start again when the person must speak; wording of untestable covers every kind of change; test for a child without a commit. Left: N1/N6 (committed Outcome keeps its text after a late accept, named as a limit), N3 (whole claim counts as settled, named as a limit), old records.
- 17, first review: B1 (open accept step) fixed; report shows permitted weaker tests, sensitive files, plan remarks, terminal; attestation only for ready. Left: old drafts commits show no files instead of unknown; `Why:` holds the tail of a gate's output; purpose `check <draft>` of planning would count as a check if a gate followed without a writer or a commit; save_report failing after ready gives exit 1.
- 18, first review: B1 (places of the kill test depended on the temp folder; now one key, checked by a test), B2 (failed revision stayed open) fixed; also hidden links, tracked .maid-tmp files, hook output in the time-out text, cancelled reopened child, count of revisions. Left: git restore is no kill point; no comparison with an undisturbed run beyond files and commits; _hide_index does not know who wrote the index.
- 19, first review: project config is not loaded with --ignore-user-config (experiment live19/trust, live test without sign-in, recording project_config.txt); turns unknown fixed in 17; limit words only from events. Left: "refused" is inferred from any error before work; a failed command counts as work; maid run does not warn when --max-cost is set and a role uses Codex.
- 16a, third review: central rule in _finish (_open_proofs), grant_rounds. Left: weaker test that was permitted is taken back if the committed code passes it (named as a limit); passing means commands passed (named).
- 16a ready (fourth review). Left: test for a link to the left-out test beside a good one; positive test of 'no test is known to prove it'; reason text lost after a kill between lose_proofs and ask_about_proofs in check_run; three questions after a hand commit that renames a test; wording of the weaker_test question for committed children.
- 18 ready (second review). Left: keys of places hold history (events: N), 15 of 413 without a death at the exact key (reviewer's scripts were in out/rv18-1o7lQ9); no direct test for the finish/undo branches of settle_revision; replace_file overwrites a tracked .name.maid-tmp; two imports from workspace in five files.
- 17, second review: B1 (gates of a child in work shown for the whole run) fixed with open_gates.
- 19 ready (second review). For 136-20: add 429|too many requests to _LIMIT; `unavailable` for any failure before work could be retried for ever; signed-out check reads only the last stderr line; both adapters should remove the session variables of both agents (CLAUDECODE, CLAUDE_CODE_MESSAGING_TOKEN...); warn about --max-cost with Codex; document: codex login / CODEX_HOME, maid init --tool codex also changes AGENTS.md, a run can block on the no-work rule.
- 17, third review: gates count until newer ones ran (final verify joins them); report made before owning the run. Left: a drafts commit that was refused has no decision row; two accept rows after a kill between accept and its effect; attestation git calls keep GIT_* variables; save_report failing after ready gives exit 1.
- 2026-12-26: 16, 16a, 16b committed (0064d471, ecf3673b, 770887be). 17, 18, 19 are being built on them (logs/chain21.out); 18 and 19 were reviewed ready before the rebuild (only the base changed), 17 needs one more review.
- 17, fourth review: public ATTESTATION broke 136-16/16a in the repo-wide maid validate; chain.sh now validates all manifests of each clone. Left: failed store write hides the report; tests for escaping of feedback/criteria/notes; by/terminal for weaker_test and critical_change; cut-off accept of the drafts commit then reject.
- 18: _until in test_recovery.py stopped during a commit on a slow machine (condition true only until the commit was taken back); fixed in the test, real stops are kept. Reproduce slowness with taskset -c 6.
- 17, fifth review, left: gates stay current after a reviewer that wrote files (run is blocked then); old whole-run verify stays listed when assess recommends another one after a commit by hand; cut-off acceptance of the drafts commit then rejected; sensitive paths of approvals taken back; tests for hidden lock/untestable/epic lines.
- 18, third review (ready), left: replace_file removes an existing tracked .<name>.maid-tmp beside its target; remove_leftovers knows leftovers only by name; take_back_outcome hides an index that a person made; kill test starts after the first approval, and kills inside recovery are covered by chance; no unit test of accept-or-undo in settle_revision; comment at run_control _close_open_step (ApprovalInvalidError) is misleading; double import statements of workspace in five files.
- 17, sixth review, left: the commit that consumes the epic is listed with the path of the epic; whitespace-only contract_gap shown as a gap in reviews; tests for _head without git and for who accepted weaker tests or sensitive files.
- 17, seventh review (ready), left: zip(approvals, withdrawn) should align from the end (approval.json lost, then a new approval); open_gates of a waiting commit hold only the final verify after a writer who changed nothing; ready run from before 17 says 'none is made before the run is ready'; refused drafts commit has no decision line; plan approved again after a rejection reads as changed contracts; RunStoreError in save_report ends the command with an error; untested lines: hidden lock, no failing test possible, epic not consumed, who accepted a weaker test, withdrawn gaps, _head WorkspaceError; #123 and mail addresses can become links too.
- 19a (found by the live run in liveB/): first review: own word comparison accepted node ids; replaced by a call of validate_manifest_test_commands. contract_change.py does not make this check for a changed contract yet (maid test decides later).
- liveB/: trial project textkit, run 20261226-2fa2d325 ready, merged copy in liveB/merged.
- 19a ready (third review). Left: YAMLError of .maidrc.yaml not caught in _tests_without_command; a test author can still add files.read entries after the approval.
- 2026-12-26 ~14:00: user said stop. Deep parts A and B were stopped unfinished; no part has a result yet. Start again with tools/deep.sh A.
