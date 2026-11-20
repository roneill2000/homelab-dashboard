# SPEC 1: Smart Deploy & Package C (Caching, Performance, Polling & Cleanup)

**Date:** 2026-11-19
**Owner:** Ryan · **Builder:** pi · **Reviewer + deployer:** Claude
**Repo:** `/mnt/share/repos/homelab-dashboard` (work on branch `package-c` in `/root/workspace/code/homelab-dashboard` from `n100/main`).
**Rules:** Do **not** deploy (`scripts/deploy.py`), do **not** push to GitHub, do **not** POST to live `192.168.0.2`. All browser checks go through `scripts/preview.py` (stop only by exact PID, never `pkill -f`). No AI credit lines in commits.

---

## Goal
Make dashboard deploys zero-disruption to active AI sessions, eliminate redundant reloads/polls over LAN and WireGuard, tighten HTTP compression/security headers, align remaining raw-IP links to `*.lan` Caddy HTTPS URLs, and prune leftover dead code/CSS from the `big-ux` overhaul.

---

## Part A — Smart `scripts/deploy.py` (Zero-Disruption Broker Restarts)

Currently `scripts/deploy.py:124` unconditionally executes `systemctl try-restart homelab-gpu-broker`, which kills any active `pi`, Pocket, or Open WebUI stream and resets the GPU session queue/fairness timer — even on CSS/JS-only deploys.

1. **Detect whether broker code changed before restarting:**
   - Before replacing target files in `REMOTE` (`scripts/deploy.py`), compare the staged bytes of **all modules loaded by `homelab-gpu-broker.service`** (`/usr/local/bin/gpu_broker.py`, `/usr/local/bin/ai_monitor.py`, `/usr/local/bin/ai_history.py`, `/usr/local/bin/pc_net.py`) against their existing on-disk bytes on LXC 104 (`hashlib.sha256`).
   - Only run `systemctl try-restart homelab-gpu-broker` if at least one of those four files changed (or did not exist yet). Always still restart `homelab-dashboard`.
   - Include `"broker_restarted": bool` in the JSON summary printed at the end of `REMOTE`.
2. **Tests (`tests/test_deploy.py`):**
   - Extract or import the pure change-detection helper cleanly so a unit test verifies `needs_broker_restart(before_hashes, after_hashes)` returns `False` when only `index.html`/`src` or dashboard-only Python files change, and `True` when any of `gpu_broker.py`, `ai_monitor.py`, `ai_history.py`, or `pc_net.py` changes.

---

## Part B — Minified CSS & Immutable Hashed Static Assets

Currently `build.mjs` bundles all JS (`355 KiB`) and unminified CSS (`300 KiB`, including ~`33 KiB` of comments) inline into `index.html` (`649 KiB` raw / `161 KiB` gz), re-transferred and re-gzipped on every `GET /` because `Cache-Control: no-cache` is required for injected telemetry.

1. **Minify CSS in `build.mjs`:**
   - Keep `wrapHoverInCss()` and `checkNoUnwrappedHover()` running **before** minification (so `:hover` media-wrapping safety stays identical).
   - Pass the assembled CSS (`tokensCss + m3ShapesCss() + processedCss`, leaving `fontsCss` or bundling all CSS) through `esbuild.transform(css, { loader: 'css', minify: true })`.
2. **Emit hashed static assets (`static/app.<hash>.js`, `static/app.<hash>.css`):**
   - Write `static/app.<hash>.js` and `static/app.<hash>.css` under a repo `static/` directory (12-char SHA-256 hex digest of each minified bundle), remove older `app.*.js` / `app.*.css` files during build so stale hashes don't pile up in git.
   - Reference them in `index.html` as `<link rel="stylesheet" href="/static/app.<hash>.css">` and `<script src="/static/app.<hash>.js"></script>` (keep `fonts/fonts.css` + font preloads inline or in the blocking `<link>` stylesheet in `<head>` so `checks/fonts-check.mjs` still measures zero font swap at `DOMContentLoaded + 50ms`).
   - Verify `backend_patch.py`'s `patch_inline_safe` (`script-src 'nonce-{nonce}'`) still stamps `nonce="..."` on the `<script src="/static/app.<hash>.js">` tag cleanly (`"<script"` replacement already handles every `<script` in `index.html`).
3. **Serve & deploy hashed static assets:**
   - Add a `patch_static_assets` function (marker-guarded, idempotent) in `backend/backend_patch.py` and call it in `scripts/deploy.py`:
     - Serve `GET /static/app.<hash>.js` (`application/javascript; charset=utf-8`) and `GET /static/app.<hash>.css` (`text/css; charset=utf-8`) from `/opt/homelab-dashboard/static/` with strict allowlist regex `r'^app\.[a-f0-9]{12}\.(js|css)$'` (reject traversal with 404).
     - Send via `_dashboard_send(body, ctype, 'public, max-age=31536000, immutable', etag=...)` so repeat `GET /` transfers only ~`2 KiB` gz HTML + telemetry.
   - Update `scripts/deploy.py` to stage and install `static/app.*` into `/opt/homelab-dashboard/static/` (removing stale `app.*` files only after the new ones are in place and healthy).
   - Update `checks/run-checks.mjs`, `checks/qwen-check.mjs`, `checks/ask-history-check.mjs`, and `scripts/preview.py` if any build/serve assumptions rely on inline `<style>`/`<script>`.

---

## Part C — HTTP Compression, Security Headers & Proxy Hygiene

1. **Gzip threshold + `Accept-Encoding: q=0` (`backend/qwen_proxy.py`, `backend/backend_patch.py`, `scripts/preview.py`):**
   - Currently tiny JSON responses get larger when gzipped (`/api/downloads` 13→33 B, `/api/nightly-fine` 12→32 B, `/api/ai/queue` 46→62 B). Only gzip responses when `len(body) >= 256` (in `qwen_proxy.send_json`, `_dashboard_send`, and `preview.py`).
   - Replace `'gzip' in ae.lower()` with a small `accepts_gzip_header(ae)` parser that handles comma-separated encodings and rejects `gzip;q=0` / `gzip; q=0.0` (and unrelated `x-notgzip`).
2. **Security headers on all proxy routes (`backend/qwen_proxy.py`, `backend/download_proxy.py`):**
   - Currently only `_dashboard_send` sends `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY` (`patch_hardening`).
   - Add `X-Content-Type-Options: nosniff` and `X-Frame-Options: DENY` inside `qwen_proxy.send_json()` and on `/api/media/poster/*` in `download_proxy.py`.
3. **Complete `scripts/preview.py`:**
   - Proxy the missing read-only GET routes (`/api/fleet`, `/api/updates`, `/api/events`, `/api/maintenance`, `/api/qwen`, `/api/ai/live`, `/api/ai/queue`, `/api/downloads`, `/api/debrid`, `/api/nightly-fine`, `/api/media/poster/*`) to `http://192.168.0.2` (aborting/405-ing all POSTs as today) so local previews work across all tabs with zero 404 error banners.
   - Guard `/static/fonts/<fname>` with `re.fullmatch(r'[a-z0-9-]+\.woff2', fname)` and add `/static/app.<hash>.(js|css)` serving from `BASE / 'static'`.

---

## Part D — Polling, Payload & UI Polish

1. **Polling & bandwidth tightening (`src/app.jsx`):**
   - **Skip duplicate initial `/api/telemetry` fetch:** If `window.__INITIAL_TELEMETRY__?.updated_at` is `< 5` seconds old on mount, wait the first `5000 ms` interval instead of fetching immediately after HTML paint.
   - **Unified `/api/updates` polling:** Lift `/api/updates` into one poll in `App` (`3 s` while `running`, `20 s` while on `fleet/updates`, `60 s` elsewhere, skipped when `document.hidden`) and pass `lastUpdates` + refresh callback down to `UpdatesPanel`, so the `Hosts` nav badge updates immediately after a run instead of lagging up to 60 s.
   - **Stop wasting `/api/ai/queue` on `GPUs` tab:** Only poll `/api/ai/queue` on `view === 'ai' && tab === 'live'` (the GPUs tab doesn't render the queue card). Add `AbortController` + in-flight guard to `/api/ai/live` & `/api/ai/queue`.
   - **Defer collapsed `AskQwen` poll on Overview:** When `slim` and `collapsed`, fetch `/api/qwen` once on mount (in case a job is already running/complete from an earlier page) and only start the 15 s idle loop once expanded or while a job is active.
   - **Respect `document.hidden` in `DownloadsPanel`:** Pause `/api/downloads` (60 s) and `/api/debrid` (45 s) timers when `document.hidden === true`, and add a `visibilitychange` listener to refresh on foreground.
   - **Stop pinning `window=86400` on non-chart views:** Compute `storageWindow = ['storage','network','media'].includes(view) || (view==='ai' && tab==='gpus') ? range : 3600` so switching back to Overview/Services/Ops stops keeping 24 h rebuilds warm in `storage_monitor._wanted` forever.
   - **Add module cache + in-flight guards:** Cache `/api/events` in `Timeline` across tab revisits (same pattern as `lastUpdates`); add unmount `AbortController` to `/api/fleet` and `/api/maintenance`.
2. **Backend float rounding & `ai_history` trim (`backend/net_monitor.py`, `backend/storage_monitor.py`, `backend/ai_history.py`):**
   - Round `rx_bps` / `tx_bps` (`net_monitor.py`) and `read_bps` / `write_bps` (`storage_monitor.py`) history points to integers (`round(v)`) and percentages/ms (`used_pct`, `latency_ms`) to 2 decimal places (`round(v, 2)`), cutting `#/network` 10 s payload size without losing precision.
   - Trim unused fields from `ai_history.py` `snapshot()` (`daily`, `history_since`, and per-item fields not read by `AiHistoryPanel` such as `client` IP, `queued_s`, `cache_n`, `draft_n`, `draft_ok`, `engine`, `model`, `ttfb_s`) while keeping `tests/test_ai_history.py` accurate.
3. **`*.lan` link consistency & dead-code cleanup:**
   - Replace hardcoded `http://192.168.0.x` links in `src/app.jsx` (Open WebUI, Proxmox, Unraid, Pi-hole replica, Uptime Kuma, Scrutiny, Speedtest, LAN test, Syslog, FileBrowser) with `catalog` `https://*.lan` URLs via a `serviceUrl(id)` helper so browser cookies/TLS stay consistent.
   - Remove verified dead code in `src/app.jsx` (`NightlySummary`, `firstOut`, `jump`, unused `LocalAI` `compact`/`gpu`/`onNavigate` props, unused `m3.jsx` imports), orphan root `m3-expressive.mjs`, and unused CSS selectors (`.infra-summary`, `.section-jumps`, `.section-jump`, `.ai-local-model`, `.ai-hist`, `.m3-search-view__results`, `.ov-status__body`, `.ov-status__note`, `.ai-summary`, `.ai-summary-model`).
   - Update `checks/screenshots.mjs`, `checks/style-snapshot.mjs`, and `checks/activity-check.mjs` so sub-tabs (`ops/energy`, `ops/logs`, `ops/timeline`, `ai/gpus`, `ai/history`, `fleet/updates`) are covered cleanly without relying on legacy `#/infra` redirects.

---

## Verification & Report
- Add unit tests for `deploy.py` broker-restart check, `patch_static_assets`, `qwen_proxy.send_json` `< 256 B` skip + `gzip;q=0` handling + security headers, rounded `storage_monitor`/`net_monitor` history points, and trimmed `ai_history`.
- Run `npm run build && npm run check && npm test` (must end `ALL CHECKS OK` and all unit tests green).
- Write report to `/root/workspace/handoffs/REPORT-deploy-and-package-c-20261119.md` (commits, files changed, `index.html` + static bundle sizes, payload savings on `/api/network`, test outputs, and anything left for Claude to deploy).
