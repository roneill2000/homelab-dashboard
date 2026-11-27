# SPEC: one "gaming PC awake" signal for Overview, Energy and the command palette (27 Nov 2026, Claude → pi)

Job 1 of 3 (`SPEC-pc-awake-signal`, then `SPEC-ui-a11y-polish`, then `SPEC-motion-perf`; same file, run in that order).
Evidence: `/mnt/share/notes/reports/agy-ui-motion-gpu-20261127/REPORT.md` B1 (verified by Claude 27 Nov).

## Bug
While the PC was awake (nvidia-smi answered, Inkling loaded on Basalt :8093, Local AI page showed the RTX 5070 Ti live),
Overview → Quick actions showed **"Gaming PC · Offline or asleep [Wake PC]"** and Operations → Energy showed **"Gaming PC ·
Asleep or off · 2 W"**, leaving the PC out of the wall-power total. Both read only the llama-server router on :8080:
- frontend `src/app.jsx:1556` `const pcOnline=sourceFresh(storage?.ai?.desktop);` (also used at :1558 dialog choice, :1669
  command palette "Sleep/Wake Gaming PC");
- backend `backend/storage_monitor.py:99` passes `ai_monitor.snapshot()['desktop']['online']` to `energy_monitor.collect`
  as the awake flag (`backend/energy_monitor.py:154-171`).
:8080 (`llm-router`, Gemma only since 18 Nov) can be stopped or idle-down while the PC runs other engines (kv-stream 27B
:8092, Basalt Inkling :8093, Basalt Flash :8090, Strata :8088/:8089), and game-watch stops it during games.

## Change
1. **Backend: one awake signal.** Add `ai_monitor.pc_awake(now)` (or similar) = True when ANY of these is fresh: the PC
   GPU exporter reading (`_pc_gpu['latest']`, `PC_GPU_URL` :9835, sample age <= 30 s), or any engine source online
   (desktop :8080, kv :8092, ink :8093, basalt :8090, strata :8088, coder :8089). Expose it in the snapshot (e.g.
   `ai.pc = {online, observed_at, via}`, `via` = which source said so) so the UI and Energy use the same answer.
   No new requests to the PC: reuse readings the collectors already make.
2. `storage_monitor.py:99`: pass that signal to `energy_monitor.collect` instead of `desktop.online`. Energy keeps its
   existing branches (GPU measured / GPU only / "reading unavailable" / asleep).
3. Frontend: `pcOnline` reads the new field (fall back to the old `ai.desktop` only if the field is missing, so an old
   backend still works). Overview quick action, its dialog and the command-palette entry follow it.
4. Read-only diagnosis (report only, do not change the PC): when the PC is awake, check whether the `llm-router` service
   is running and why :8080 was "Source unavailable" (`pcps <<<'Get-Service llm-router | Select Status,StartType'`,
   last lines of `C:\llm\service\*.err.log`, game-watch's `C:\llm\service\paused-for-game.txt`). Write the finding in
   your final message; do not start/stop services.

## Tests (add to tests/, Python unittest like the existing ai/energy tests)
- awake when only :8093 is online and :8080 is down; awake when only the GPU exporter is fresh; asleep when all are
  down/stale; `via` names the source. Energy: PC device state 'awake' in the :8093-only case.
- Mutation check: revert the storage_monitor line → the energy test must fail.

## Done when
`npm run build`, `npm test`, `npm run check` (prints ALL CHECKS OK) pass; one commit on n100 main (`git pull --rebase n100
main` first; no Co-Authored-By or any AI credit in the message). **Do not deploy** (`scripts/deploy.py` restarts the GPU
broker): Claude reviews and deploys. Final message: commit hash, test names, the :8080 diagnosis.
