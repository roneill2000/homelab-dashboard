# SPEC A: design pass, high-value layout (27 Nov 2026, Claude → pi)

Source: agy Neon design review `/mnt/share/notes/reports/agy-ui-design-review-20261127/REPORT.md` (items #1, #3, #5,
#6, #10; screenshots in `shots/`, mock-ups `mockups/01_local_ai_proposal.png`, `03_overview_phone_proposal.png`,
`04_logs_and_storage_proposal.png`). Ryan approved these; spec B (design system) follows after this one.
Run **after** `SPEC-retire-strata-flash-20261127.md` has merged (it removes the Ask box Flash option and Strata entries
that these screens show). Phone (412 px, Pixel) is the primary target; desktop (1440 px) must stay good. Keep the M3
Expressive look; no new colours or fonts. One commit per numbered item.

1. **Local AI, task-first (report #1).**
   - Sub-tabs become `Chat & Ask | Monitor | GPUs | History`. The Engine monitor moves to `Monitor` and is not mounted on
     the other tabs (today it fills phone screen 1 and duplicates the RTX 5070 Ti on GPUs).
   - `Chat & Ask` order: loaded-model card (name, engine, context, VRAM, last speed, Open chat) → compact GPU queue bar
     right under it (holder, waiting count, Release / Force release) → Pause AI paired with Sleep/Wake PC
     (`PcPowerControl` must show whenever the PC is known, not only when llama-server is live) → the Ask box.
   - Rename the Engine monitor's `Queue (0)` tab to `Engine queue` (it is the engine's own queue, not the GPU broker's);
     drop the "llama-server offline" warning when another engine is serving; gate "Other models" on the PC-awake signal;
     `.emon-foot` gets inner padding.
   - Keep `#/ai` landing on `Chat & Ask`; old deep links (`#/ai/live`, `#/ai/gpus`, `#/ai/history`) keep working.
2. **Overview on phone (report #3).** Quick actions: Gaming PC card full width, then a 2×2 grid `Pause DNS | Snooze
   alerts / Pause AI | Check updates` (Pause AI confirms like on Local AI). Remove `.ov-links`; Activity rows get a
   `chevron_right` and a 4th row "Media & AI" (active streams/downloads or who holds the GPU). Calm card: align the four
   tile baselines (DNS's text value sits higher) and pluralise "1 warning" / "1 error".
3. **Logs triage-first (report #5).** Operations → Logs order: a compact 24 h bar (counts + Clear alerts + one
   `Open logs ↗`), then recent log groups, then the 3 AM nightly review (collapsed to one row unless it failed or has
   `act` findings). One link to logs.lan, not two. Singular/plural wording.
4. **Quieter top bar and headings (report #6, Ryan: keep the Live chip, make it quieter).** When telemetry is fresh the
   chip becomes a small, low-emphasis "Live" (dot + text, no bright filled pill); stale/disconnected stays a prominent
   amber/error chip as today. Move `Colours` into one Appearance menu with the theme toggle (phone top bar: Search,
   Refresh, Appearance). Remove tautological headings: All services' `Services 28` h2 (count into the subtitle), Hosts'
   repeated "Hosts & containers" tab/heading (first sub-tab `Hosts`), Updates' `Pending 0` h2 (badge on the panel header).
5. **Copy and confirmation rules (report #10).** One rule everywhere (Overview, ⌘K, sub-pages): read-only and
   non-destructive actions run in one tap with a snackbar (Check updates, Refresh, Wake PC); disruptive ones always
   confirm (Sleep PC, Pause DNS, Clear alerts, Pause AI, Force release, Install updates). Same error sentence for the
   same failure wherever it's triggered. Wording: "Quick ask" for the Local AI ask card (matches Overview's Ask AI);
   "Online" not "API online"; "Open logs" only; "Pause DNS (5 min)" / "Resume DNS"; "Gaming PC" capitalised; Quick
   launch always last on the page (Network: below the map). **Backups wording:** check the real off-site set (Unraid
   `unraid-restic` job: appdata, system, Pi-hole, Private, flash; Proxmox `homelab-cloud-backup`: photos, newest vzdumps,
   configs) and make the "not backed up off-site" sentence true (the report found it contradicts the table).

Evidence per item: before/after phone + desktop screenshots (dark; light for 2 and 4) committed under
`docs/shots/design-A-20261127/`, and for 1 the scroll distance from page top to the GPU queue and the Ask box on phone
(before/after). Extend `checks/` where behaviour changes (Local AI tabs + deep links, quick-action grid, confirmation
rule, top-bar states). While working run only the checks you touched (`node checks/run-checks.mjs <name>`); full
`npm run check` once per item before its commit. Preview only; never trigger real actions.

Done when: `npm run build`, `npm test`, `npm run check` (ALL CHECKS OK) pass; commits pushed to n100 main
(`git pull --rebase n100 main`, `git push n100 HEAD:main`; if refused, report, never force; never remove the worktree you
are in; no AI credit). **Do not deploy.** Final message: commit hashes, what each changes, the screenshot folder, and the
item-1 scroll numbers.
