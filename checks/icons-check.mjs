// Every icon name the UI asks for must resolve (through the SYMBOLS alias table) to a name in m3-icons.mjs's
// ICONS list, because only those names are requested in the Material Symbols subset. A name outside the subset
// has no ligature and renders as its own letters (audit #2 B1: smart_toy, savings, play_arrow showed as "S"/"P").
// Also checks the subset in fonts/manifest.json was built from the current ICONS list.
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { createHash } from 'node:crypto';
import { ICONS } from '../m3-icons.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const bad = [];

// Names that reach Icon as literals: <Icon name="x">, name={'a'}/ternaries,
// icon="x", icon='x', icon:{expr}, and object keys `icon: 'x'` / `icon:cond?'a':'b'`.
// Inside an expression only the ternary VALUE literals are names; comparison operands
// (state==='stale'?'sync_problem') are stripped first.
const FILES = [...readdirSync(join(root, 'src')).filter(f => /\.(jsx|mjs)$/.test(f)).map(f => `src/${f}`), 'm3-icons.mjs'].map(f => join(root, f));
const used = new Map(); // name -> first "file:line" seen
const note = (name, file, idx) => {
  if (!used.has(name)) used.set(name, `${file}:${srcLine(file, idx)}`);
};
const lineOf = (text, idx) => text.slice(0, idx).split('\n').length;
const fileText = new Map(FILES.map(f => [f, readFileSync(f, 'utf8')]));
const srcLine = (file, idx) => lineOf(fileText.get(file), idx);
const litNames = expr => {
  const stripped = expr.replace(/[=!]==?'([a-z0-9_]+)'/g, "T");
  return [...stripped.matchAll(/'([a-z0-9_]+)'/g)].map(m => m[1]);
};
for (const file of FILES) {
  const text = fileText.get(file);
  for (const m of text.matchAll(/<Icon\b[^>]*?\bname="([a-z0-9_]+)"/g)) note(m[1], file, m.index);
  // name={expr} and icon={expr}: value literals inside the braces are possible icon names.
  for (const m of text.matchAll(/<Icon\b[^>]*?\b(?:name|icon)=\{([^{}]*)\}/g)) for (const n of litNames(m[1])) note(n, file, m.index);
  // icon="x" as a JSX attribute anywhere (Button, IconButton, ListItem...), icon: 'x', and icon: ternaries.
  for (const m of text.matchAll(/\bicon="([a-z0-9_]+)"/g)) note(m[1], file, m.index);
  for (const m of text.matchAll(/\bicon=\{([^{}]*)\}/g)) for (const n of litNames(m[1])) note(n, file, m.index);
  for (const m of text.matchAll(/\bicon:\s*('?[a-z0-9_]*'?(?:\?[^,}\n]*)?)/g)) for (const n of litNames(m[1])) note(n, file, m.index);
}

// 2) The alias table in src/m3.jsx: short names map to a canonical Material Symbols name.
const m3 = fileText.get(join(root, 'src/m3.jsx'));
const aliases = new Map();
for (const m of m3.matchAll(/export const SYMBOLS=\{([^}]*)\}/g))
  for (const p of m[1].matchAll(/([a-z0-9_]+):'([a-z0-9_]+)'/g)) aliases.set(p[1], p[2]);
const iconSet = new Set(ICONS);
for (const [k, v] of aliases) if (!iconSet.has(v)) bad.push(`alias ${k} -> ${v}: ${v} is not in ICONS`);

// 3) Every used name must resolve into the subset.
for (const [name, where] of used) {
  const canonical = aliases.get(name) || name;
  if (!iconSet.has(canonical)) bad.push(`${name} (${canonical}) used at ${where} is not in ICONS`);
}

// 4) The bundled subset must match the current ICONS list (same rule build.mjs enforces).
const manifest = JSON.parse(readFileSync(join(root, 'fonts/manifest.json'), 'utf8'));
const hash = createHash('sha256').update([...new Set(ICONS)].sort().join(',')).digest('hex');
if (manifest.icons_hash !== hash) bad.push(`fonts/manifest.json subset (${manifest.icons_hash.slice(0, 12)}...) was built for a different ICONS list; run node fonts/fetch-fonts.mjs`);

if (bad.length) {
  for (const b of bad) console.log('FAIL ' + b);
  console.log(`icons-check: ${bad.length} problem(s), ${used.size} icon names scanned`);
  process.exit(1);
}
console.log(`PASS icons-check: all ${used.size} icon names resolve to names in the bundled Material Symbols subset (${ICONS.length} icons)`);
