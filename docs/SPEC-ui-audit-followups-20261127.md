# SPEC: UI follow-ups from the every-click audit (27 Nov 2026, Claude → pi)

Evidence: `/mnt/share/notes/reports/agy-ui-every-click-20261127/REPORT.md` §4 (B1-B6), per-interaction records in
`interactions.json`, screenshots in `shots/`, agy's harness `click_runner.mjs` / `click_helpers.mjs` (reuse it for
before/after, preview only). Line numbers below are from agy's read of `src/app.jsx` at `0771781`; check them.
One commit per item. Keep changes small; no visual redesign.

1. **Failed confirm dialogs (B1, medium).** When the POST fails, `Pause DNS`, `Clear alerts` (dialog `action`, ~1617) and
   `Snooze alerts` (`snoozeFor`, ~1587) leave the dialog open, focus drops to `body`, and the error snackbar renders inside
   `#root`, which `Dialog` (`m3.jsx` ~293) has made `inert` behind the scrim, so the error can't be seen. Make them behave
   like `Sleep PC` / `Pause AI`: close the dialog on failure, show the snackbar, return focus to the button that opened it.
   (In the preview every POST is 405, so the failure path is easy to exercise.)
2. **First sub-tab click loses focus (B5 rest, medium).** Back now works, but the first click into Local AI → GPUs /
   History or Operations → Energy still leaves focus on `body`: `pageLoading` (~1577, `missingSlice`) swaps the page for
   `PageSkeleton`, unmounting `PageTabs` while the focus effect runs. Focus the selected tab once it is mounted again
   (e.g. retry after the skeleton is gone), still never on first page load or data refreshes.
3. **Wrong "PC offline" wording (B6, low).** Local AI "Recorded benchmarks · from the last time the PC was online" (~349,
   `!live`) shows while an engine is loaded, and `AskQwen`'s `pcOff` (~792) ignores `ink`/`kv`. Use the new
   `storage.ai.pc` signal (fallback: any engine fresh) for both.
4. **A310 "Unavailable" on Local AI → GPUs (B3 = old B4, medium).** `/api/storage` `gpu.latest.online: false`
   (`observed_at: null`) while Energy reports the Arc A310 at 12.3 W measured. Find why the Unraid GPU probe reports
   offline (backend; read-only on Unraid) and fix it, or, if the source is really gone, show the reason instead of a bare
   "Unavailable". Say which it was.
5. **Phone touch targets < 48 px (B4, low)** at 412 px: Hosts → Updates `a.update-detail__link` ("Open Unraid Docker",
   150×44) and `summary.update-group__title` ("Up to date", "Skipped", 348×44); Storage + Operations → Backups inline
   `button.text-button.inline` ("Media & downloads", hit area 44). Same approach as the hero stats (min-height or hit area
   under `max-width: 599px`, desktop look unchanged).
6. **Focus lost after Unpin / Clear filters / busy submits (B5, low).** Unpin on Overview + Services (~1611) → focus the
   next card's pin button (or the list heading if none); Services empty-state "Clear filters" (~1654) → the search input;
   `Check for updates`, Ask AI submit, Downloads search submit (~1809, 820, 1985) blur to `body` when `disabled={busy}` →
   keep focus (e.g. `aria-disabled` + ignore clicks while busy, or refocus when busy clears).

Not in scope: `morph()` view-transition frame drops on Storage/Network rows (opinion, leave).

Tests: extend `checks/` for 1 (failed action closes the dialog, snackbar visible and not inside an inert node, focus on
the opener), 2 (focus on the selected tab after a first-visit click), 5 (computed height >= 48 at 412 px) and 6 (focus
target after Unpin / Clear filters). Browser tests use the preview (`python3 scripts/preview.py`, 127.0.0.1:8799) only,
never the live dashboard; never trigger real actions.

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits **pushed to n100 main**
(`git pull --rebase n100 main` first, then `git push n100 main` and check `git status` says up to date; no AI credit).
**Do not deploy**; Claude reviews and deploys. Final message: commit hashes, what each fixes, and for item 4 the cause.
