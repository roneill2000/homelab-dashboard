# SPEC: Overview "All clear" card feels unfinished (27 Nov 2026, Claude → pi)

Ryan (phone screenshot, dark theme, 412 px): "This still feels incomplete to me, I don't know why."
Scope: only the calm state of the Overview health card (`isCalm` branch in `src/app.jsx`, the `ov-hero--calm` section with
`.ov-strip__stats`; CSS `src/m3-expressive-components.css` ~708-725). The attention/stale states stay as they are.
Run after `SPEC-ui-audit-followups-20261127.md` if that is still in progress. One commit (or two: markup, then styles).

## Why it reads as unfinished (Claude's diagnosis)
1. **The header stops halfway.** Calm shows only the glyph and "All clear" (title-medium on phone, muted), with empty space
   to the right and nothing under it: no word on what "clear" covers or when it was checked. The attention state has a
   supporting line (`ov-hero__sub`); calm has none.
2. **Numbers without meaning.** "Devices 29", "Logs 24h 7": nothing says whether that is normal. Four different value
   kinds (ratio, count, word, count). Label far left, value far right, nothing below: each tile reads like an empty form row.
3. **Tiles look like holes.** In dark theme the tiles are near-black on the teal card, so they read as empty slots cut out of
   the card rather than content on it.

## Changes
1. **Headline + one supporting line.** "All clear" at full contrast (`on-primary-container`) and one size up from today on
   phone (title-large) and desktop (headline-small). Under it one short line, e.g. `Everything reachable · checked 9:51`
   (time of the newest fresh reading; existing `lastRead`-style helper or the telemetry timestamp). Keep `bkPending` /
   `bkUnknown` wording for those states. The soft issue chips stay, below that line.
2. **Tiles: label, value, context.** Stack each tile: small label on top, value below, then one short context line in
   `on-surface-variant`. Use data already in the payload; if a field doesn't exist, pick the closest honest phrase and say
   in the commit message what you used:
   - Services `27/27` → "all reachable" (or "N down").
   - Devices `29` → "on the network" (or "N new today" if NetAlertX's payload gives new/unknown devices).
   - DNS `Protected` → blocked share or queries today if the Pi-hole payload has them, else "both Pi-holes" / "1 of 2".
   - Logs 24h `7` → what the 7 are, e.g. "warnings, none new" or "N errors" (from the syslog-monitor data the Logs page
     already reads); "quiet" at 0.
   Keep each tile one button (same targets/navigation as today), >= 48 px on phone, accessible name = label + value +
   context.
3. **Tile surface.** Replace the near-black tile background with a lighter tint of the card in both themes (e.g.
   `color-mix(in srgb, var(--md-sys-color-on-primary-container) 10-14%, transparent)` or a surface-container token that is
   lighter than the card in dark theme), keeping >= 4.5:1 text contrast. Hover/pressed states a step brighter.
4. **Size.** The card may grow (today ~80 px header + 2 tile rows); target <= ~260 px tall at 412 px so Quick actions stay
   on the first screen of a Pixel. Desktop: four tiles in one row.

Do not change other Overview sections, the attention/stale card, or the data sources. No new API fields.

## Evidence and checks
Before/after screenshots at 412×915 (dpr 3.5) and 1440×900, dark and light, committed under
`docs/shots/overview-calm-20261127/` (small PNGs). Report the measured card height and the tile text contrast ratios.
Extend `checks/` (e.g. `ui-smoke`): calm card has a supporting line, each tile has a non-empty context line, tiles >= 48 px
at 412 px. Preview only (`python3 scripts/preview.py`, 127.0.0.1:8799), never the live dashboard, never trigger actions.

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits pushed to n100 main
(`git pull --rebase n100 main`, `git push n100 main`, `git status` up to date; no AI credit). **Do not deploy**; Claude
reviews (screenshots included) and deploys. Final message: commit hash(es), what each tile's context line shows and from
which field, card height, contrast numbers.
