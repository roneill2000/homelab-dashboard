# SPEC: focus on sub-tab switches, phone touch targets, GPU units, CPU name, idle polling (27 Nov 2026, Claude → pi)

Job 2 of 3 (after `SPEC-pc-awake-signal-20261127.md`, before `SPEC-motion-perf-20261127.md`).
Evidence + screenshots/videos: `/mnt/share/notes/reports/agy-ui-motion-gpu-20261127/REPORT.md` (B3, B5, B6, O3, O4).
Each item is its own commit. Keep changes small; no visual redesign.

1. **Focus on sub-tab change (B5, medium).** Clicking Local AI → GPUs / History or Operations → Energy leaves
   `document.activeElement` on `body`; Back (`popstate`) through Operations sub-tabs leaves focus on the previously clicked
   tab (`button#tab-timeline`). Fix: on any sub-tab change, including hash/popstate-driven ones, focus the newly selected
   `[role="tab"][aria-selected="true"]` (do not steal focus on first page load or on live data refreshes). Page-level
   switches already focus `h1.m3-page-header__title`: keep that.
2. **Overview hero stat buttons 44 px on phone (B6, low).** `.ov-strip__stats .summary-stat` measured 173×44 at 412 px wide.
   Make the touch target >= 48 px under `@media (max-width: 599px)` (min-height or an `::after` hit area) without changing
   the look on desktop.
3. **GPU units on Local AI → GPUs (B3, medium).** `PcGpuPanel` VRAM meter shows GiB (`14.9 / 15.9 GiB`) while the chart
   under it shows MiB (`0 / 8,152 / 16,303 MiB`). Use GiB for the chart too (one decimal; axis 0 / 8 / 15.9). Also add a
   short hint (title/tooltip or small caption) on VRAM that it is the exporter's NVML reading, which runs ~300 MiB above
   `nvidia-smi` (reserved memory). Do not change the exporter.
4. **CPU name (O4, low).** Engine monitor → System card shows `Intel64 Family 6 Model 198 Stepping 2, GenuineIntel`. Show a
   friendly name: map in the frontend (known string → "Intel Core Ultra 7 265KF"), or if the exporter payload has a brand
   field use that; do not change the PC exporter in this job.
5. **Idle polling on Local AI (O3, low).** Local AI makes ~98 GET/min while idle (`/api/ai/live` and `/api/ai/monitor` 30/min
   each). When the GPU is idle (no engine generating, queue empty) poll each every 6 s instead of 2 s; return to 2 s as soon
   as generation starts or the queue has a holder, and immediately on user action (Ask, engine switch). Hidden tab:
   keep existing behaviour (check it pauses). Verify with a Playwright count over 2 minutes before/after.

Tests: extend the Playwright checks where they exist (`checks/`) for 1 and 2 (focus target after a sub-tab click and after
`goBack()`; computed height >= 48 at 412 px); unit/logic tests for 5 if the poll interval is a pure function.
Browser tests must use the preview (`python3 scripts/preview.py`, 127.0.0.1:8799), never the live dashboard; never
trigger actions.

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits on n100 main (`git pull --rebase n100
main` first; no AI credit in messages). **Do not deploy**; Claude reviews and deploys. Final message: commit hashes, what
each fixes, before/after numbers for 2 and 5.
