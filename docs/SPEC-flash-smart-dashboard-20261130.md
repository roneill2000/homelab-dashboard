# Flash Smart on the dashboard, IQ3 Flash retired (30 Nov 2026)

Ryan is retiring the IQ3 Flash (`qwen3.8-flash-basalt`). **Flash Smart** (`qwen3.8-flash-smart-basalt`, UD-IQ4_XS,
Basalt 0.5.7, :8090, 131,072 context, about 36 tok/s) becomes the only Flash model. The 27B, Heretic, Gemma and Inkling stay
as they are. The engine id stays `basalt` (history rows use it) and the alert key stays `basalt-down`.

Claude does separately, so do NOT touch: the gaming PC, pi/Pocket/Open WebUI settings, installed files on any host,
pushing, deploying. Claude reviews first, then pushes and deploys, then removes IQ3 from the Basalt config.

## Rules
- Work on a new branch `flash-smart` in `/root/workspace/code/homelab-dashboard`, from up-to-date n100 main. Commit there, one
  commit per part. Do not push. Commit messages: no AI credit, no secrets.
- Never send a request to a model, the broker or a dashboard action (POST). Tests use fakes only.
- `src/app.jsx` has very long lines: read with `grep -o` snippets and `sed -n`, edit with exact replacements. Never edit
  `index.html` by hand (`npm run build` makes it).

## Part A: broker (`backend/gpu_broker.py`)
1. Replace `FLASH_MODELS` with one current Flash id, Flash Smart. `GET /v1/models` lists that id and never the IQ3 id,
   also when `/health` still reports the IQ3 name (it can until the Basalt config changes).
2. Every generation request routed to engine `basalt` (old id, any `flash-next` name, any other `basalt` name) has its
   body's `model` rewritten to Flash Smart BEFORE `ensure()` and before the history row is made, the way
   `rewrite_kv_model` does for the 27B. Why: Basalt answers 404 to a name it does not serve. Everything else in the body is
   unchanged, and a body already naming Flash Smart passes byte for byte (before `basalt_body()`).
3. Names routed to other engines are not touched. A cold start must still load Flash Smart by name (`/v1/load`).

## Part B: monitoring (`backend/ai_monitor.py`, `backend/backend_patch.py`)
Today the collector polls llama (:8080), kv (:8092) and Inkling (:8093), never :8090, so a loaded Flash is
invisible in the model list, widget and awake signal.
1. Add a source `flash` = `basalt(8090)`, the same shape as `ink`. Check EVERY place that lists `'ink'`: `collect()`,
   `apply_basalt_speed`, `pc_awake_detail`, `MONITOR_ENGINES` (engine id `basalt`), the engine summary's `state` rule and its
   `host` map, `monitor_collect`'s `reachable`, and anything `grep -n "'ink'" backend/*.py` finds. The Engine monitor's own
   Basalt path (`BASALT_PORTS`) already covers :8090 and must keep working.
2. `backend_patch.py`: the widget's PC state and model must recognise a loaded Flash Smart in both places that read `ink`.
   **Trap:** `patch_widget_basalt` and similar patches return early when their marker is already in the live file, so changing
   only the block's text never reaches the live server. Add an idempotent upgrade for an already patched file, and keep
   the fresh-file path correct. Test all three: fresh file, live file with the old `('ink',)` block, and a second run
   that changes nothing.

## Part C: page (`src/app.jsx`)
1. Local AI model list: a Flash Smart row (engine `basalt`) from `ai.flash`, built like the Inkling row. Update everything
   beside it: de-duplication, `fresh()`, `anyEngine`, the connection details, the awake/offline copy, and line ~1781.
   States: loaded, unloaded, source not fresh (unknown), `ai.flash` missing (no row, no crash).
2. `modelProfiles`: `qwen3.8-flash-smart-basalt` = role "Smart · slower, most accurate Flash, 128k", speed 36. Check how an
   unknown or offline llama-server builds its rows from `modelProfiles`: Flash Smart must appear once, never under llama-server.
3. Labels: `engineName`, `swapName` and `ENGINE_INFO` say "Flash Smart". Old history rows whose model is
   `qwen3.8-flash-basalt` must not be presented as Flash Smart: show "Flash IQ3 (retired)" where a model name is shown.
   If the engine-level week card mixes both, its detail line must say it includes IQ3 before 30 Nov.
4. Any other friendly-name map (`grep -n "flash-basalt\|Basalt Flash"` in src, backend, checks), including a generated name
   for `qwen3.8-flash-smart-basalt` in the live panel, queue card and widget: it reads "Flash Smart".

## Part D: text
`alerts/homelab_alerts.py` (wording only; the start hint stays `Start-ScheduledTask Basalt-Flash`), `alerts/SENDERS.md`,
`scripts/basalt-week.py` (add Flash Smart, keep IQ3 labelled retired), `nightly/qwen_context.py` (say what models exist now;
check its other claims against `README.md` and do not invent any), `README.md`, and the description in
`systemd/homelab-gpu-broker.service`. Old dated comments may stay as history. Fixtures that only use the IQ3 id as sample
data may stay.

## Done means
- New tests for A1-A3, B1 and B2, plus a Playwright check in `checks/` for the Flash Smart row (loaded, unloaded, stale, missing;
  phone and desktop, no sideways overflow), registered so `npm run check` runs it.
- For A2, B2 and C1: break the code on purpose, show the new test fails, then restore it.
- `npm run build`, then `npm run check` (takes 11-14 min: use `timeout 1500`; must print `ALL CHECKS OK`), then `npm test`.
  Paste the real last lines. If something fails and you cannot fix it, say so plainly.
- Report `/mnt/share/notes/reports/flash-smart-dashboard-20261130.md`: commits, what changed per part, the three break tests,
  command output, every remaining `flash-basalt` / `Basalt Flash` hit and why it stays, and anything not done.
