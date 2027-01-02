"""Disposable SvelteKit acceptance fixtures for a MAID Runner checkout."""

import json

import yaml

from maid_runner.core.manifest import prepend_manifest_header


def pricing_leaf_project(scenario: str) -> dict[str, str]:
    """Render the independent five-file NodeNext package, without installing tools."""
    if scenario not in ("correct", "exclusive"):
        raise ValueError("Unknown leaf pricing scenario")
    op = ">" if scenario == "exclusive" else ">="
    contract = dict(
        domains=dict(subtotal=dict(min=0, max=150)),
        ensures=[
            dict(
                id="payable",
                expression="(member and subtotal >= 100 and result == subtotal - 10) or "
                "((not member or subtotal < 100) and result == subtotal)",
            )
        ],
    )
    declaration = _price_declaration()
    declaration["contract"] = contract
    test = "tests/pricing.test.ts"
    plan = dict(
        schema="2",
        type="feature",
        goal="Reduce member prices by 10 from subtotal 100",
        files=dict(
            create=[dict(path="pricing.ts", artifacts=[declaration])], read=[test]
        ),
        validate=["npx vitest run " + test],
    )
    options = dict(
        module="NodeNext",
        moduleResolution="NodeNext",
        target="ES2022",
        strict=True,
        types=[],
        skipLibCheck=True,
    )
    return {
        "package.json": json.dumps(
            dict(
                type="module",
                private=True,
                devDependencies=dict(typescript="5.9.3", vitest="4.1.7"),
            )
        ),
        "tsconfig.json": json.dumps(
            dict(files=["pricing.ts"], compilerOptions=options)
        ),
        "manifests/pricing.manifest.yaml": prepend_manifest_header(
            yaml.safe_dump(plan, sort_keys=False)
        ),
        "pricing.ts": f"""export function price(subtotal: number, member: boolean): number {{
  return member && subtotal {op} 100 ? subtotal - 10 : subtotal;
}}
""",
        test: """import { expect, test } from 'vitest';
import { price } from '../pricing';

test('subtotal and membership', () => {
  expect(price(99, true)).toBe(99);
  expect(price(101, true)).toBe(91);
  expect(price(100, false)).toBe(100);
});
""",
    }


def _price_declaration():
    return dict(
        kind="function",
        name="price",
        args=[
            dict(name="subtotal", type="number"),
            dict(name="member", type="boolean"),
        ],
        returns="number",
    )


def sveltekit_pricing_project(scenario: str) -> dict[str, str]:
    """Stage a canonical leaf and a static Kit consumer for an offline comparison."""
    from pathlib import Path

    if scenario not in ("correct", "exclusive", "divergent"):
        raise ValueError("Unknown SvelteKit pricing scenario")
    leaf = pricing_leaf_project("exclusive" if scenario == "exclusive" else "correct")
    root = Path(__file__).resolve().parents[1] / "tests/fixtures/sveltekit-pricing"
    files = {"src/lib/" + k: v for k, v in leaf.items()}
    for key in ("package.json", "package-lock.json"):
        files[key] = (root / key).read_text()
    adjustment = " + (n === 100 && m ? 1 : 0)" if scenario == "divergent" else ""
    return {
        **files,
        ".gitignore": "node_modules/\n.maid/\n.svelte-kit/\nbuild/\n",
        "tsconfig.json": json.dumps(
            {
                "extends": "./.svelte-kit/tsconfig.json",
                "compilerOptions": {"strict": True},
            }
        ),
        "svelte.config.js": """import adapter from '@sveltejs/adapter-static';
export default { kit: { adapter: adapter() } };
""",
        "vite.config.js": _KIT_CONFIG,
        "vitest.config.ts": "export default { test: { testTimeout: 75000, reporters: ['verbose'], silent: false } };\n",
        "src/app.html": """<!doctype html>
<html lang="en"><head><meta charset="utf-8">%sveltekit.head%</head>
<body><div>%sveltekit.body%</div></body></html>
""",
        "src/lib/server/discount.ts": """import { price } from '$lib/pricing';

export function discount(n: number, m: boolean): number {
  return price(n, m)"""
        + adjustment
        + """;
}
""",
        "src/routes/+page.server.ts": """import { discount } from '$lib/server/discount';

export const prerender = true;
export function load() {
  const rows = [];
  for (let n = 0; n <= 150; n++) {
    for (const m of [false, true]) {
      rows.push([n, m, discount(n, m)]);
    }
  }
  return { rows };
}
""",
        "src/routes/+page.svelte": """<script>
  let { data } = $props();
  function prices(rows) {
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 3 || !Number.isSafeInteger(row[0]) ||
          Object.is(row[0], -0) || typeof row[1] !== 'boolean') throw Error('invalid rows');
      if (!Number.isSafeInteger(row[2]) || Object.is(row[2], -0)) throw Error('invalid price');
    }
    return JSON.stringify(rows);
  }
</script>
<h1>Member prices</h1>
<pre id="prices">{prices(data.rows)}</pre>
""",
        "tests/kit.test.ts": _KIT_COMPARISON,
    }


_KIT_CONFIG = """import { sveltekit } from '@sveltejs/kit/vite';
import { resolve } from 'node:path';
import { writeFileSync } from 'node:fs';

export default {
  plugins: [sveltekit(), {
    name: 'check-server-price-import',
    generateBundle(_, bundle) {
      // This deliberately tiny fixture has exactly four application modules.
      // Check emitted server and client chunks, including dynamic entries.
      const expected = new Set(['lib/pricing.ts', 'lib/server/discount.ts',
        'routes/+page.server.ts', 'routes/+page.svelte'].map(name => resolve('src', name)));
      for (const chunk of Object.values(bundle)) {
        for (const id of Object.keys(chunk.modules ?? {})) {
          if (id.startsWith(resolve('src') + '/') && !expected.has(id)) {
            this.error('unexpected pricing source');
          }
        }
      }
      const helper = this.getModuleInfo(resolve('src/lib/server/discount.ts'));
      if (!helper) return;
      const route = this.getModuleInfo(resolve('src/routes/+page.server.ts'));
      const included = new Set(Object.values(bundle).flatMap(chunk => Object.keys(chunk.modules ?? {})));
      const imports = route?.importedIds.filter(id => id !== 'node:fs');
      if (route?.dynamicallyImportedIds.length || helper.dynamicallyImportedIds.length ||
          imports?.length !== 1 || imports[0] !== helper.id ||
          !included.has(helper.id) || !included.has(resolve('src/lib/pricing.ts'))) {
        this.error('unexpected pricing source');
      }
      const actual = helper.importedIds;
      if (actual.length !== 1 || actual[0] !== resolve('src/lib/pricing.ts')) {
        this.error('unexpected pricing source');
      }
      writeFileSync('server-input.json', JSON.stringify(actual));
    }
  }]
};
"""


_KIT_COMPARISON = r"""import { expect, test } from 'vitest';
import { cpSync, mkdtempSync, readFileSync, rmSync, readdirSync, lstatSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

const inputs = ['src', 'package.json', 'package-lock.json', 'tsconfig.json',
                'vite.config.js', 'svelte.config.js', 'vitest.config.ts', 'tests'];
function fingerprint(base: string) {
  const hash = createHash('sha256');
  function add(name: string) {
    const path = join(base, name);
    const stat = lstatSync(path);
    if (stat.isDirectory()) {
      for (const file of readdirSync(path).sort()) add(join(name, file));
    } else {
      if (!stat.isFile()) throw Error('unexpected build input');
      hash.update(JSON.stringify([name, stat.size])).update(readFileSync(path));
    }
  }
  inputs.forEach(add);
  const versions = JSON.parse(readFileSync(join(base, 'package.json'), 'utf8')).devDependencies;
  for (const [pkg, version] of Object.entries(versions)) {
    const dir = join('node_modules', pkg);
    const installed = JSON.parse(readFileSync(join(base, dir, 'package.json'), 'utf8'));
    if (installed.version !== version) throw Error('wrong tool version');
    add(dir);
  }
  hash.update(process.version);
  return hash.digest('hex');
}

function execute(cwd: string, label: string, args: string[]) {
  const run = spawnSync(process.execPath, args, {
    cwd, timeout: 30000, maxBuffer: 1024 * 1024, encoding: 'utf8'
  });
  if (run.error || run.status !== 0) {
    throw Error(label + ' failed: ' + String(run.stderr).slice(-2400));
  }
  return run.stdout;
}

test('compare the standalone price to Kit prerender', () => {
  const work = mkdtempSync(join(tmpdir(), 'maid-prices-'));
  const original = process.cwd();
  try {
    const before = fingerprint(original);
    for (const name of [...inputs, 'node_modules']) {
      cpSync(name, join(work, name), { recursive: true, verbatimSymlinks: true,
        filter: path => !/(^|\/)\.vite(-temp)?(\/|$)/.test(path) });
    }
    if (fingerprint(work) !== before) throw Error('inputs changed during staging');
    const leaf = join(work, 'src/lib');
    const output = join(work, 'standalone');
    const listed = execute(leaf, 'standalone compile',
      [join(work, 'node_modules/typescript/bin/tsc'), '--listFiles', '--outDir', output]);
    const files = listed.trim().split(/\r?\n/).filter(name =>
      !name.startsWith(join(work, 'node_modules/typescript/lib') + '/'));
    expect(files, 'standalone compiler inputs').toEqual([join(leaf, 'pricing.ts')]);
    const url = pathToFileURL(join(output, 'pricing.js')).href;
    const values = JSON.parse(execute(work, 'standalone execution', [
      '--input-type=module', '-e', [
        "const { price } = await import(process.argv[1]);",
        "const results = [];",
        "for (let n=0;n<=150;n++) for (const m of [false,true]) {",
        "  const p = price(n,m);",
        "  if (!Number.isSafeInteger(p) || Object.is(p,-0)) throw Error('invalid price');",
        "  results.push(p);",
        "}",
        "console.log(JSON.stringify(results));"
      ].join('\n'), url
    ]));
    execute(work, 'Kit build', ['node_modules/vite/bin/vite.js', 'build']);
    const source = readFileSync(join(work, 'server-input.json'), 'utf8');
    if (source !== JSON.stringify([resolve(leaf, 'pricing.ts')])) throw Error('wrong pricing source');
    const html = readFileSync(join(work, 'build/index.html'), 'utf8');
    const payload = [...html.matchAll(/<pre id="prices">([^<]+)<\/pre>/g)];
    if (payload.length !== 1) throw Error('invalid rows');
    const rows = JSON.parse(payload[0][1]);
    if (!Array.isArray(rows) || rows.length !== 302 || values.length !== 302) throw Error('invalid rows');
    const seen = new Set<number>();
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 3) throw Error('invalid rows');
      const [n,m,p] = row;
      const key = 2*n + Number(m);
      if (!Number.isSafeInteger(n) || Object.is(n,-0) || n < 0 || n > 150 ||
          typeof m !== 'boolean' || seen.has(key)) throw Error('invalid rows');
      seen.add(key);
      if (!Number.isSafeInteger(p) || Object.is(p,-0)) throw Error('invalid price');
      expect(p, 'price mismatch').toBe(values[key]);
      expect(p, 'price rule').toBe(n - (m && n >= 100 ? 10 : 0));
    }
    if (before !== fingerprint(original) || before !== fingerprint(work)) throw Error('inputs changed');
    expect(seen.size).toBe(302);
    console.log('302 prices matched');
  } finally {
    rmSync(work, { recursive: true, force: true });
  }
});
"""


def sveltekit_impact_manifests() -> dict[str, str]:
    """Root approvals for the ordinary provider and its separate build consumer."""
    price = "src/lib/pricing.ts"
    test = "src/lib/tests/pricing.test.ts"
    provider = dict(
        schema="2",
        type="feature",
        goal="Keep ordinary pricing behavior stable",
        files=dict(
            create=[dict(path=price, artifacts=[_price_declaration()])], read=[test]
        ),
        validate=["npx vitest run " + test],
    )
    wiring = {
        "src/lib/server/discount.ts": "Expose shared pricing only to the server route.",
        "src/routes/+page.server.ts": "Compute the bounded prices during prerender.",
        "src/routes/+page.svelte": "Project the server values into the static page.",
        "vite.config.js": "Use Kit production transforms and check the server graph.",
        "svelte.config.js": "Emit the static site for the comparison.",
        "vitest.config.ts": "Keep the outer test independent of framework configuration.",
    }
    consumer = dict(
        schema="2",
        type="feature",
        goal="Compare Kit prices to the standalone build",
        files=dict(
            scope=[dict(path=k, reason=v) for k, v in wiring.items()],
            read=[
                price,
                "tests/kit.test.ts",
                "src/app.html",
                "package.json",
                "package-lock.json",
                "tsconfig.json",
                "src/lib/package.json",
                "src/lib/tsconfig.json",
            ],
        ),
        validate=["npx vitest run tests/kit.test.ts"],
    )
    return {
        f"manifests/{name}.manifest.yaml": prepend_manifest_header(
            yaml.safe_dump(data, sort_keys=False)
        )
        for name, data in (("provider", provider), ("consumer", consumer))
    }
