import { describe, expect, it, vi } from "vitest";
import { jobsData } from "../tests/jobsFixtures";
import { followJobs, readJobs } from "./jobs";
import type { Dag, JobsViewModel } from ".";

const job = (name: string, startUrl = ""): Dag => ({ name, status: "succeeded", runId: "r", startedAt: "", finishedAt: "", schedule: [], stats: null, rerun: null, steps: [], startUrl });
const modelOf = (...names: string[]) => jobsData({ now: 0, dags: names.map((n) => job(n)) }).model;

const sse = (...frames: [string, unknown][]) =>
  new Response(new ReadableStream({ start(c) { for (const [event, data] of frames) c.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)); c.close(); } }), { headers: { "content-type": "text/event-stream" } });

describe("the jobs read", () => {
  it("is one GET of the Jobs View model: the position, then each job's row", async () => {
    const read: JobsViewModel = { view: "jobs", template: "jobs", shaper: "list", position: 7, model: modelOf("temporal/nightly") };
    const get = vi.fn(async () => Response.json(read));
    const jobs = await readJobs(get);
    expect(get).toHaveBeenCalledOnce();
    expect(get.mock.calls[0]).toEqual(["/api/views/jobs/model", { signal: expect.any(AbortSignal) }]);
    expect(jobs).toMatchObject({ position: 7, model: { error: null, rows: [{ name: "temporal/nightly" }] } });
  });

  it("takes a read the page's head asked for ahead instead of asking again", async () => {
    const get = vi.fn();
    const ahead = Promise.resolve({ ok: true, json: async () => ({ position: 3 }) });
    expect(await readJobs(get, ahead)).toEqual({ position: 3 });
    expect(get).not.toHaveBeenCalled();
  });

  it("is null when the server refuses the read", async () => {
    expect(await readJobs(async () => new Response("no", { status: 500 }))).toBeNull();
  });
});

describe("the jobs event stream", () => {
  it("opens GET /api/jobs from the position the read returned and hands over the Jobs View model of each change", async () => {
    const post = vi.fn(async () => sse(["next", modelOf("a")], ["next", { ...modelOf("a", "b"), error: "x: refused" }]));
    const seen: [string[], string | null][] = [];
    const ended = new Promise<string>((done) => followJobs(7, { jobs: (m) => seen.push([m.rows.map((r) => r.name), m.error]), end: done }, post));
    expect(await ended).toBe("closed");
    expect(post.mock.calls[0]).toEqual(["/api/jobs?from=7", { headers: { accept: "text/event-stream" }, signal: expect.any(AbortSignal) }]);
    expect(seen).toEqual([[["a"], null], [["a", "b"], "x: refused"]]);
  });

  it("says reread when the position is no longer held", async () => {
    const ended = new Promise<string>((done) => followJobs(1, { jobs: () => {}, end: done }, async () => new Response("{}", { status: 410 })));
    expect(await ended).toBe("reread");
  });

  it("stops handing over once closed", async () => {
    const seen: unknown[] = [];
    const run = followJobs(1, { jobs: (m) => seen.push(m), end: () => {} }, async () => sse(["next", modelOf("a")]));
    run.close();
    await new Promise((r) => setTimeout(r, 20));
    expect(seen).toEqual([]);
  });

  it("cancels its body when a frame does not parse, and ends the follow as closed", async () => {
    let cancelled = false;
    const body = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode("event: next\ndata: {oops\n\n")); }, cancel() { cancelled = true; } });
    const ended = await new Promise((end) => followJobs(1, { jobs: () => {}, end }, async () => new Response(body)));
    expect(ended).toBe("closed");
    expect(cancelled).toBe(true);
  });
});
