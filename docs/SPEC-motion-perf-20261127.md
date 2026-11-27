# SPEC: snappier page switches, no layout-property animations, smooth nav rail (27 Nov 2026, Claude → pi)

Job 3 of 3 (after `SPEC-pc-awake-signal-20261127.md` and `SPEC-ui-a11y-polish-20261127.md`).
Evidence: `/mnt/share/notes/reports/agy-ui-motion-gpu-20261127/REPORT.md` §2-3 (B2, O1, O2), videos
`video-phone-dark.webm`, `video-desktop-dark.webm`, frame data `motion_audit.json`; agy's harness `audit_motion.mjs` in the same
folder (reuse it for before/after numbers, against the preview only).

The motion system is M3 Expressive (`src/m3.jsx` `withPageTransition`, `src/*.css` incl. `m3-motion.css`, tokens in
`m3-tokens.mjs`). Keep the Expressive character (springy, but quick); reduced-motion behaviour must stay as it is (currently
correct: everything off under `prefers-reduced-motion: reduce`).

1. **Desktop nav rail collapse/expand (B2, high).** `div.m3-app--large` / `nav.m3-xrail` transition `grid-template-columns`
   and `width` over 484 ms: 14 dropped frames, 317 ms max frame, 5 long tasks, CLS 0.013. Make the page grid change
   instantly (or once) and animate only composited properties (transform/opacity of the rail and its labels, e.g. a
   clip/translate reveal), <= 300 ms. Content must not reflow repeatedly during the animation.
2. **Page switch duration and double animation (O1, medium).** Each switch runs `withPageTransition` (WAAPI
   transform/opacity, 648 ms) AND `.m3-card` `m3-arrive` (648 ms CSS) with up to 360 ms stagger, ~1 s total; heavy pages
   (Storage, Network, Operations) drop 14-54 frames with 85-350 ms spikes. Target: one entrance animation per switch,
   250-350 ms, stagger capped at ~120 ms total (or none beyond the first few cards), transform/opacity only.
3. **Layout-property animations (O2, low).** Ask AI expand/collapse (`app.jsx` ~851-854, WAAPI `height` + `marginBottom`,
   420 ms) and `.m3-segment__check` (`width` + `margin-right`, 423 ms): switch to `grid-template-rows: 0fr → 1fr` or
   transform/opacity; <= 300 ms. Button press morph (423 ms `border-radius`/`transform`) may stay if smooth, but bring it to
   <= 300 ms for consistency.
4. **Heavy page work during the switch.** If spikes on Storage/Network/Operations remain after 2, find the long tasks
   (Performance trace in Playwright: `page.context().tracing` or `PerformanceObserver('longtask')` with stack via
   `performance.mark` around render) and defer non-visible work (charts below the fold) until after the transition.

Measure before and after with the same harness, phone 412×915 (dpr 3.5) and desktop 1440×900, dark: per switch heading-visible
ms, frames > 20 ms, max frame, long tasks, CLS; rail toggle numbers. Commit a short `docs/MOTION-NOTES-20261127.md` with the
table. Preview only (`python3 scripts/preview.py`, 127.0.0.1:8799); never the live dashboard; never trigger actions.

Done when: no transitions on width/height/margin/grid-template-* remain in the changed elements (list the computed
`transition` values after); numbers improved; `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits on
n100 main (`git pull --rebase n100 main` first; no AI credit). **Do not deploy**; Claude reviews (including watching the
videos) and deploys. Final message: commit hashes + the before/after table.
