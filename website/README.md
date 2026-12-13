# Website deployment

The MAID Runner website is a static site deployed by Vercel, with no build
step and no runtime dependency. It has one serverless function, `api/mcp.mjs`
(see "Agent access" below).
Its indexable public URLs are `https://maidrunner.dev/` (the homepage,
`index.html`) and `https://maidrunner.dev/benchmarks/` (the benchmarks page,
`benchmarks/index.html`). The benchmarks page's data block is generated from
`data/benchmarks-support-triage.json` by
`uv run python scripts/render_benchmarks_page.py`; edit the JSON, not the
generated HTML.

## Adding a benchmark run

The benchmarks page is a living leaderboard for the maid-bench Support Triage
task. When a new model ships, record it with maid-bench, then add the
recording from this checkout:

```bash
uv run python scripts/import_benchmark_run.py /path/to/maid-bench/recording \
  --model-name "Claude Opus 6" --five-hour-pp 12 --weekly-pp 2
```

The importer reads the recording's `summary.json` (hidden checks, active
time, review status, and Claude's reported cost) and its lead-agent tokens. For
Claude it sums every result event in the run's `agent/events.jsonl`, because
`summary.json` keeps only the last interaction. It makes the run current for
its model and effort, moves a run it replaces to the earlier runs table,
removes that model and effort from the not-run list, sets "Last updated", and
re-renders the page.

Use the exact display name already on the board when you rerun a model
("Claude Opus 5.5", not "claude opus 5.5"); a name that differs only in
spelling is rejected, and a genuinely new name starts a new board entry. Quota readings come
from the operator's maid-bench `quota.tsv`; omit the flags when there is no
reading and the page shows "not reported".

A run whose `run_status` is `complete` and whose review status is `ready` or
`fixed-after-final-review` imports as a completed run. Anything else is
ambiguous, so the importer stops until you pass `--status` (completed,
quota-exhausted, timed-out, needs-discussion) and `--review`, plus `--note`
text that explains how the run ended. A recording without a usage receipt (for
example after a timeout) needs `--fresh-tokens N`, with `--tokens-lower-bound`
when N is only a floor. An older recording cannot replace a newer current run.
Run the website tests after an import; the page test pins only the originally
transcribed runs, so imports need no test edits.

The three cards at the top of the page show the top three current completed
runs by composite score. They are generated with the rest of the page, so an
import or a JSON edit followed by a re-render updates them; do not edit them by
hand.

A run that continued in a second session (for example after a quota stop) is
one board entry, and the importer reads one recording at a time. Add it by
editing `data/benchmarks-support-triage.json`: the continuation's final
`grade.results` as `checks`, cumulative `activeSeconds` and `freshTokens`,
`attempt` set to `continuation`, and a note naming both sessions. Then run
`uv run python scripts/render_benchmarks_page.py` and the website tests.

### Publishing a rerun round

Rerun rounds have no fixed schedule; publish one whenever you rerun existing
configurations. A round normally covers the configurations listed under
**Next reruns** for GPT, Gemini and Claude, and it may rerun any other existing
configuration as well, at most once each. Run them on the same Support Triage
baseline and scoring rules. Import each recording as above and retain its
generated board `id`. In the snapshot's `weeklyRounds` list (the key keeps its
original name), append one object with a UTC publication `date`
(`YYYY-MM-DD`) and a `runIds` array of those IDs in display order. Add IDs
to the same entry when publishing a round in stages. When later recordings
extend the edition, set its optional `through` date to the final UTC reporting
date. Include any Qwen local reruns in `runIds`. Only cloud families select a
top three for the next reruns. A configuration recorded for the first time (a
new model) is not a rerun: import it, but leave it out of `runIds`. For the edition that crosses the repeat-selection change,
copy each local recording’s `published_baseline_id` into the edition’s
`previousRunIds` map, keyed by its new board run ID. After updating the run IDs, generate the AI quality assessment and
regenerate the site in one step. Supply the edition's publication date.

```bash
uv run python scripts/assess_benchmark_week.py 2026-12-13
uv run python -m pytest -q tests/test_benchmark_rerun_rounds.py tests/test_benchmarks_weekly_reruns.py tests/test_weekly_quality_assessment.py
```

The command uses the model loaded at `http://localhost:1234/v1/chat/completions`.
Use `--model` to select a model or `--api-url` to select an OpenAI-compatible
endpoint. It sends the paired scores, changes in hidden checks, review verdicts,
time and token counts. Review the generated summary and run explanations against
the comparison table before committing. Run the command again when a partial
round gains results. Each edition stores its own text and model name. Ordinary
site renders and archived editions use that saved assessment offline.

The comparison uses the previous scored run of the same model and effort.
A cloud family's next lineup ranks the latest scored attempt of every
configuration in the family. The newest round ranks the current board, so a
new model imported after the round's reruns joins the lineup immediately, and
the newest round also lists cloud families without reruns. An archived round
keeps the lineup readers saw while it was newest: every run published before
the next round's reruns were imported. It only lists families it reran.
"(moves in)" marks a configuration outside the family's previous lineup. An
unscored attempt displays its outcome and the earlier score remains eligible
for selection. The podium counts how many consecutive rounds a configuration
has held its spot. Later rounds retain their own entries so the earlier
comparisons and lineups can be read in the archive.
Imports record the day they joined the board in `publishedOn`. A backfill
keeps its original recording time and joins standings from its publication day.

## Adding a local model run

A model served on this machine (for example Qwen through OpenCode and
llama.cpp) is recorded by maid-bench as a run folder holding `run.json`, not
a `summary.json` recording. Import it with `--local-record`:

```bash
uv run python scripts/import_benchmark_run.py /path/to/run-folder \
  --local-record --model-name "Qwen4-35B-A3B"
```

The importer reads the record's hidden checks, active time, lead-session
tokens, status, and review category, and takes the board date from
`started_at`. It stops when the record's `baseline_commit` or
`timeout_seconds` differs from the board, when the record is still in
progress (null grade, time, or tokens), and when the status is not
`completed` or the review category is unknown, unless you pass `--status` and
`--review`. Quota, cost, and token override flags do not apply to local
records.

A further attempt of a model and effort that is already on the board is a
repeat attempt, not a rerun: add `--repeat`. A `--local-record` import
without it is refused when that model and effort already has a run. Every attempt of that
configuration is then stored with `attempt` set to `repeat`, the
latest recording is the board row, including when it timed out. The local
results retain every attempt, the median and the range. The board's
`latestRepeatFrom` date marks when this rule took effect. Earlier editions
used the highest-scoring completed attempt, and the December 9–10 transition round's local
comparisons use the previously published scores. `--repeat` refuses a configuration that has a replaced
(rerun) run, and an import without `--repeat` is refused once a configuration
has repeat attempts.

The runtime settings table comes from the top-level `localRuntimes` list in
`data/benchmarks-support-triage.json`, one entry per family and model with a
`summary` and `parameters` (`group`, `name`, `value`, `source`). Set `source`
to `run-record` when the run record or per-request receipts document the
value for the batch identified in the summary. Describe any different
source used for an earlier batch there. Set `source` to
`machine-config` when it comes from the benchmark machine (the model server's
service configuration, or the machine's own hardware for the GPU). Sampler
flags on the server are defaults that a client can override per request; say
so in the `summary` unless the run evidence records what the client sent. Edit the list by hand when the model file, sampler,
context size, build, or hardware changes, then re-render.

## Criteria chart presets

The buttons above the chart "Every completed run across the scoring criteria"
(Fastest, Cheapest, Top Claude, and so on) are presets generated by
`scripts/render_benchmarks_page.py`; the script in `script.js` only applies
the run list each button carries. Every preset except "All runs" shows at most
5 runs and draws only from runs at or above the quality bar: the low median of
hidden checks passed (acceptance plus robustness) among current completed
runs. The bar and the lists are recomputed on every re-render, so an imported
run can move the bar. "Cheapest" ranks by fresh tokens because USD is recorded
only for Claude Code runs. Each family on the board gets a "Top" preset,
including Qwen.

## Agent access

AI agents read the benchmark results through generated files instead of the
leaderboard page. `uv run python scripts/render_benchmarks_page.py` (and
therefore every `scripts/import_benchmark_run.py` import) rewrites all of them
from `data/benchmarks-support-triage.json`; do not edit them by hand:

| File | URL | Purpose |
| --- | --- | --- |
| `llms.txt` | `/llms.txt` | Site index for language models, with the best configuration per model |
| `benchmarks.md` | `/benchmarks.md` | Markdown summary: best per model, every current run, scoring, limits |
| `agents/benchmarks.json` | `/agents/benchmarks.json` | Versioned document: runs with composite score and rank, `best_by_model` |
| `agents/benchmarks.schema.json` | `/agents/benchmarks.schema.json` | JSON Schema for that document |

"Best" is the highest composite score among current completed runs. A run that
did not complete has `composite_score: null` and is never ranked.

Hand-written parts: `agents/index.html` (the `/agents/` page, which documents
the contracts and carries no benchmark numbers), the `Dataset` JSON-LD and
`<link rel="alternate">` tags in the head of `benchmarks/index.html`, and the
named AI crawlers in `robots.txt`. `/agents/` is deliberately not in
`sitemap.xml`; agents reach it through `llms.txt` and the footer links.

`agent-tools.js` holds two read-only tools, `get_maid_benchmarks` and
`recommend_benchmark_config`. Pages load it with a `defer` script tag. In a
browser that implements WebMCP it registers the tools through
`document.modelContext`; elsewhere it does nothing.

### MCP endpoint

`https://maidrunner.dev/api/mcp` serves the same two tools as a stateless
Streamable HTTP MCP server (POST only, JSON responses, no session). The Vercel
function `../api/mcp.mjs` wires `../server/mcp-handler.mjs` to `agent-tools.js`
and `agents/benchmarks.json`, so the endpoint answers from the document that
was deployed with the site. The handler has no runtime dependency;
`@modelcontextprotocol/sdk` is a devDependency used only by the tests as the
client. It accepts requests for `maidrunner.dev` and for the deployment's own
`VERCEL_URL` / `VERCEL_BRANCH_URL` hosts, and rejects other hosts with `421`.

Vercel builds functions from the repository's root `api/` directory next to
the `website` output directory. Tests run the function in Node but cannot
prove the Vercel build, so check a deployment after any change to `api/`,
`server/`, or `vercel.json` (replace the host with a preview host to check a
preview):

```bash
curl -sS https://maidrunner.dev/api/mcp \
  -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"recommend_benchmark_config","arguments":{"model":"fable"}}}'
```

A working deployment answers `200` with a JSON-RPC `result` whose
`structuredContent.recommendation` names a run. Other answers:

- `404`: Vercel did not build the function.
- `421`: the host is not allowed. Only `maidrunner.dev` and the deployment's
  `VERCEL_URL` / `VERCEL_BRANCH_URL` hosts are; any other alias or custom
  preview domain gets `421`.
- `401` or an HTML sign-in page: the preview is protected by Vercel
  Deployment Protection and the request never reached the function.
- `403`: the request carried an `Origin` header from another site. The
  endpoint sends no CORS headers, so web pages on other origins cannot call
  it; MCP clients that are not browsers can.

## Vercel project settings

Keep the Vercel project connected to this repository with these settings:

- Framework Preset: Other
- Root Directory: repository root (`.`)
- Build Command: empty
- Output Directory: `"website"`, declared in [`../vercel.json`](../vercel.json)
- Primary production domain: `https://maidrunner.dev/`
- Redirect domain: `www.maidrunner.dev` redirects permanently to
  `https://maidrunner.dev/`

Vercel also redirects HTTP requests to HTTPS. The expected public behavior is:

| Request | Expected result |
| --- | --- |
| `https://maidrunner.dev/` | `200` and indexable |
| `http://maidrunner.dev/` | permanent `308` redirect to the canonical URL |
| `https://www.maidrunner.dev/` | permanent `308` redirect to the canonical URL |
| `http://www.maidrunner.dev/` | permanent redirect chain ending at the canonical URL |

Configure the apex and `www` relationship in Vercel's Domains settings. Domain
redirects are deployment settings; do not duplicate them with client-side
redirects or canonicalize the apex URL to a redirecting alias.

## Google Search Console

Google Search Console reports the HTTP and `www` aliases as **Page with redirect**.
That classification is intentional: redirecting URLs are excluded while the
final HTTPS apex page is indexed. Do not request indexing or "Validate fix" for
those aliases.

When investigating a report, confirm that the affected URL redirects to
`https://maidrunner.dev/`, then inspect the final URL instead. The homepage
canonical tag, `robots.txt` sitemap declaration, and every sitemap location
must continue to use the final HTTPS apex URL.

## Retired GitHub Pages automation

The repository no longer declares GitHub Pages as a production or fallback
publisher. Do not restore `.github/workflows/deploy-website.yml`; running
Vercel and GitHub Pages in parallel creates a stale second deployment surface
and obscures which host is canonical.

Deleting the workflow does not disable GitHub Pages at the repository level.
Before release, confirm Pages is disabled under **Settings → Pages**. This
repository configuration can prevent future workflow deployments, but it
cannot enforce that external setting.

## Rendered typography tests

`tests/test_website_rendered_typography.py` renders `index.html`,
`404.html`, and `benchmarks/index.html` in headless Chromium and checks the type floor the browser
actually applies: no text below 12px, explanatory copy at 15px or larger,
tracking no tighter than -0.04em, and balanced display headings, across
phone, tablet, desktop, touch, no-JavaScript, and reduced-motion scenarios.
Install the matching browser once after `uv sync --group dev`:

```bash
uv run playwright install chromium
```

On a fresh Linux machine, add `--with-deps` if Chromium fails to launch for
missing system libraries.

The test fails rather than skips when Chromium is missing. CI installs it
before the MAID test, validation, and publish test steps.
