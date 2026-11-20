# SPEC 2: Local AI Controls (Queue Release & Gaming Pause) + Agents / `pi-queue` Card

**Date:** 2026-11-19
**Owner:** Ryan · **Builder:** pi · **Reviewer + deployer:** Claude
**Repo:** `/mnt/share/repos/homelab-dashboard` (work on branch `ai-controls-agents` in `/root/workspace/code/homelab-dashboard` from `n100/main`).
**Rules:** Do **not** deploy (`scripts/deploy.py`), do **not** push to GitHub, do **not** POST to live `192.168.0.2`. Keep action-guard rules intact (`POST`, same-origin + `X-Dashboard-Action: 1`, confirm dialogs before any mutation, strict body caps & validation). All browser checks use mocked fixtures and abort non-GETs cleanly.

---

## Goal
Give Ryan two missing phone-first controls directly on the **Local AI** page, plus one read-only place to see background agent & `pi-queue` activity:
1. **GPU Queue Release** button right on the `GPU session queue` card (already supported in `gpu_broker.py` via `POST /queue/release`, just missing a dashboard proxy route and UI).
2. **Pause AI / Gaming Mode** control on `Local AI` (unloads all VRAM across all 4 engines and holds incoming broker requests without fighting Windows `game-watch.ps1`).
3. **Agents & Queue** read-only status panel (on `Operations → Timeline` or a dedicated section on `Local AI` / `Operations`) showing `pi-queue` (`pq`) jobs, active systemd agent units, and recent `hermes-changes.md` entries.

---

## Part 1 — GPU Queue Release Control (`POST /api/action/ai-queue-release`)

`backend/gpu_broker.py` already exposes `POST http://127.0.0.1:8000/queue/release`:
- Empty body `{}` releases a `done` or `waiting` holder (`released: true/false`), and returns `409` if the holder is `working` (mid-turn).
- Body `{"session": "<key>"}` force-releases even a `working` holder.

### Required behaviour
1. **Backend (`backend/qwen_proxy.py` + `backend/backend_patch.py`):**
   - Register `/api/action/ai-queue-release` in `qwen_proxy.ACTION_BODY_CAPS` (`512` bytes max — accepts optional `{"session": "<str>", "force": bool}` or empty `{}`).
   - Add a dashboard `POST /api/action/ai-queue-release` route (protected by existing `same_origin` + `check_action_body` action guard, and `qwen_proxy.queue_release(body)` helper):
     - Validates body is a JSON object; `session` (if present and non-null) must be a non-empty string `<= 128` chars; `force` (if present) must be `bool`. Wrong types → `400`.
     - If `force` is true and `session` is omitted, reads current `holder.session` from `GET http://127.0.0.1:8000/queue/status` (or rejects `400` if client must pass `session`). Prefer requiring the caller's `session` string when `force=True` so stale UI taps cannot accidentally kill a *different* session that grabbed the GPU milliseconds later!
     - Calls `POST http://127.0.0.1:8000/queue/release` with header `X-Dashboard-Action: 1` and `{}` (idle/done/waiting release) or `{"session": session}` (force release), returning `200` with `{ok: true, released, now_holder, ...}` or `409`/`502` on refusal/unreachable.
2. **Frontend (`src/app.jsx` on `GPU session queue` card):**
   - When `queue.enabled && queue.holder`:
     - Show a tonal **`Release lease`** button when `holder.state !== 'working'` (e.g., stuck in 10 min `done` grace or 3 min `waiting`), or **`Force release`** when `holder.state === 'working'`.
     - **Always open a `ConfirmDialog` first** (never fire a direct POST on tap):
       - For `done`/`waiting`: *"Release GPU lease?"* — explains that the next waiting session can start now and the released session will keep running normally on its next turn (re-reading its context).
       - For `working`: extra warning tone — *"Force-release active GPU lease?"* — explains that `who(holder)` is currently working and releasing it lets another session interrupt/swap the GPU. Sends `{session: holder.session, force: true}`.
     - On success, immediately refresh `/api/ai/queue` and notify via snackbar.

---

## Part 2 — Manual GPU Pause ("Gaming Mode" on `Local AI`)

`C:\llm\service\game-watch.ps1` on the gaming PC runs every minute and automatically restarts `llm-router` + deletes `paused-for-game.txt` whenever no game exe is found — so writing `paused-for-game.txt` on Windows wouldn't stick. Putting manual pause cleanly on **LXC 104** in the GPU broker + `ai_monitor` works immediately with zero Windows SSH changes and zero race against `game-watch.ps1`.

### Required behaviour
1. **Pause state & broker enforcement (`backend/ai_monitor.py` + `backend/gpu_broker.py`):**
   - Shared state file `/var/lib/homelab-dashboard/ai-paused.json` (respect `HOMELAB_AI_PAUSE_FILE` env var for unit tests): `{"paused": true, "since": <epoch>, "reason": "manual"}` (atomic write via `.tmp` + `os.replace`, `0600`).
   - Add helper functions in `ai_monitor.py`: `pause_state()`, `set_manual_pause(paused: bool)`, and `unload_all_engines()` (acquires `gpu_switch()` file lock and unloads any loaded/loading models across `llama`, `kvllama`, `strata` `:8088`, and `coder` `:8089` — tolerating unreachable engines when PC is already off/asleep or partially down, reporting per-engine unload results).
   - Add a `ManualPaused(RuntimeError)` (or distinct reason in `GamePaused`) check in `gpu_broker.py` right where `game_running()` / `ensure_awake()` / `ensure()` run:
     - While manual pause is active:
       - `POST /v1/chat/completions` (and any `needs_gpu` / Strata `/load` request) refuses at once with **`503`** + `"Local AI is paused from the dashboard (gaming mode). Resume it on Local AI."` (no wake-on-request, no engine swap, no queue wait).
       - Records a `swap='paused'` row in `ai_history` (`remember(...)`), matching how `swap='game'` works today.
     - Add `manual_paused: bool`, `manual_pause_since: int|null`, and `game_paused: bool` to `gpu_broker.lease_snapshot()` (and `/api/ai/live` / `storage.ai` summary) so both the queue card and Local AI header stay in sync without requiring a broker restart to toggle pause! (Reading the mtime/file in `ai_monitor.pause_state()` with a tiny check keeps `gpu_broker` + `homelab-dashboard` synchronized in real time across processes.)
2. **Backend action route (`POST /api/action/ai-pause`):**
   - Register `/api/action/ai-pause` in `qwen_proxy.ACTION_BODY_CAPS` (`256` bytes max).
   - Strict body validation: JSON object with required `paused` (`bool`, reject missing/non-bool with `400`).
   - When `paused=True`: calls `ai_monitor.set_manual_pause(True)`, then **unloads all loaded GPU engines** (`llama`, `kvllama`, `strata`, `coder`) so VRAM is freed immediately for gaming. Returns `{ok: true, paused: true, since, unloaded: [...]}` even if PC is asleep (`pc_awake == False`).
   - When `paused=False`: calls `ai_monitor.set_manual_pause(False)`. Returns `{ok: true, paused: false}`.
3. **Frontend (`src/app.jsx` on `Local AI · Live & Ask` + `Overview` hero chip if paused):**
   - Add a **`Pause AI · Free VRAM`** / **`Resume AI`** button in `Chat with a model` actions (beside Sleep PC / Open WebUI), opening a `ConfirmDialog` before toggling:
     - Pause confirm: *"Unload models & pause AI?"* — *"Unloads any model in RTX 5070 Ti VRAM and holds incoming pi, Pocket and Open WebUI requests until you resume. Useful before launching a game."*
     - Resume confirm: *"Resume Local AI?"* — *"Allows pi, Pocket and Open WebUI requests to load models on the gaming PC again."*
   - When `paused` (or `game_running` is active): show a clear tonal status banner inside `Chat with a model` explaining whether pause is manual ("Paused for gaming from dashboard") or auto-detected (`game-watch.ps1`). Do **not** add a hard red error chip on Overview for intentional manual gaming pause (optional soft chip on Overview linking to `#/ai` is fine).

---

## Part 3 — Read-Only Agents & `pi-queue` Card (`#ops/agents` or `#ai` / `#ops/timeline`)

Because LXC 104 (`homelab-dashboard`) has no SSH key to LXC 116 and does not mount `/mnt/share`, reading LXC 116 `/root/workspace/queue/` and Proxmox `hermes-changes.md` goes cleanly through Proxmox's existing `homelab-update` bridge (`backend/update_proxy.py`).

### Architecture & Separation (Important for `pi`)
- **In this repo (`homelab-dashboard`):**
  1. Add `agents()` with a 30 s cache in `backend/update_proxy.py` (calling `remote('agents')`, returning `{ok: false, available: false}` gracefully if `homelab-update` on Proxmox returns non-zero so the dashboard never breaks before Claude deploys the Proxmox-side update).
  2. Expose read-only `GET /api/agents` in `backend/backend_patch.py` (`patch_agents` or added cleanly) returning compressed JSON via `qwen_proxy.send_json` and also stub/proxy in `scripts/preview.py`.
  3. Reference JSON schema from Proxmox (`homelab-update agents`):
     ```json
     {
       "observed_at": 1763500000,
       "queue": {
         "paused": false,
         "service": "inactive",
         "running": [{"id": "...", "name": "...", "model": "...", "started_at": 0}],
         "pending": [{"id": "...", "name": "...", "model": "..."}],
         "done": [{"id": "...", "name": "...", "model": "...", "finished_at": 0}],
         "failed": [{"id": "...", "name": "...", "model": "...", "finished_at": 0}]
       },
       "units": [{"unit": "agy-...", "active": "active", "sub": "running"}],
       "recent_changes": [{"ts": "2026-11-18 23:06", "what": "...", "where": "..."}]
     }
     ```
  4. Write the standalone read-only Python probe helper **`scripts/agents_status.py`** in this repo (pure stdlib + unit tests in `tests/test_agents_status.py`) so Claude can wire it straight into `/usr/local/sbin/homelab-update` (`elif command == 'agents': ...`) with one backup `.bak-YYYYMMDD-agents` at review/deploy time.
- **Frontend UI (`src/app.jsx`):**
  - Add an **`Agents & queue`** card on **`Operations → Timeline`** (or alongside the GPU queue / Operations tabs — recommend a clean summary card at the top of `Operations → Timeline` or a dedicated `Agents` section on `Local AI`? Check placement: putting `pi-queue` + active agent units + recent change log entries cleanly under **`Operations → Timeline`** keeps nav tabs at 4 on phones so tabs never overflow again, and pairs agent runs right next to the homelab change timeline!).
  - Render gracefully when `available === false` (quiet note: *"Agent queue status is unavailable."*). Never expose prompts verbatim in unescaped HTML or leak secrets — show only `name`, `model`, status badge, timestamps, and last 5 sanitized `hermes-changes.md` entries.

---

## Tests (Must All Pass)
- **Unit tests (`tests/test_ai_controls.py`, `tests/test_agents_status.py`):**
  - `POST /api/action/ai-queue-release`: empty body releases `done`/`waiting` (`200`), returns `409` on `working` without `force`; invalid types (`force: "yes"`, `session: 123`) → `400`; `force: true` requires matching `session` string.
  - `POST /api/action/ai-pause` + `gpu_broker` + `ai_monitor`: `paused: true` unloads all mocked engines (`llama`, `kvllama`, `strata`, `coder`) under `gpu_switch()`, sets pause file atomically, refuses generation requests with `503` + `swap='paused'` in `ai_history`, skips wake-on-request; `paused: false` clears pause and allows requests again; invalid body → `400`.
  - `agents_status.py` + `/api/agents`: parses mocked `pi-queue` `running/pending/done/failed/PAUSE` files, systemd `agy-*` output, and `hermes-changes.md` lines cleanly, caps output lengths, and degrades cleanly when data is missing.
- **Playwright checks (`checks/ai-controls-check.mjs`, added to `checks/run-checks.mjs`):**
  - Mock `/api/ai/queue` with a `waiting` holder and with a `working` holder → confirm dialog opens first, never fires POST until confirmed (check intercepted POST payload `{}` vs `{session, force: true}`).
  - Mock paused state → `Pause AI · Free VRAM` / `Resume AI` opens confirm dialog and toggles cleanly in both dark/light at `412px` & `1440px`.
  - Mock `/api/agents` → `Agents & queue` card renders cleanly with zero overflow or JS errors.
- Full suite: `npm run build && npm run check && npm test` (`ALL CHECKS OK`).

## Report
Save to `/root/workspace/handoffs/REPORT-ai-controls-and-agents-20261119.md` (commits on branch `ai-controls-agents`, files changed, test output, screenshots, and explicit note reminding Claude to wire `scripts/agents_status.py` into Proxmox `/usr/local/sbin/homelab-update` on deploy).
