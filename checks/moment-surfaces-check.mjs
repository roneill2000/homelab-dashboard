// Design B item 4 audit: every moment surface (dialog, sheet, tablet modal rail, command palette)
// renders the SAME scrim and shell from the shared factory in src/moment.jsx.
// Fails if a surface hand-rolls its own scrim or shell, or the factory drifts from the spec's
// surface list. Static check - no browser needed.
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const srcJsx = readdirSync(join(root, 'src')).filter(f => /\.(jsx|mjs)$/.test(f)).map(f => join(root, 'src', f));
const momentSrc = readFileSync(join(root, 'src', 'moment.jsx'), 'utf8');

let fail = 0;
const bad = (name, detail) => { console.log('FAIL', name, detail); fail++; };

// 1. The factory exports the two helpers and the surface list.
if (!/export function scrimProps\(/.test(momentSrc)) bad('factory:scrimProps', 'missing');
if (!/export function shellProps\(/.test(momentSrc)) bad('factory:shellProps', 'missing');
const expected = ['dialog', 'sheet', 'modal-rail', 'command', 'menu', 'snackbar'];
const kinds = [...momentSrc.matchAll(/\{ kind: '([^']+)'/g)].map(m => m[1]);
for (const k of expected) if (!kinds.includes(k)) bad('factory:surface', 'missing ' + k);
if (kinds.length !== expected.length) bad('factory:surface', 'unexpected: ' + kinds.join(','));

// 2. No moment surface hand-rolls its scrim or its dialog shell.
for (const file of srcJsx) {
  if (file.endsWith('moment.jsx')) continue;
  const text = readFileSync(file, 'utf8');
  for (const m of text.matchAll(/className=\{?'m3-scrim/g)) bad('surface-scrim', file + ': ' + text.slice(m.index, m.index + 120).split('\n')[0]);
  for (const m of text.matchAll(/role="dialog"/g)) bad('surface-shell', file + ': ' + text.slice(m.index, m.index + 120).split('\n')[0]);
}

// 3. Every factory call site is in a file that imports the factory (checked below).
for (const file of srcJsx) {
  if (file.endsWith('moment.jsx')) continue;
  const text = readFileSync(file, 'utf8');
  const scrimSites = (text.match(/scrimProps\(/g) || []).length;
  const shellSites = (text.match(/shellProps\(/g) || []).length;
  console.log('  ', file.slice(root.length + 1), '- scrimProps x' + scrimSites, '- shellProps x' + shellSites);
}

// 4. The factory is imported everywhere it is used.
for (const file of srcJsx) {
  if (file.endsWith('moment.jsx')) continue;
  const text = readFileSync(file, 'utf8');
  if (/scrimProps\(|shellProps\(/.test(text)) {
    if (!/from '\.\/moment\.jsx'/.test(text)) bad('factory:import', file);
  }
}

if (fail) process.exit(1);
console.log('ok - moment surfaces share one factory');
