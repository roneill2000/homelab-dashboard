# SPEC B: design pass, one design system (27 Nov 2026, Claude → pi)

Source: agy Neon design review `/mnt/share/notes/reports/agy-ui-design-review-20261127/REPORT.md` (items #2, #4, #8,
#9; cohesion inventory §2 and `cohesion_inventory.json`; side-by-side board `mockups/02_cohesion_mismatches.png`).
Ryan approved. Run **after** spec A (`SPEC-design-A-layout-20261127.md`) has merged. Report #7 (Storage master-detail)
is deliberately not in this spec. Goal: the app reads as one design generation (M3 Expressive tonal), not three
(1 px outlined boxes, M3 baseline, Expressive). No new colours or fonts; keep the calm Overview card and the existing
motion character. One commit per numbered item.

1. **Surfaces (report #2).** Three borderless tiers: canvas = `surface`; primary cards, grouped tables and summaries
   (`.panel`, `.m3-card`, `.page-summary`, `.ai-task`, `.service-list`, `.fleet-table`, `.drive-list`, `.network-map`)
   = `surface-container`, no border, 20 px radius (28 px only for the Overview hero and dialogs); nested tiles, rows and
   fields = `surface-container-high`, no border, 16 px (pill for single-line search). Fix the light-theme inversion
   (plain `.panel` cards currently heavier than featured ones: `m3-expressive-components.css` ~197). Remove the
   remaining 1 px outlines (`.network-map > a`, `.ip-square`, `.copy-ip`, `.fleet-table`, `.drive-list`,
   `.readiness-table`, `.capacity-forecast`); empty notes sit directly in their card (no card-in-card on Local AI →
   History). Text fields: one filled rounded style everywhere (Media's 4 px outlined field is the odd one out).
2. **Switchers (report #4).** Three patterns only: `.page-tabs` for URL sub-pages; one `<Segmented>` for modes/views
   (with a `compact` variant without the check for short labels like 15m/1h/6h/24h); `button.m3-chip` filter chips for
   collection filters and toggles. Retire `.segments`, `.emon-tabs`, `.qwen-homelab`. On phone, Services and Timeline
   filter chips sit in one horizontally scrolling row with an edge fade instead of wrapping into two tall rows.
3. **Numbers, units, charts (report #8).** One shared formatter module: RAM/VRAM in binary MiB/GiB (>= 1,024 MiB shown
   as GiB), disks in decimal MB/GB/TB, one space before units (`40 °C`, `15.2 GiB`), one relative-time helper (no
   "1 h 0 min"), one token-count style. Energy's 30-day bars get tap/focus readouts like `Chart` (no `title`-only
   tooltips); Storage chart labels capitalised (`Read`, `Write`); the chart dialog opens in "Fit to data" when the peak is
   under ~15 % of the full scale; progress-bar fill 650 ms → ~300 ms.
4. **Motion and affordances (report #9).** Replace `morph()`'s full-page `startViewTransition` (Storage disk / Network
   host pick; the 4-7 dropped frames both audits found) with a local ~240 ms opacity/translate refresh of the detail
   card. Two motion tiers: fast 260-300 ms (presses, segment settle, icon morphs, card hover, in-page updates) and default
   360-400 ms (sheets, dialogs, modal rail, which today snaps open on tablet). One breathing speed for live dots. Pinned
   stars filled when pinned (`filled={favorite}` ~app.jsx:240); Media's "Library queue" tile is not a hidden external
   link (Readarr is in Quick launch); `chevron_right` on every in-app navigable row. Reduced motion stays all-off.

Evidence: for each item a before/after screenshot set (phone + desktop, dark + light) under
`docs/shots/design-B-20261127/`; for 1 and 2 re-run agy's inventory script (`capture_review.mjs` in the report folder) or
your own equivalent and report the variant counts before/after (target: 3 surface recipes, 3 switcher patterns, 1 text
field style); for 4 the frame data for Storage disk / Network host picks (before/after, desktop + phone). Use
`/mnt/share/notes/reports/agy-ui-every-click-2-20261127/audit_animations.mjs` for motion numbers. While working run only
the checks you touched (`node checks/run-checks.mjs <name>`); full `npm run check` once per item before its commit.
Preview only; never trigger real actions.

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits pushed to n100 main
(`git pull --rebase n100 main`, `git push n100 HEAD:main`; if refused, report, never force; never remove the worktree you
are in; no AI credit). **Do not deploy.** Final message: commit hashes, what each changes, before/after variant counts
and frame numbers, screenshot folder.
