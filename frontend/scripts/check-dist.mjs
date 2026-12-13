// CI guard: a production build must not contain the MSW mock backend or its service worker.
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const dist = fileURLToPath(new URL('../dist', import.meta.url));
const problems = [];

if (!existsSync(dist)) {
  console.error('dist/ not found: run `pnpm build` first.');
  process.exit(1);
}
if (existsSync(join(dist, 'mockServiceWorker.js')))
  problems.push('dist/mockServiceWorker.js exists');

// Markers that only appear in the MSW library or our mock code.
const MARKERS = ['mockServiceWorker', 'setupWorker', 'Mock persona', 'mock-csrf-token'];
function walk(dir) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) walk(full);
    else if (/\.(js|mjs|html|css)$/.test(name)) {
      const text = readFileSync(full, 'utf8');
      for (const marker of MARKERS)
        if (text.includes(marker)) problems.push(`${full} contains "${marker}"`);
    }
  }
}
walk(dist);

if (problems.length) {
  console.error(`Mock backend leaked into the production build:\n- ${problems.join('\n- ')}`);
  process.exit(1);
}
console.log('dist/ is clean: no mock worker, no MSW code.');
