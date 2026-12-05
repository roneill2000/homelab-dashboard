# SPEC: Qwen4-35B-A3B goes live on Basalt (replaces llama.cpp :8094)

Date: 5 Dec 2026 · Written by Claude for pi · Ryan approved the switch ("yes to pi")

## Goal

Serve `qwen4-35b-a3b` from Basalt instead of mainline llama.cpp, with the exact settings Claude tested. Clients keep the same model name and the same URL (`http://192.168.0.2:8000/v1`), so pi, Pi Pocket, Open WebUI and the Ask box need no changes. Keep llama.cpp installed but stopped, for a one-step rollback.

Why: same prompts at 262k context, Basalt decodes ~269 vs ~79 tok/s, reads a 93k-token prompt in 14 s vs 125 s, and scored 60/60 vs 59/60 on a blind quality set. Evidence: `/mnt/share/ai/basalt-qwen4-20261205/REPORT.md` and `card/qwen4-35b-basalt-card.png`.

**Split:** pi does the PC setup (server left *unloaded*) and the repo changes with tests, on a branch. **pi does not load the model, run live generations through it, or deploy.** pi itself runs on this GPU, so a live switch would unload pi's own model. Claude does the live end-to-end test, review and deploy.

## Part A — PC (copy the Inkling Basalt pattern)

Reference: `H:\Basalt\basalt-inkling-live.json`, `H:\Basalt\start-basalt-inkling.cmd`, scheduled task `Basalt-Inkling` (boot trigger, S4U as roneill), the Inkling unload lines in `C:\llm\service\game-watch.ps1` (~line 27).

1. **Config `H:\Basalt\basalt-qwen4-live.json`.** Use exactly these settings; they're the tested ones (`H:\Basalt\basalt-qwen4-test-fp16-262144.json`):
   ```json
   {
     "version": 2,
     "server": {"host": "0.0.0.0", "port": 8095, "lazy": true},
     "engine": {"resident-budget-gib": 10},
     "models": [
       {"alias": "qwen4-35b-a3b", "model": "H:\\Basalt\\models\\Qwen4-35B-A3B-NVFP4.basalt", "gpu": "0",
        "max-context": 262144, "kv": "fp16", "vision": "dynamic",
        "answer-room": 0, "reasoning-budget-tokens": 0}
     ]
   }
   ```
   - **`kv fp16`, `answer-room 0`, `reasoning-budget-tokens 0`:** Ryan's "no quality-reducing settings" decision.
   - **No lossy flags:** never add `route-tail-skip`, `route-prior` or `relaxed-drafting`.
   - **`resident-budget-gib 10`:** keeps free RAM above Basalt's 2 GB RAM guard on this 32 GB machine. The automatic 12.3 GiB tripped the guard after a 100k-token prompt.
2. **Start script and task.** Write `H:\Basalt\start-basalt-qwen4.cmd`, modelled on the Inkling one. It must use the build `H:\Basalt\src-qwen4-20261205\bin\basalt.exe`, which has its own `.venv` (already created), and log to `H:\Basalt\logs\basalt-qwen4.log` with the same size rotation. Then create task `Basalt-Qwen4` as a copy of `Basalt-Inkling`'s principal and trigger, and start it. The server must come up **lazy (unloaded)**: confirm with `GET http://127.0.0.1:8095/health` and nothing more.
3. **Firewall.** Add an inbound rule "Homelab Basalt Qwen4 (8095)" allowing TCP 8095 from 192.168.0.2 only, the same scope as the other engine ports (check the rule used for 8093/8094 and mirror it). Nothing wider.
4. **game-watch.** Replace the `llm-router-qwen4` stop/start block with a Basalt-style unload of :8095 during games, like Inkling's. Back the script up first.
5. **Retire llama.cpp Qwen4, keep it for rollback.** Stop service `llm-router-qwen4` and set it to Manual. Leave its files, ini and models where they are.

## Part B — dashboard repo (branch `qwen4-basalt`)

Make `qwen4-35b-a3b` route to a new Basalt engine and remove `qwen4llama` from active use everywhere it appears. Suggested engine key: `q4basalt` (port 8095).

- **`backend/gpu_broker.py`:**
  - add `q4basalt` to `BASALT`;
  - route `QWEN4_MODELS` there;
  - include it in `RAM_SETTLE_ENGINES`, `_inflight`, the switch/unload list, `/v1/models` listing and name refresh;
  - send cold starts as `/v1/load` with the model id, like Flash.
- **`backend/ai_monitor.py`:** the `qwen4` monitor, `unload_all_engines`, `BASALT_PORTS`, `MONITOR_ENGINES` and the panel/live-speed paths all move to Basalt-style `/health` on :8095.
- **Alerts:** remove or redirect anything in homelab-alerts / the watchdog that expects :8094, and tell Claude what you changed outside the repo.
- **Dashboard UI and labels:** engine name/description "Basalt", speed profile ~270, and anything else that shows the Qwen4 engine. Grep for `qwen4llama`, `8094` and `llama.cpp b12977`.
- **Tests:** update and extend the unit tests, including routing of `qwen4-35b-a3b` to :8095, unload-all, and the paused-AI gate. Then run `npm run build`, `npm run check` (ALL CHECKS OK) and `npm test`. Browser checks must not trigger real actions (as always).
- **Commit** on the branch; don't push to GitHub and don't deploy.

## Hard rules (big blast radius only)

- Don't load the Basalt Qwen4 model, send generations to :8095, or switch the GPU. Claude does the live test.
- Don't run `scripts/deploy.py` and don't restart the GPU broker.
- Don't touch the Flash (:8090) or Inkling (:8093) Basalt services, configs or builds.
- The firewall rule allows 192.168.0.2 only.

## Report

Write `/mnt/share/ai/basalt-qwen4-20261205/LIVE-PREP.md`:
- PC changes (files, task, firewall rule, game-watch diff, service state) and the `/health` output;
- the branch name and commit list, test results, and anything changed outside the repo;
- open questions.

End with "Ready for Claude's live test and deploy."

**Rollback (for Claude):** set `llm-router-qwen4` back to Automatic and start it, disable task `Basalt-Qwen4`, and revert the branch/deploy.
