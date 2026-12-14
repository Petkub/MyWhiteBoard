// Snapshot every CDN resource the app lazy-loads, so the desktop app works
// fully offline. main.cjs intercepts https:// requests and serves any URL found
// in vendor/manifest.json from disk (byte-identical URLs — no code changes in
// the web app); anything not in the snapshot goes to the network as usual.
//
// Crawls: ES modules (jsdelivr "+esm" bundles import "/npm/..." paths, static
// and dynamic) and CSS (url(...) refs: KaTeX fonts, Google Fonts woff2).
//
// usage: node vendor.mjs     (needs network once; re-run after bumping a CDN
//                             version in js/ — the seed list below must match)

import { mkdir, writeFile, rm } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT = join(HERE, 'vendor');

// Keep in sync with the CDN constants in js/ (grep "https://" js index.html).
const SEEDS = [
  'https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap', // index.html
  'https://cdn.jsdelivr.net/npm/jspdf@2.5.1/+esm',                                    // export/pdf.js
  'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.7.76/build/pdf.min.mjs',                 // import/pageImport.js
  'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.7.76/build/pdf.worker.min.mjs',
  'https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css',                    // quiz/katex.js (math editor preview)
  'https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.mjs',
  'https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/+esm',                        // cloud/supa.js (code only; sync itself needs network)
];

// Google Fonts serves woff2 + unicode-range subsets only to modern UAs.
const UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36';

const manifest = {};
const queue = [...SEEDS];
const seen = new Set();

const extOf = (type, url) =>
  /css/.test(type) ? '.css' : /javascript/.test(type) ? '.js'
    : /woff2/.test(type) || /\.woff2$/.test(url) ? '.woff2'
      : /woff/.test(type) || /\.woff$/.test(url) ? '.woff'
        : /\.ttf$/.test(url) ? '.ttf' : '';

function discover(url, type, text) {
  const found = [];
  if (/javascript/.test(type) || /\.m?js$|\+esm$/.test(url)) {
    // jsdelivr +esm: from"/npm/x@1/+esm"  import("/npm/y@2/+esm")
    for (const m of text.matchAll(/["'`](\/npm\/[^"'`\s]+)["'`]/g)) found.push('https://cdn.jsdelivr.net' + m[1]);
  }
  if (/css/.test(type)) {
    for (const m of text.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/g)) {
      if (!m[1].startsWith('data:')) found.push(new URL(m[1], url).href);
    }
  }
  return found;
}

await rm(OUT, { recursive: true, force: true });
await mkdir(join(OUT, 'files'), { recursive: true });

let bytes = 0;
while (queue.length) {
  const url = queue.shift();
  if (seen.has(url)) continue;
  seen.add(url);
  const res = await fetch(url, { headers: { 'User-Agent': UA } });
  if (!res.ok) { console.warn(`skip ${res.status} ${url}`); continue; }
  const type = (res.headers.get('content-type') || 'application/octet-stream').split(';')[0].trim();
  const buf = Buffer.from(await res.arrayBuffer());
  const file = createHash('sha1').update(url).digest('hex').slice(0, 16) + extOf(type, url);
  await writeFile(join(OUT, 'files', file), buf);
  manifest[url] = { file, type };
  bytes += buf.length;
  if (/css|javascript/.test(type) || /\+esm$|\.m?js$/.test(url)) {
    for (const u of discover(url, type, buf.toString('utf8'))) if (!seen.has(u)) queue.push(u);
  }
}

await writeFile(join(OUT, 'manifest.json'), JSON.stringify(manifest, null, 1));
console.log(`vendored ${Object.keys(manifest).length} files, ${(bytes / 1e6).toFixed(1)} MB -> ${OUT}`);
