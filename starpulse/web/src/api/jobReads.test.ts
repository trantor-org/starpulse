import { describe, expect, it, vi } from "vitest";
import { jobsData } from "../tests/jobsFixtures";
import { applyJobsChange, followJobs, jobsDerived, readJobs } from "./jobReads";
import golden from "../tests/jobsDerived.json";
import built from "../tests/jobsRows.json";
import type { Dag, JobItem, JobRow, JobsChange, JobsV1 } from ".";

const job = (name: string, startUrl = ""): Dag => ({
  name,
  status: "succeeded",
  runId: "r",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  steps: [],
  startUrl,
});
const stateful = (name: string): JobItem => ({
  name,
  status: "succeeded",
  runId: "r",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  steps: [],
  startUrl: "",
  phase: "ok",
  note: "",
  stepStatus: {},
  step: "",
  runStartedOn: "",
  runCount: 0,
  failureShare: null,
});
const modelOf = (...names: string[]) => jobsData({ now: 0, dags: names.map((n) => job(n)) }).model;

const sse = (...frames: [string, unknown][]) =>
  new Response(
    new ReadableStream({
      start(c) {
        for (const [event, data] of frames)
          c.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
        c.close();
      },
    }),
    { headers: { "content-type": "text/event-stream" } },
  );

describe("the jobs read", () => {
  const listed = (over: Partial<JobsV1> = {}): JobsV1 => ({
    position: 7,
    jobs: [stateful("temporal/nightly")],
    totalSize: 1,
    nextPageToken: "",
    workflows: ["temporal/nightly"],
    tied: [],
    error: null,
    domains: [],
    cues: [],
    pools: [],
    ...over,
  });

  it("is one GET of /api/v1/jobs: the position, then each job's row", async () => {
    const get = vi.fn(async () => Response.json(listed()));
    const jobs = await readJobs(get);
    expect(get).toHaveBeenCalledOnce();
    expect(get.mock.calls[0]).toEqual(["/api/v1/jobs?pageSize=250", { signal: expect.any(AbortSignal) }]);
    expect(jobs).toMatchObject({ position: 7, model: { error: null, rows: [{ name: "temporal/nightly" }] } });
  });

  it("reads each next page the server names, keeping the first page's position", async () => {
    const get = vi.fn(async (url: string) =>
      Response.json(
        url.includes("pageToken")
          ? listed({ position: 9, jobs: [stateful("a/y")], totalSize: 2 })
          : listed({ jobs: [stateful("a/x")], totalSize: 2, nextPageToken: "a b" }),
      ),
    );
    const jobs = await readJobs(get);
    expect(get.mock.calls.map((c) => c[0])).toEqual([
      "/api/v1/jobs?pageSize=250",
      "/api/v1/jobs?pageSize=250&pageToken=a%20b",
    ]);
    expect(jobs).toMatchObject({ position: 7, model: { rows: [{ name: "a/x" }, { name: "a/y" }] } });
  });

  it("takes a read the page's head asked for ahead instead of asking again", async () => {
    const get = vi.fn();
    const ahead = Promise.resolve({ ok: true, json: async () => listed({ position: 3 }) });
    expect(await readJobs(get, ahead)).toMatchObject({ position: 3, model: { rows: [{ name: "temporal/nightly" }] } });
    expect(get).not.toHaveBeenCalled();
  });

  it("is null when the server refuses the read", async () => {
    expect(await readJobs(async () => new Response("no", { status: 500 }))).toBeNull();
  });

  it("draws each job's row from what the job states, placing it in its domain and the panes", async () => {
    const stated = (name: string, over: Partial<JobItem>): JobItem => ({ ...stateful(name), phase: "idle", ...over });
    const busy = stated("woodpecker/ci", {
      phase: "running",
      note: "TASK-9 · build · attempt 2",
      stepStatus: { build: "running" },
      schedule: ["0 * * * *"],
      startedOn: "2026-11-24T01:00:00Z",
      step: "build",
      runStartedOn: "2026-11-25T01:00:00",
      runCount: 4,
      failureShare: 0.5,
    });
    const broke = stated("woodpecker/lint", { phase: "failed", finishedOn: "2026-11-24T01:05:00+00:00" });
    const domains = [
      {
        name: "Delivery",
        dags: [{ name: "woodpecker/ci" }],
        processes: [{ name: "CI", dags: [{ name: "woodpecker/ci" }] }],
      },
      { name: "Ops", dags: [{ name: "woodpecker/lint" }] },
    ];

    const { model } = (await readJobs(async () =>
      Response.json(listed({ jobs: [busy, broke, stated("runs/never", {})], totalSize: 3, domains })),
    ))!;

    const [ci, lint, idle] = model.rows;
    expect([ci.domain, ci.process, ci.group, ci.phase, ci.note, ci.steps]).toEqual([
      "Delivery",
      "CI",
      "woodpecker",
      "running",
      "TASK-9 · build · attempt 2",
      { build: "running" },
    ]);
    expect([ci.startedOn, ci.step, ci.facts.schedule, ci.facts.runCount, ci.facts.failureShare]).toEqual([
      Date.parse("2026-11-25T01:00:00Z") / 1000,
      "build",
      "0 * * * *",
      4,
      0.5,
    ]);
    expect([lint.domain, lint.process, lint.finishedOn, lint.facts.schedule]).toEqual([
      "Ops",
      null,
      Date.parse("2026-11-24T01:05:00Z") / 1000,
      "manual",
    ]);
    expect([idle.domain, idle.startedOn, idle.finishedOn, idle.step]).toEqual(["Other", 0, 0, ""]);
    expect(model.panes).toEqual({ processing: ["woodpecker/ci"], idle: ["runs/never", "woodpecker/lint"] });
    expect(model.domainCounts).toEqual([
      { domain: "Delivery", count: 1 },
      { domain: "Ops", count: 1 },
      { domain: "Other", count: 1 },
    ]);
  });

  it("builds from listed jobs the rows the server's stream sends for them", async () => {
    const jobs = built.jobs as unknown as JobItem[];
    const { model } = (await readJobs(async () =>
      Response.json(listed({ jobs, totalSize: jobs.length, domains: built.domains })),
    ))!;
    expect(model.rows.map((row) => ({ ...row, job: undefined }))).toEqual(built.rows);
  });
});

describe("the jobs event stream", () => {
  it("opens GET /api/v1/jobs from the position the read returned and hands over the rows of each change", async () => {
    const changeOf = (error: string | null, ...names: string[]): JobsChange => ({
      position: 8,
      rows: modelOf(...names).rows,
      pools: [],
      error,
    });
    const post = vi.fn(async () => sse(["next", changeOf(null, "a")], ["next", changeOf("x: refused", "a", "b")]));
    const seen: [string[], string | null][] = [];
    const ended = new Promise<string>((done) =>
      followJobs(7, { jobs: (c) => seen.push([c.rows.map((r) => r.name), c.error]), end: done }, post),
    );
    expect(await ended).toBe("closed");
    expect(post.mock.calls[0]).toEqual([
      "/api/v1/jobs?from=7",
      { headers: { accept: "text/event-stream" }, signal: expect.any(AbortSignal) },
    ]);
    expect(seen).toEqual([
      [["a"], null],
      [["a", "b"], "x: refused"],
    ]);
  });

  it("says reread when the position is no longer held", async () => {
    const ended = new Promise<string>((done) =>
      followJobs(1, { jobs: () => {}, end: done }, async () => new Response("{}", { status: 410 })),
    );
    expect(await ended).toBe("reread");
  });

  it("stops handing over once closed", async () => {
    const seen: unknown[] = [];
    const run = followJobs(1, { jobs: (c) => seen.push(c), end: () => {} }, async () =>
      sse(["next", { position: 2, rows: [], pools: [], error: null }]),
    );
    run.close();
    await new Promise((r) => setTimeout(r, 20));
    expect(seen).toEqual([]);
  });

  it("cancels its body when a frame does not parse, and ends the follow as closed", async () => {
    let cancelled = false;
    const body = new ReadableStream({
      start(c) {
        c.enqueue(new TextEncoder().encode("event: next\ndata: {oops\n\n"));
      },
      cancel() {
        cancelled = true;
      },
    });
    const ended = await new Promise((end) => followJobs(1, { jobs: () => {}, end }, async () => new Response(body)));
    expect(ended).toBe("closed");
    expect(cancelled).toBe(true);
  });
});

describe("the Jobs model a change leaves", () => {
  const rows = golden.rows as unknown as JobRow[];

  it("derives the panes and the counts of each domain as the server does", () => {
    expect(jobsDerived(rows)).toEqual({ panes: golden.derived.panes, domainCounts: golden.derived.domainCounts });
  });

  it("is the model a fresh read answers, after each change of a scripted run of changes is folded in", () => {
    const row = (name: string, phase: JobRow["phase"], startedOn = 0): JobRow => ({
      ...rows[0],
      name,
      group: name.split("/")[0],
      phase,
      startedOn,
    });
    const start = { ...modelOf("runs/a", "woodpecker/b"), pools: [] };
    const script: JobsChange[] = [
      { position: 1, rows: [row("runs/a", "running", 5)], pools: [], error: null },
      {
        position: 2,
        rows: [row("runs/c", "ok")],
        pools: [{ name: "runs/default", cap: 2, running: 1, queued: 0 }],
        error: null,
      },
      {
        position: 3,
        rows: [row("runs/a", "ok"), row("woodpecker/b", "queued")],
        pools: [],
        error: "woodpecker: refused",
      },
    ];
    const kept = (all: JobRow[]) => all.map((r) => [r.name, r.phase]);

    const folded = script.reduce(applyJobsChange, start);

    const finalRows = [row("runs/a", "ok"), row("woodpecker/b", "queued"), row("runs/c", "ok")];
    expect(kept(folded.rows)).toEqual(kept(finalRows));
    expect(folded).toEqual({
      ...start,
      rows: finalRows,
      ...jobsDerived(finalRows),
      pools: [],
      error: "woodpecker: refused",
    });
    expect(folded.panes).toEqual({ processing: ["woodpecker/b"], idle: ["runs/a", "runs/c"] });
  });
});
