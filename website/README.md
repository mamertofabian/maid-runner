# Website deployment

The MAID Runner website is a dependency-free static site deployed by Vercel.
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
