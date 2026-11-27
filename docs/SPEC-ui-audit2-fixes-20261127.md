# SPEC: fixes from the every-click audit #2 (27 Nov 2026, Claude → pi)

Evidence: `/mnt/share/notes/reports/agy-ui-every-click-2-20261127/REPORT.md` §5 (B1-B11): exact repro, file:line,
screenshots under `visual/` and `states/`, data in `interactions.json` / `states_audit.json` / `visual_audit.json`. agy's
harness (`run_click_audit_v2.mjs`, `audit_states_mocks.mjs`, `lib_common.mjs`) is in the same folder: reuse it for
before/after, preview only. Line numbers are agy's at `f9d05f4`; check them. Claude verified B1, B2, B5 in code.

**Process (learned from the last two sessions):** commit each item as soon as it passes (rebuild `index.html` + bundle in
that commit) instead of splitting a combined diff at the end; never remove the worktree you are working in (leave cleanup
to Claude); if the push is refused, report it, never force.

1. **Missing icons (B1, medium).** `smart_toy` (AgentsQueue header), `savings` and `play_arrow` (Pause AI dialog +
   banner) are not in `m3-icons.mjs`, so they render as the letters "S" / "P". Add them to the icon list and rebuild the
   subset font (`node fonts/fetch-fonts.mjs`), or map to icons already in the set. Check every other icon name used in
   `src/` is in the set (a small check in `checks/` that fails on an unknown name would stop this class of bug).
2. **Updates endless skeleton (B2, medium).** `GET /api/updates` 500/timeout leaves Hosts → Updates on a skeleton forever
   (`catch{}` ~app.jsx:1546). Keep an error state and show a warning notice with a retry path.
3. **Phone navigation bounce (B5, medium).** The 400 ms `progBackAtRef` guard (~app.jsx:1150-1167) sends any popstate
   within 400 ms of closing an overlay (More sheet, MenuSelect, dialogs) back with `history.forward()`, so choosing a page
   right after closing a menu bounces back (repro in the report: overview→services, services→ai, storage→ops/backups,
   ops/logs→ops/timeline). Only undo the pop that the overlay close itself caused (match the expected entry / state), never
   a user navigation. Keep the original purpose (no double Back after closing an overlay).
4. **Local AI featured card contrast, dark (B3, medium).** `.ai-model.is-featured` badge 3.76:1, role/facts 3.94:1
   (on-primary-container + opacity .85/.88, ~m3-expressive-components.css:547-551). Same fix as the calm card in
   `f9d05f4`: on-surface for the heading, on-surface-variant for badge/role/facts, no extra opacity. >= 4.5:1 both themes.
5. **Timeline layout shift (B4, medium).** CLS 0.10 desktop / 0.40 phone when `AgentsQueue` grows from a one-line
   "Collecting…" to ~300 px above `<Timeline/>` (~app.jsx:190). Reserve its height while loading, or keep the last result
   in module scope like `lastEvents` (~215). Target CLS < 0.02.
6. **Services last-card pin focus (B6, low).** Pinning/unpinning the last card in a `.service-list` group still drops
   focus to `body`: `closest()` stops at the inner list, and the fallback selector `.service-directory .section-heading h2`
   does not exist (`serviceDirectory` is a bare Fragment). Step across groups and give the fallback a real target.
7. **Engine monitor while the PC is asleep (B7, low).** Empty 300 px left column (`.emon-grid` with no gpu/system) and
   `Pause AI · Free VRAM` still enabled beside `Wake PC`. Collapse the grid when there is no side data; disable or hide
   Pause AI when the PC is offline and AI isn't already paused.
8. **VRAM hint cut off on phone (B8, low).** `.gpu-memory .vram-hint` is nowrap + ellipsis (~m3-expressive-components.css:803);
   let it wrap.
9. **Network map says the gaming PC is offline while it is awake (B9, low).** `ip_matrix` entry for .12 is
   `online:false` while `ai.pc.online` is true. Find why the backend probe reads it down (likely ICMP/port choice; read-only
   check from LXC 104) and fix the probe, or use the `ai.pc` signal for the .12 row. Say which and why.
10. **Silent panel failures (B10, low).** `/api/ai/monitor` 500 makes the Engine monitor vanish (its catch sets `null`, so
    the "No data" branch ~app.jsx:686 never renders): set an error object. Downloads: show a small source note when
    `/api/downloads` and `/api/debrid` both fail. Check `/api/ai/live` and `/api/ai/queue` the same way.
11. **Polish (B11, low).** Stale GPU metric units drop to 3.68:1 (don't stack extra opacity on `.gpu-metrics em` when
    stale); Fleet filter placeholder clips at 1440 px (widen the field or shorten to "Filter guests…").

Tests: a failing-first check per item where a browser check fits (1, 2, 3, 5, 6, 7, 10), contrast numbers for 4 and 11,
`page.route` GET mocks for the error states. Preview only (`python3 scripts/preview.py`, 127.0.0.1:8799), never the live
dashboard, never trigger actions. Known preview artifact: the A310 card reads Unavailable there (no token on Proxmox).

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits pushed to n100 main (`git pull
--rebase n100 main`, `git push n100 HEAD:main`, `git status` up to date; no AI credit). **Do not deploy**; Claude reviews
and deploys. Final message: commit hashes, what each fixes, the B9 cause, before/after numbers for 3, 4, 5.
