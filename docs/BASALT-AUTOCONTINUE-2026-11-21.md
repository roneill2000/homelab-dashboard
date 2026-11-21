# Basalt auto-continue: no wrap-up line (checked 21 Nov 2026)

Part 2 of the Basalt Flash trial support. Question: what line or marker does Basalt put at the end of
thinking when the reasoning budget runs out, for Pocket's `rh-autocontinue.ts` drop-in to detect (the way
it detects Strata's fixed line "I have thought about this long enough; time to give my answer.")?

**Answer: nothing.** Basalt adds no sentence and no client-visible marker at the budget. It closes the
thinking block with the dialect's structural close and lets the answer start. Source (PC, read only):

- `H:\Basalt\src\serve\service.py:48`:

      # the Qwen dialect's closer of thinking; other dialects carry their own
      REASONING_CLOSE = "\n</think>\n\n"

- `service.py:1396` (per pass): `seg, wrap, leaving = [], False, False   # this pass's tokens; budget reached; consumer left`
- `service.py:1530-1532` (budget hit):

      if drained and capped and not wrap and n - n_pass0 >= cap and n < max_new and not cancel.is_set():
          ...
          wrap = True             # the budget's last token: close the thinking

- `service.py:1552-1554` (the close):

      elif wrap:
          budget = None
          extra = self.tok.encode(self.dialect.reasoning_close + (force or ""), parse_special=True)

- `service.py:1563` (server log only, never sent to the client):

      print(f"[server] thinking budget reached ({thought} tokens), wrapping up", flush=True)

Grep of the whole C++ tree (`H:\Basalt\src`, `*.cpp/*.h/*.cc/*.hpp`, excluding `.venv` and `build`) for
`long enough|thought about|time to give`: no hits. Strata's fixed line is not in Basalt.

So the client-visible thinking part ends at the budget's last token, mid-sentence. The turn then continues
normally into the answer (finish "stop"); there is no distinct finish reason for a budget cut-off.
`rh-autocontinue.ts` was not changed: there is no line to recognise.

## Proposed detection (for a later change)

1. Thinking tokens at the budget (preferred). The pi-ai `Usage` type has `reasoning?: number`
   ("reasoning/thinking tokens, when the provider reports them"). The broker strips every no-thinking
   field for engine basalt (`gpu_broker.basalt_body`, commit 0806996), so every Basalt turn runs its
   launch-config budget (8192 in `H:\Basalt\basalt-flash-live.json`) unless the request names a
   smaller `reasoning_budget_tokens`, or `Service.answer_budget` (service.py:188) trims it to leave
   answer room (max(512, cap // 4), at most half the cap). A cut-off then means `usage.reasoning`
   reaches that effective budget: the server keeps the budget's last token (service.py:1532), so the
   count should land on the budget (small epsilon for rounding). Fire the existing "cutoff" case on
   `usage.reasoning >= budget - EPS` when the answer has no tool call, as Strata's line does.
   Needs verification: that the pi-ai OpenAI-compatible provider fills `usage.reasoning` from Basalt's
   usage payload (i.e. Basalt reports reasoning tokens in its usage object).
2. Ground truth if needed: the server log line "[server] thinking budget reached (N tokens), wrapping
   up" (service.py:1563), reachable from the LAN via Basalt's `/api/logs` (last 300 lines).

The Strata line check stays as is: the Coder (Strata, :8089) still uses Strata's wrap-up line.

## Review note (Claude, 21 Nov 2026)

Option 1 does not work as written: in Pocket session 38390 (709 Basalt turns) every `usage.reasoning` is 0, so
Basalt does not report thinking tokens in a form pi-ai picks up. A count-based check would have to compare the
whole output (`usage.output`) with the effective budget, or use option 2 (the server log line). Nothing chosen yet.
