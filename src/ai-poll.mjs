// How often the Local AI page re-polls /api/ai/live and /api/ai/monitor.
// Fast while the GPU is doing something (generating, or a session holds the queue) or right after a user action;
// slow while idle so the page costs the dashboard almost nothing.
export const IDLE_MS = 6000;
export const ACTIVE_MS = 2000;

export function aiPollInterval({ generating = false, queueHolder = false, forced = false } = {}) {
  return (forced || generating || queueHolder) ? ACTIVE_MS : IDLE_MS;
}
