// gpu-job's browser half (21 Dec 2026): GPU test jobs were invisible while they ran. A status item under the message
// box, a "GPU jobs" panel with the live log and Cancel, and a chip on the session that owns the job. It only reads
// the module's `jobs` route (gpu-jobd's own records): no model runs and nothing touches the GPU.
export const pocketApi = 1;

const TERMINAL = new Set(["done", "failed", "cancelled", "lost"]);
const LABEL = {
    queued: "queued", "waiting-gpu": "waiting for GPU", running: "running", cleaning: "cleaning up",
    done: "done", failed: "failed", cancelled: "cancelled", lost: "lost",
};
const POLL_MS = 5000;
const RECENT_MS = 10 * 60_000; // a finished job stays in the status line this long

export const isLive = (job) => !TERMINAL.has(job.state);
export const mins = (s) => (s < 90 ? `${Math.max(0, Math.round(s))} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);

/** "4:02 PM" today, "Dec 20, 4:02 PM" before. */
export function when(iso, now = new Date()) {
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return at.toDateString() === now.toDateString() ? time : `${at.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
}

/** One job in a few words, with a tone: what the status line and the chip say. */
export function describe(job, now = Date.now()) {
    const since = Date.parse(job.started ?? job.created);
    const age = mins((now - since) / 1000);
    if (job.stalled_s && isLive(job)) return { words: `stalled ${mins(job.stalled_s)}`, tone: "error" };
    if (job.state === "running") return { words: `running ${age}`, tone: undefined };
    if (isLive(job)) return { words: LABEL[job.state] ?? job.state, tone: "muted" };
    return { words: LABEL[job.state] ?? job.state, tone: job.state === "done" ? "muted" : "error" };
}

/** The job the status line shows: a live one of this session, any live one, or this session's newest just-ended one. */
export function pick(jobs, conversationId, now = Date.now()) {
    const mine = (job) => conversationId != null && job.pocket_session === String(conversationId);
    const live = jobs.filter(isLive);
    return (
        live.find((j) => mine(j) && j.state === "running") ?? live.find(mine) ??
        live.find((j) => j.state === "running") ?? live[0] ??
        jobs.find((j) => mine(j) && now - Date.parse(j.finished ?? j.updated) < RECENT_MS)
    );
}

export default function setup(pocket) {
    const { html, useEffect, useState } = pocket;
    let state = { jobs: [], error: null };
    let status = null, chips = null, shown = "", chipKey = "";
    const listeners = new Set();
    pocket.style?.("style.css");

    const chipsFor = (session) =>
        state.jobs
            .filter((j) => isLive(j) && j.pocket_session === String(session.id))
            .map((j) => ({ label: `GPU job ${describe(j).words}`, title: j.title }));

    function draw() {
        const job = pick(state.jobs, pocket.conversationId());
        const next = job && !state.error ? describe(job) : null;
        const key = next ? `${job.id}|${next.words}|${next.tone}` : "";
        if (key !== shown) {
            shown = key;
            status?.remove();
            status = next
                ? pocket.status({
                    id: "job", label: "GPU test job", text: `GPU job ${next.words}`, short: `Job ${next.words}`,
                    title: `${job.title || "GPU test"} (${job.id}). Tap for the log.`, tone: next.tone, panel: "jobs",
                })
                : null;
        }
        const live = state.jobs.filter(isLive).map((j) => `${j.pocket_session}:${describe(j).words}`).join("|");
        if (live !== chipKey && typeof pocket.sessionChips === "function") {
            chipKey = live;
            chips?.remove();
            chips = live ? pocket.sessionChips({ id: "job", chips: chipsFor }) : null;
        }
        for (const listener of listeners) listener(state);
    }

    async function poll() {
        try {
            state = { jobs: (await pocket.api("jobs")).jobs ?? [], error: null };
        } catch (error) {
            state = { jobs: state.jobs, error: String(error?.message ?? error) };
        }
        draw();
    }

    function Job({ job }) {
        const [more, setMore] = useState(false);
        const [asking, setAsking] = useState(false);
        const [open, setOpen] = useState(isLive(job));
        const now = describe(job);
        const limit = job.timeout_s ? ` of ${mins(job.timeout_s)} at most` : "";
        const facts = [
            job.state === "running" && job.started ? `${mins((Date.now() - Date.parse(job.started)) / 1000)}${limit}` : null,
            job.duration_s != null ? `took ${mins(job.duration_s)}` : null,
            isLive(job) && job.vram_mib != null ? `${(job.vram_mib / 1024).toFixed(1)} GiB VRAM` : null,
            isLive(job) && job.gpu_util != null ? `GPU ${job.gpu_util}%` : null,
            job.rc ? `exit ${job.rc}` : null,
        ].filter(Boolean);
        const why = job.error_line ?? (job.reason === job.state ? null : job.reason);
        const cancel = async () => {
            setAsking(false);
            try {
                await pocket.api(`jobs/${job.id}/cancel`, {});
                pocket.notify("info", "Cancelling the GPU job. Its session gets a message.");
                void poll();
            } catch (error) {
                pocket.notify("error", `Could not cancel: ${error?.message ?? error}`);
            }
        };

        if (!isLive(job) && !more) {
            return html`<button class="gj-done" aria-expanded="false" onClick=${() => setMore(true)}>
                <span class="gj-title">${job.title || "GPU test"}</span>
                <span class="gj-when">${when(job.finished ?? job.updated)}</span>
                <span class=${`gj-state ${now.tone ?? "ok"}`}>${now.words}</span>
            </button>`;
        }

        return html`<div class="gj-job">
            <div class="gj-head"><b>${job.title || "GPU test"}</b><span class=${`gj-state ${now.tone ?? "ok"}`}>${now.words}</span></div>
            <div class="gj-meta">${[when(isLive(job) ? job.created : job.finished ?? job.updated), ...facts, job.id].filter(Boolean).join(" · ")}</div>
            ${why ? html`<div class="gj-reason">${why}</div>` : null}
            <div class="gj-row">
                <button class="gj-link" onClick=${() => setOpen(!open)}>${open ? "Hide log" : "Show log"}</button>
                <button class="gj-link" onClick=${() => pocket.openConversation(Number(job.pocket_session))}>Open session</button>
                ${isLive(job) && !job.cancel_requested
                    ? asking
                        ? html`<button class="gj-link gj-bad" onClick=${cancel}>Yes, cancel it</button><button class="gj-link" onClick=${() => setAsking(false)}>Keep running</button>`
                        : html`<button class="gj-link gj-bad" onClick=${() => setAsking(true)}>Cancel job</button>`
                    : null}
                ${isLive(job) ? null : html`<button class="gj-link" onClick=${() => setMore(false)}>Close</button>`}
            </div>
            ${open ? html`<pre class="gj-log">${(job.log_tail ?? []).join("\n") || "No output yet."}</pre>` : null}
        </div>`;
    }

    function Jobs() {
        const [now, setNow] = useState(state);
        useEffect(() => {
            listeners.add(setNow);
            void poll();
            return () => listeners.delete(setNow);
        }, []);
        const live = now.jobs.filter(isLive), done = now.jobs.filter((job) => !isLive(job));
        return html`<div class="gj">
            ${now.error ? html`<p class="gj-reason">The job service does not answer: ${now.error}</p>` : null}
            ${!now.jobs.length && !now.error ? html`<p class="gj-meta">No GPU jobs yet.</p>` : null}
            ${!live.length && done.length ? html`<p class="gj-meta">No GPU job is running.</p>` : null}
            ${live.map((job) => html`<${Job} key=${job.id} job=${job} />`)}
            ${done.length ? html`<h3 class="gj-h">Finished</h3>` : null}
            ${done.map((job) => html`<${Job} key=${job.id} job=${job} />`)}
        </div>`;
    }

    pocket.panel({ id: "jobs", title: "GPU jobs", component: Jobs, iconPath: "M7 7h10v10H7zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4" });
    void poll();
    const timer = setInterval(() => { if (!document.hidden) void poll(); }, POLL_MS);
    const off = pocket.onConversation(() => draw());
    return () => { clearInterval(timer); off?.(); };
}
