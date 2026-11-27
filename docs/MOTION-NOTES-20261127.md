# Motion/perf audit notes — 27 Nov 2026

Implementation of `SPEC-motion-perf-20261127.md` (items B2, O1, O2). Evidence: the agy audit at
`/mnt/share/notes/reports/agy-ui-motion-gpu-20261127/`; same harness (`audit_motion.mjs`, copied to a scratch
folder, output in `/tmp/motion-{before,after}/`), preview at 127.0.0.1:8799 only, dark, phone 412×915 dpr 3.5 and
desktop 1440×900. One capture per build to the best extent; run-to-run variance on this machine is high (the GPU
is generating in the background), so read single-switch numbers within a ±50% band.

## What changed

- **Rail (B2):** `.m3-app` no longer transitions `grid-template-columns`; `.m3-xrail` no longer transitions `width`.
  The grid and rail snap instead of re-laying out every frame. Rail content (brand, meta, counts) reveals with a
  composited 240 ms `m3-rail-in` (opacity/translateX).
- **Page switch (O1):** one entrance per switch — `withPageTransition` in `src/m3.jsx` runs at a capped 300 ms
  (was 648 ms), transform/opacity only, first few parts staggered ≤120 ms total. The CSS card entrance
  (`m3-arrive` + stagger, `m3-rise` in `m3-expressive-components.css` — a second 484 ms entrance) is removed.
  Sub-tab switches (click + popstate) use the same WAAPI entrance (no title animation), same files.
- **Ask AI expand/collapse (O2):** the WAAPI `height` + `marginBottom` animation (420/180 ms) is replaced by a
  260 ms transform/opacity settle; the 5 inner parts animate opacity/transform with a 240 ms cap and ≤120 ms delay.
- **Segmented check (O2):** `width` + `margin-right` transitions removed; the check is pinned after the label with
  constant layout, appearing with opacity + transform (280 ms).
- **Button press morph (O2):** press-related `border-radius`/`transform`/icon transitions reduced from
  423 ms (`--md-sys-motion-spring-expressive-fast-spatial-duration`) to 300 ms; the `padding` transition is removed.

Reduced motion behaviour unchanged (verified: Overview→Local AI, 1 dropped frame, 133–197 ms heading, CLS 0).

## Before → after (heading ms / dropped frames >20 ms, same harness)

Desktop 1440×900 dark — rail toggles:

| Interaction | Before | After |
| :--- | :--- | :--- |
| Collapse nav rail | 104 ms / 8 frames | 101 ms / 4 frames |
| Expand nav rail | 58 ms / 28 frames | 104 ms / 2 frames |
| Open Colours dialog | 243 ms / 19 frames | 195 ms / 9 frames |
| Close Colours dialog | 21 ms / 11 frames | 39 ms / 0 frames |
| Open larger chart dialog | 311 ms / 18 frames | 266 ms / 24 frames |

Desktop switches (the two heaviest pages first):

| Switch | Before | After |
| :--- | :--- | :--- |
| → All services | 240 ms / 15 frames | 250 ms / 10 frames |
| → Local AI | 284 ms / 14 frames | 233 ms / 20 frames |
| → Media & downloads | 198 ms / 9 frames | 189 ms / 24 frames |
| → Network & DNS | 286 ms / 20 frames | 239 ms / 8 frames |
| → Hosts & containers | 215 ms / 21 frames | 154 ms / 8 frames |
| → Storage | 155 ms / 7 frames | 211 ms / 1 frame |
| → Operations | 123 ms / 4 frames | 95 ms / 4 frames |
| → Overview | 121 ms / 6 frames | 118 ms / 3 frames |
| goBack() Operations → Storage | 78 ms / 6 frames | 115 ms / 3 frames |

Phone 412×915 dpr 3.5 dark — switches:

| Switch | Before | After |
| :--- | :--- | :--- |
| Overview (scrolled) → Services | 180 ms / 4 frames | 160 ms / 2 frames |
| Local AI Live → GPUs tab | 143 ms / 2 frames | 121 ms / 4 frames |
| More → Network & DNS | 164 ms / 2 frames | 174 ms / 4 frames |
| More → Hosts & containers | 219 ms / 1 frame | 183 ms / 1 frame |
| More → Storage | 320 ms / 1 frame | 317 ms / 1 frame |
| goBack() Timeline → Logs | 101 ms / 3 frames | 55 ms / 0 frames |
| goBack() Logs → Energy | 91 ms / 18 frames | 45 ms / 0 frames |
| goBack() Energy → Backups | 35 ms / 0 frames | 62 ms / 1 frame |

CLS is 0 in every switch and overlay on both builds. Reduced-motion heading times: 186 ms (before) → 197 ms (after).

## Not done / open

- **Item 4 (below-the-fold deferral) not implemented** — no spike shape stayed clearly worse than before once the
  duplicate entrance was removed; the residual page-switch frame counts are dominated by run-to-run variance in
  this environment (GPU generating in the background; e.g. `→ Media` ranged 6–36 frames across runs both sides).
  A below-the-fold defer would be a larger, riskier change — left for Ryan's call.
- Long tasks remain small (~50–100 ms) on heavy pages; the biggest desktop long task is ~100 ms — same size class
  as the baseline.
- The reduced-motion theme rows (m3-rail-in, check pop) are inside no-preference-independent paths; reduced-motion
  is verified by the harness as described above.

## Computed transitions after (verified live, 1440×900, dark, 27 Nov 2026)

- `.m3-app`: `transition:none` (grid snaps with the rail; no `grid-template-columns` transition)
- `.m3-xrail`: `transition:all / 0s` (no `width` transition)
- `.m3-xrail__brand/.m3-xrail__meta/.m3-xrail__count`: 240 ms `m3-rail-in` (opacity/translateX)
- `.m3-icon-btn`: `border-radius` 0.3 s, `transform` 0.3 s, `background-color` 0.285 s (no `padding`)
- `.m3-btn`/`.m3-segment` family: `border-radius` 0.3 s, `transform` 0.3 s, `background-color` 0.285 s, `box-shadow` 0.285 s
- `.m3-segment__check`: `transform` 0.28 s (opacity 0.16 s); pinned in layout (constant width, no width/margin transition)
- `.qwen-section`: `transition:all / 0s` (expand/collapse is a 260 ms transform/opacity settle, no height/margin animation)
- `.m3-nav-drawer`/`.is-sheet.open .m3-nav-drawer__item`: sheet open/close transition kept; items keep `m3-arrive` (compositing only)
- `.m3-nav-drawer`: no width/height/margin/grid-template-* transition; `.m3-app` no `grid-template-columns` transition
- `withPageTransition`: one WAAPI entrance per switch, capped 300 ms, transform/opacity, stagger capped at ~120 ms total, `fill:backwards`
- `.m3-card`/`.summary-stat`/`.panel`/`.service-card`: no CSS entrance animation (the single entrance is the WAAPI one; duplicate `m3-arrive`/`m3-rise` removed)
