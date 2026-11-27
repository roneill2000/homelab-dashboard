# SPEC: remove Strata (Flash :8088 and Coder :8089) from the dashboard code (27 Nov 2026, Claude → pi)

Ryan, 27 Nov: Strata Flash and Basalt Flash served the same model side by side, so Strata Flash goes; the Qwen3.8 Coder
(:8089) goes too. The Strata engine is gone from the PC. Basalt Flash (`qwen3.8-flash-basalt`, :8090) is the only Flash;
the other engines (llama :8080, kv 27B :8092, Basalt Flash :8090, Inkling :8093) stay.

Already done by Claude (do not redo): PC tasks `Strata` + `Strata-Coder` disabled, firewall rules and all Strata files
deleted; `strata-down` / `strata-coder-down` alerts removed (`alerts/homelab_alerts.py`, installed); pi `models.json`,
PiP and Open WebUI no longer list Qwen3.8 Flash or the Coder.

Remove the rest, keeping each change small (one commit per numbered item):
1. **Ask box:** drop the "Qwen3.8 Flash" target (Ryan: remove, don't replace) in `src/app.jsx` and
   `nightly/qwen_service.py` (`STRATA_MODEL`, `STRATA_LABEL`, the `strata` target, `strata_mcp`, `STRATA_API`). A saved
   choice of `strata` in the browser falls back to the default target. Install with `python3 nightly/install_qwen.py`
   is Claude's job after review (do not run it).
2. **Local AI page + engine monitor + telemetry:** remove the Strata Flash entry, its profile/speed, the "Strata" service
   tile/link to `strata.lan`, and `ai_monitor`'s :8088 and :8089 polling (`strata`, `coder` keys), keeping both Basalt servers.
   `ai.pc` must still work (it lists engine sources). Check `backend_patch.py` (`patch_strata` TCP probe :8088, the
   `('strata','coder')` loops) and the Android `/api/widget` fields it feeds.
3. **GPU broker:** remove engines `strata` (:8088) and `coder` (:8089) from `PORTS`/`STRATA`/`_names`/`_inflight`, the
   :8088 listener and its Host rule for `strata.lan`. Any `flash-next` model name (coder or not) routes to `basalt` so old
   clients still get an answer. Update tests (they use `strata` heavily: switch them to `basalt`/`inkbasalt` where the
   point is "a Strata-style server").
4. **Alerts:** the checks are already removed; drop the now-unused `strata_ok`/`coder_ok` arguments, update
   `alerts/SENDERS.md`, keep `basalt-down`.
5. **Docs/catalog:** `catalog.json` Strata tile, notes that call Strata Flash live.

Not code (Claude does after review): Caddy `strata.lan` + Pi-hole host, deploy, nightly + alerts install.

Tests: `npm test` + `npm run check` (ALL CHECKS OK); grep shows no `8088`/`8089` and no `flash-next` model ids left outside
history notes and the alias. While working run only the checks you touched (`node checks/run-checks.mjs <name>`); full gate
once per item before its commit. Preview only. Commits pushed to n100 main (`git pull --rebase n100 main`,
`git push n100 HEAD:main`; if refused, report, never force; never remove the worktree you are in; no AI credit).
**Do not deploy.** Final message: commit hashes and what each removes.
