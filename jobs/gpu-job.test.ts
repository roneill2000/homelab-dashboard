import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import {
    buildGpuJob, formatPayload, jobdRequest, jobsView, errorLine, pocketSessionId, readRecords, validateId, writeJson,
} from "./gpu-job.ts";

function tempDir(): string {
    return mkdtempSync(join(tmpdir(), "gpu-job-test-"));
}

function fakeHost(deliveries: any[] = []) {
    return {
        requesterOf: () => "owner-id",
        text: { defang: (text: string) => text.replace(/<\/tag>/gi, "") },
        inbox: {
            deliver: async (conversationId: number, options: any) => {
                deliveries.push({ conversationId, options });
                return { sent: true };
            },
        },
    };
}

function toolApi(memoValue?: string) {
    return {
        conversationId: 42,
        memo: async () => memoValue,
    };
}

const submitArgs = {
    action: "submit", python: "H:\\ExLlamaV3\\venv\\Scripts\\python.exe",
    script: "H:\\llm\\test.py", cwd: "H:\\llm", args: [], results: [], timeout_s: 30,
};

test("id validation and payload formatting keep results and log tail", () => {
    assert.equal(validateId("abc_123"), "abc_123");
    assert.throws(() => validateId("../bad"));
    const text = formatPayload({
        id: "abc", state: "failed", rc: 2, duration_s: 4.5, reason: "timeout",
        results: [{ path: "H:\\llm\\out.txt", size: 12 }], log_tail: ["one", "two"],
    });
    assert.match(text, /GPU job abc: failed/);
    assert.match(text, /rc: 2/);
    assert.match(text, /H:\\llm\\out\.txt \(12 bytes\)/);
    assert.match(text, /one\ntwo/);
    assert.ok(formatPayload({ id: "x", log_tail: ["x".repeat(9000)] }).length <= 7950);
});

test("jobdRequest sends the required header and parses errors", async () => {
    let seen: any;
    const fetcher = async (url: string, init: any) => {
        seen = { url, init };
        return { ok: true, status: 200, text: async () => '{"id":"abc"}' };
    };
    const result = await jobdRequest("http://jobd.invalid/", "/jobs", { method: "POST" }, fetcher);
    assert.equal(result.id, "abc");
    assert.equal(seen.url, "http://jobd.invalid/jobs");
    assert.equal(seen.init.headers["X-GPU-Job"], "1");
    const failing = async () => ({ ok: false, status: 403, text: async () => '{"error":"forbidden"}' });
    await assert.rejects(() => jobdRequest("http://jobd.invalid", "/jobs", {}, failing), /403/);
});

test("pocketSessionId reads the pi.provider affinity key from a temporary database", () => {
    const dir = tempDir();
    try {
        const db = new DatabaseSync(join(dir, "pocket.sqlite"));
        db.exec("CREATE TABLE documents (id INTEGER PRIMARY KEY, kind TEXT, scope_kind TEXT, owner_id INTEGER, retired_at TEXT);" +
            "CREATE TABLE document_revisions (document_id INTEGER, kind TEXT, seq INTEGER, content TEXT);");
        db.prepare("INSERT INTO documents VALUES (7, ?, 'conversation', 42, NULL)").run('pi.provider');
        db.prepare("INSERT INTO document_revisions VALUES (7, 'base', 1, ?)").run('{"sessionId":"affinity-42"}');
        db.close();
        assert.equal(pocketSessionId(42, dir), "affinity-42");
        assert.equal(pocketSessionId(41, dir), undefined);
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
});

test("submit fills both session values, records durably, and replays without a second POST", async () => {
    const dir = tempDir();
    const calls: any[] = [];
    const fetcher = async (url: string, init: any) => {
        calls.push({ url, init });
        return { ok: true, status: 200, text: async () => '{"id":"abc123"}' };
    };
    const built = buildGpuJob(fakeHost(), { stateDir: dir, fetcher, sessionId: () => "affinity-42" });
    const tool: any = built.tools[0];
    const first = await tool.execute(submitArgs, toolApi(), {});
    assert.match(first.output[0].text, /Job abc123 submitted/);
    assert.equal(calls.length, 1);
    const body = JSON.parse(calls[0].init.body);
    assert.equal(body.session_key, "affinity-42");
    assert.equal(body.pocket_session, "42");
    assert.equal(readRecords(dir)[0].id, "abc123");
    const replay = await tool.execute(submitArgs, toolApi("abc123"), {});
    assert.match(replay.output[0].text, /Job abc123 submitted/);
    assert.equal(calls.length, 1);
    rmSync(dir, { recursive: true, force: true });
});

test("watcher delivers a terminal job once with the required inbox fields", async () => {
    const dir = tempDir();
    const deliveries: any[] = [];
    writeJson(join(dir, "abc123.json"), {
        id: "abc123", conversationId: 42, sessionKey: "affinity-42", pocketSession: "42",
        title: "test", createdAt: 1,
    });
    const fetcher = async () => ({
        ok: true, status: 200,
        text: async () => JSON.stringify({ id: "abc123", state: "done", rc: 0, duration_s: 2,
            reason: null, results: [], log_tail: ["finished"] }),
    });
    const built = buildGpuJob(fakeHost(deliveries), { stateDir: dir, fetcher, sessionId: () => "affinity-42" });
    assert.deepEqual(await built.scanOnce(), ["abc123"]);
    assert.deepEqual(await built.scanOnce(), []);
    assert.equal(deliveries.length, 1);
    const delivery = deliveries[0];
    assert.equal(delivery.conversationId, 42);
    assert.equal(delivery.options.by, "owner-id");
    assert.equal(delivery.options.via, "gpu-job");
    assert.equal(delivery.options.mode, "followUp");
    assert.equal(delivery.options.key, "gpu-job-abc123");
    assert.match(delivery.options.payload, /finished/);
    rmSync(dir, { recursive: true, force: true });
});

test("a new watcher instance re-polls a non-delivered job after restart", async () => {
    const dir = tempDir();
    const deliveries: any[] = [];
    writeJson(join(dir, "restart1.json"), {
        id: "restart1", conversationId: 42, sessionKey: "affinity-42", pocketSession: "42",
        title: "test", createdAt: 1,
    });
    const fetcher = async () => ({
        ok: true, status: 200,
        text: async () => JSON.stringify({ id: "restart1", state: "failed", rc: 1, reason: "timeout",
            results: [], log_tail: [] }),
    });
    const first = buildGpuJob(fakeHost(deliveries), { stateDir: dir, fetcher });
    assert.deepEqual(await first.scanOnce(), ["restart1"]);
    const second = buildGpuJob(fakeHost(deliveries), { stateDir: dir, fetcher });
    assert.deepEqual(await second.scanOnce(), []);
    assert.equal(deliveries.length, 1);
    rmSync(dir, { recursive: true, force: true });
});

test("status, list, and cancel actions use the jobd API", async () => {
    const dir = tempDir();
    const calls: any[] = [];
    const fetcher = async (url: string, init: any) => {
        calls.push({ url, init });
        const value = url.includes("/cancel") ? { id: "abc123", cancel_requested: true }
            : url.includes("?session=") ? { jobs: [{ id: "abc123", state: "queued" }] }
            : { id: "abc123", state: "running" };
        return { ok: true, status: 200, text: async () => JSON.stringify(value) };
    };
    const built = buildGpuJob(fakeHost(), { stateDir: dir, fetcher, sessionId: () => "affinity-42" });
    const tool: any = built.tools[0];
    await tool.execute({ action: "status", id: "abc123" }, toolApi(), {});
    await tool.execute({ action: "list" }, toolApi(), {});
    await tool.execute({ action: "cancel", id: "abc123" }, toolApi(), {});
    assert.equal(calls.length, 3);
    assert.match(calls[0].url, /\/jobs\/abc123$/);
    assert.match(calls[1].url, /\?session=affinity-42$/);
    assert.match(calls[2].url, /\/jobs\/abc123\/cancel$/);
    rmSync(dir, { recursive: true, force: true });
});

test("jobsView puts live jobs first, trims the log, and drops the session key", () => {
    const job = (id: string, state: string, created: string) =>
        ({ id, state, created, session_key: "secret-ish", log_tail: Array.from({ length: 60 }, (_, i) => `l${i}`) });
    const view = jobsView([job("a", "done", "2026-12-21T10"), job("b", "running", "2026-12-21T09"), job("c", "failed", "2026-12-21T11")]);
    assert.deepEqual(view.map((each) => each.id), ["b", "c", "a"]);
    assert.equal(view[0].log_tail.length, 40);
    assert.equal(view[0].log_tail.at(-1), "l59");
    assert.equal("session_key" in view[0], false);
});

test("errorLine finds what broke, not the exit code or later noise", () => {
    const failed = (log_tail: string[]) => ({ state: "failed", reason: "process exited nonzero", log_tail });
    assert.equal(errorLine(failed(["Traceback (most recent call last):", "ConnectionAbortedError: [WinError 10053] aborted",
        "[baseline] probe rc=1; unloading x", "  unload: (200, {'error': None})"])), "ConnectionAbortedError: [WinError 10053] aborted");
    assert.equal(errorLine(failed(["  waiting: loaded=False", "TIMEOUT waiting for engine load", "[baseline] engine stopped"])), "TIMEOUT waiting for engine load");
    assert.equal(errorLine({ state: "failed", reason: "timeout", log_tail: ["ValueError: x"] }), undefined);
});

test("the status line prefers this session's running job and flags a stall", async () => {
    const { describe, pick } = await import("./gpu-job/index.js");
    const now = Date.parse("2026-12-21T12:00:00Z");
    const job = (id: string, state: string, session: string, extra = {}) =>
        ({ id, state, pocket_session: session, created: "2026-12-21T11:50:00Z", updated: "2026-12-21T11:59:00Z", ...extra });
    const jobs = [job("a", "running", "1"), job("b", "queued", "2"), job("c", "failed", "3")];
    assert.equal(pick(jobs, 1, now)?.id, "a");
    assert.equal(pick(jobs, 2, now)?.id, "b");
    assert.equal(pick(jobs, null, now)?.id, "a");
    assert.equal(pick([jobs[2]], 3, now)?.id, "c");
    assert.equal(pick([jobs[2]], 1, now), undefined);
    assert.equal(describe(job("a", "running", "1", { started: "2026-12-21T11:56:00Z" }), now).words, "running 4 min");
    assert.deepEqual(describe(job("a", "running", "1", { stalled_s: 180 }), now), { words: "stalled 3 min", tone: "error" });
});
