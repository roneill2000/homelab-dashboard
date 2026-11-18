# SPEC: dashboard action hardening (red team 18 Nov 2026, RT-24 / RT-34)

Owner: Ryan. Builder: pi. Reviewer + deployer: Claude. **Do not deploy, do not push to GitHub; commit to a branch
`action-hardening` in your clone, then report.** Never trigger a real action while testing (no POST to the live
dashboard at 192.168.0.2; the red team's "test" POSTs toggled Pi-hole blocking 5 times).

## Findings this fixes
- **RT-24 / RT-34:** every `POST /api/action/*` (and `/api/action/maintenance`, `/api/action/nightly-fine[-remove]`,
  download actions, Ask) is allowed when `X-Dashboard-Action: 1` is present and `Host` is in `qwen_proxy.HOSTS`
  (`192.168.0.2`, `localhost`, `127.0.0.1`, `home.lan`, `homepage.lan`) and `Origin` is absent or matches. A browser page
  on another site cannot send the custom header (preflight), so this stops CSRF; that part stays. But a LAN client can
  send `Host: localhost` from anywhere. Accepted design: the dashboard has no login and LAN clients may act. **Not
  accepted:** spoofing a loopback Host from the LAN, and unbounded bodies.
- **New in the red team:** `POST /api/action/pihole-toggle` acted on an 8 KB junk JSON body (no size check).

## Required behaviour
1. **One body cap for every state-changing endpoint**, checked from `Content-Length` before reading the body and before
   any action runs: default **16 KiB**, Ask/chat endpoints keep their existing 32 KiB cap, a missing or non-integer
   Content-Length on a POST with a body = 400, over the cap = 413. Endpoints that take no body: a body larger than
   1 KiB = 413. Implement it once (a helper called at the top of the POST handling for `/api/action/` and the other
   action paths), not per endpoint; keep the existing per-endpoint caps where they are stricter (nightly-fine 4 KiB).
2. **Loopback Host only from loopback:** in `qwen_proxy.same_origin` (used by every action), if `Host` is `localhost`
   or `127.0.0.1` (with or without port), the socket peer (`handler.client_address[0]`) must be `127.0.0.1`/`::1`,
   else refuse (403, same message as today's Origin refusal). `192.168.0.2`, `home.lan`, `homepage.lan` unchanged.
3. **Validate pihole-toggle's body**: only the fields it actually uses (read the core handler as patched by
   `backend/backend_patch.py` around the `pihole-toggle` route) with type checks; unknown fields ignored, wrong types 400.
4. Nothing else changes: same responses for valid requests, Android app and the page keep working (they send the real
   Host `192.168.0.2` and small bodies). Check `src/app.jsx` for every action call and its body size.

## Where the code is
- `backend/qwen_proxy.py` `same_origin()` and `HOSTS`.
- The core server is private and patched at deploy by `backend/backend_patch.py` (`patch_*` functions insert routes into
  `do_POST`); `backend/maintenance.py`, `backend/download_proxy.py`, the nightly-fine route (backend_patch.py ~490) have
  their own checks. Put the shared helper where every POST path can call it (likely `qwen_proxy.py`, next to
  `same_origin`), and make the patch insert one call at the top of `do_POST` for action paths.

## Tests (must pass; paste outputs in the report)
- Unit tests: oversize → 413 without the action running (use a fake action that records calls); missing/garbage
  Content-Length → 400; `Host: localhost` from a non-loopback peer → 403; from 127.0.0.1 → allowed; `Host: 192.168.0.2`
  from a LAN peer → allowed; pihole-toggle wrong types → 400.
- `npm run build`, `npm run check` (`ALL CHECKS OK`), `npm test`. Browser checks never POST (they abort non-GET).

## Report
`/root/workspace/handoffs/REPORT-action-hardening-20261118.md` (LXC 116): commits on the branch, files changed, test
output, anything you could not do. Facts only.
