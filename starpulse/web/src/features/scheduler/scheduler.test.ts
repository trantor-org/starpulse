import { afterEach, describe, expect, it, vi } from "vitest";
import { SchedulerStore, level, type Dimension } from "./scheduler";
import { spelled } from "../../tests/spelled";

/** What `GET /api/v1/scheduler` answers as its status: the switch, harness, when the sampler last read, and each dimension's use against its limit. */
const STATUS = {
  enabled: true,
  harness: "claude-code",
  sampledOn: 100,
  sessionCap: { harness: "claude-code", limit: 4, source: "starpulse.toml", configLimit: 4 },
  dimensions: [
    { name: "cpu", use: 41, limit: 80 },
    { name: "memory", use: 58, limit: 85 },
    { name: "sessions", use: 2, limit: 4 },
    { name: "review", use: 13, limit: 24 },
  ],
};
const HARNESSES = {
  tiers: ["fast", "standard"],
  harnesses: [
    { name: "claude-code", label: "Claude Code", sessions: true, reason: "", tiers: {} },
    { name: "cursor", label: "Cursor", sessions: true, reason: "", tiers: {} },
  ],
};
const IN_FLIGHT = [{ task: "TASK-1", title: "First", model: "opus · high", started: 40, url: "#demo-session-0001" }];
const NEXT = { task: "TASK-2", title: "Second", verdict: "waits", reason: "Sessions 4/4" };

/** A store each test disposes after it ends, so no subscription it follows outlives the test file. */
const made: SchedulerStore[] = [];
class Store extends SchedulerStore {
  constructor(...args: ConstructorParameters<typeof SchedulerStore>) {
    super(...args);
    made.push(this);
  }
}
afterEach(() => made.splice(0).forEach((store) => store.dispose()));

const answer = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(spelled(body)), { status }));
/** The body `/api/v1` refuses with. */
const refused = (message: string) => ({ error: { message } });

/** A `scheduler` stream that sends each change and stays open, as the server's does while idle. */
const open = (...changes: unknown[]) =>
  new Response(
    new ReadableStream({
      start(c) {
        for (const data of changes)
          c.enqueue(new TextEncoder().encode(`event: next\ndata: ${JSON.stringify(spelled(data))}\n\n`));
      },
    }),
    { headers: { "content-type": "text/event-stream" } },
  );
const ended = () =>
  new Response(new ReadableStream({ start: (c) => c.close() }), { headers: { "content-type": "text/event-stream" } });
/** What a `scheduler` change carries for the same status: the wire has no maps, and a list a server may omit is null. */
const CHANGE = {
  ...STATUS,
  sessionCap: null,
  capacityLimits: null,
  inFlight: null,
  next: null,
  pauses: null,
  blockedBy: null,
  sessionsByHarness: null,
};

/** The `scheduler` reads a fetcher was asked, as against the event streams it opened. */
const reads = (fetcher: ReturnType<typeof server>) => fetcher.mock.calls.filter(([url]) => url === "/api/v1/scheduler");
const scheduler = (fetcher: ReturnType<typeof server>) =>
  fetcher.mock.calls.filter(([url]) => String(url).startsWith("/api/v1/scheduler"));

/** A server that keeps the scheduler's settings as `PATCH /api/v1/admin` does and answers Admin's settings; a bad body is refused. The
 * `GET /api/v1/scheduler` answers `status` at position 7, or `read` whole; `stream` answers each event stream, else each open one
 * carries the status after every kept PATCH, as the server's push does. */
function server(
  opts: {
    down?: boolean;
    status?: unknown;
    read?: { body: unknown; status?: number };
    stream?: (opened: number) => Response;
  } = {},
) {
  let opened = 0;
  let enabled = true;
  let harness = "claude-code";
  let cap: number | null = null;
  const limits: Record<string, number | null> = { cpu: null, memory: null };
  const streams: ReadableStreamDefaultController[] = [];
  const settings = () => {
    const sessionCap = { harness, limit: cap ?? 4, source: cap === null ? "starpulse.toml" : "admin", configLimit: 4 };
    const capacityLimits = Object.fromEntries(
      [
        ["cpu", 80],
        ["memory", 85],
      ].map(([name, config]) => [
        name,
        {
          limit: limits[name] ?? config,
          source: limits[name] === null ? "starpulse.toml" : "admin",
          configLimit: config,
        },
      ]),
    );
    return { enabled, harness, sessionCap, capacityLimits };
  };
  const pushed = () =>
    new Response(new ReadableStream({ start: (c) => void streams.push(c) }), {
      headers: { "content-type": "text/event-stream" },
    });
  return vi.fn<typeof fetch>((url, init) => {
    if (opts.down) return Promise.reject(new Error("offline"));
    if (url === "/api/v1/harnesses") return answer(HARNESSES);
    if (String(url).startsWith("/api/v1/scheduler?from=")) return Promise.resolve((opts.stream ?? pushed)(opened++));
    if (url === "/api/v1/scheduler") {
      if (opts.read) return answer(opts.read.body, opts.read.status);
      return answer({ position: 7, status: opts.status ?? { ...STATUS, ...settings() } });
    }
    const sent = JSON.parse(String(init?.body)) as {
      autopilot?: unknown;
      harness?: unknown;
      sessionCap?: unknown;
      cpuLimit?: unknown;
      memoryLimit?: unknown;
    };
    for (const [name, value] of [
      ["cpu", sent.cpuLimit],
      ["memory", sent.memoryLimit],
    ] as const) {
      if (value === undefined) continue;
      if (value !== null && !(typeof value === "number" && value > 0 && value <= 100)) {
        return answer(refused(name + " limit must be a percent above 0 and at most 100"), 400);
      }
      limits[name] = value;
    }
    if ("sessionCap" in sent) {
      if (sent.sessionCap !== null && !(Number.isInteger(sent.sessionCap) && (sent.sessionCap as number) > 0)) {
        return answer(refused("session cap must be a whole number above zero"), 400);
      }
      cap = sent.sessionCap as number | null;
    }
    if (typeof sent.autopilot === "boolean") enabled = sent.autopilot;
    if (typeof sent.harness === "string") harness = sent.harness;
    const change = new TextEncoder().encode(
      `event: next\ndata: ${JSON.stringify(spelled({ ...CHANGE, ...settings() }))}\n\n`,
    );
    for (const stream of streams) stream.enqueue(change);
    return answer({
      autopilot: enabled,
      harness,
      quietHours: null,
      sessionCap: cap,
      cpuLimit: limits.cpu,
      memoryLimit: limits.memory,
      pauses: {},
    });
  });
}

describe("the Autopilot card's store", () => {
  it("follows scheduler from the position the read answered and takes each change as the card's status", async () => {
    const byHarness = [
      { harness: "claude-code", use: 1, limit: 3 },
      { harness: "cursor", use: 0, limit: 2 },
    ];
    const fetcher = server({
      stream: () => open({ ...CHANGE, enabled: false, inFlight: IN_FLIGHT, next: NEXT, sessionsByHarness: byHarness }),
    });
    const store = new Store(fetcher);

    await store.load();
    await vi.waitFor(() => expect(store.get().current?.on).toBe(false));

    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/scheduler?from=7",
      expect.objectContaining({ headers: { accept: "text/event-stream" } }),
    );
    expect(fetcher.mock.calls.map(([url]) => String(url))).not.toContain("/graphql");
    expect(store.get().current).toMatchObject({
      inFlight: IN_FLIGHT,
      next: NEXT,
      sessionsByHarness: { "claude-code": { use: 1, limit: 3 }, cursor: { use: 0, limit: 2 } },
    });
    store.dispose();
  });

  it("reads again at once when the position is lost, and follows from the new one", async () => {
    const fetcher = server({ stream: (n) => (n === 0 ? new Response("{}", { status: 410 }) : open()) });
    const store = new Store(fetcher);

    await store.load();
    await vi.waitFor(() => expect(reads(fetcher)).toHaveLength(2));
    await vi.waitFor(() => expect(scheduler(fetcher)).toHaveLength(4));
    store.dispose();
  });

  it("reads again after a pause when the server closes the stream, and stops following once disposed", async () => {
    vi.useFakeTimers();
    const fetcher = server({ stream: (n) => (n === 0 ? ended() : open()) });
    const store = new Store(fetcher);

    await store.load();
    await vi.advanceTimersByTimeAsync(2_000);
    expect(reads(fetcher).length).toBe(1);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(reads(fetcher).length).toBe(2);

    store.dispose();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(reads(fetcher).length).toBe(2);
    vi.useRealTimers();
  });

  it("reads the switch and each dimension's use against its limit, with the label and unit the card draws", async () => {
    const store = new Store(server());

    await store.load();

    const current = store.get().current!;
    expect(current.on).toBe(true);
    expect(current.harness).toBe("claude-code");
    expect(current.dimensions.map((d) => [d.name, d.label, d.used, d.limit, d.unit])).toEqual([
      ["cpu", "CPU", 41, 80, "%"],
      ["memory", "RAM", 58, 85, "%"],
      ["sessions", "Sessions", 2, 4, ""],
      ["review", "Review", 13, 24, " pts"],
    ]);
    expect(current.dimensions[0].detail).toContain("80%");
    expect(store.get().unavailable).toBe("");
    expect(store.get().harnesses.map((h) => h.name)).toEqual(["claude-code", "cursor"]);
  });

  it("defaults the harness to claude and carries pauses and per-harness session use when the server serves them", async () => {
    const pauses = [{ harness: "claude-code", until: 75_600, reason: "usage limit" }];
    const sessionsByHarness = [
      { harness: "claude-code", use: 1, limit: 3 },
      { harness: "cursor", use: 0, limit: 2 },
    ];
    const store = new Store(
      server({
        status: { ...STATUS, harness: undefined, pauses, sessionsByHarness },
      }),
    );

    await store.load();

    expect(store.get().current).toMatchObject({
      harness: "claude-code",
      pauses,
      sessionsByHarness: { "claude-code": { use: 1, limit: 3 }, cursor: { use: 0, limit: 2 } },
    });
  });

  it("selects another harness with a PATCH and shows the change the server pushes", async () => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();

    await store.setHarness("cursor");

    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ harness: "cursor" }),
    });
    await vi.waitFor(() => expect(store.get().current?.harness).toBe("cursor"));
    expect(store.get().phase).toEqual({ kind: "idle" });
  });

  it("has no session list and no pick while the server serves neither", async () => {
    const store = new Store(server());

    await store.load();

    expect(store.get().current).toMatchObject({ inFlight: null, next: null });
  });

  it("carries the session list and the next pick when the server serves them", async () => {
    const store = new Store(server({ status: { ...STATUS, inFlight: IN_FLIGHT, next: NEXT } }));

    await store.load();

    expect(store.get().current).toMatchObject({ inFlight: IN_FLIGHT, next: NEXT });
  });

  it("reads a dimension the card has no label for under its own name", async () => {
    const store = new Store(server({ status: { ...STATUS, dimensions: [{ name: "gpu", use: 1, limit: 2 }] } }));

    await store.load();

    expect(store.get().current?.dimensions[0]).toMatchObject({ name: "gpu", label: "gpu", unit: "" });
  });

  it.each([
    ["dimensions that are not an array", { ...STATUS, dimensions: "cpu" }],
    ["a switch that is not a boolean", { ...STATUS, enabled: "yes" }],
    ["a dimension with no limit", { ...STATUS, dimensions: [{ name: "cpu", use: 1 }] }],
    ["an inFlight that is not an array", { ...STATUS, inFlight: "TASK-1" }],
    ["an inFlight entry with no task", { ...STATUS, inFlight: [{ title: "First" }] }],
    ["a next with no task", { ...STATUS, next: { verdict: "waits" } }],
  ])("refuses an answer with %s and keeps the last good reading", async (_why, body) => {
    const store = new Store(server());
    await store.load();
    const bad = new Store(server({ status: body }));
    await bad.load();

    expect(bad.get()).toMatchObject({ current: null, unavailable: "the server's answer is not a scheduler status" });
    expect(store.get().current).not.toBeNull();
  });

  it("names why the status cannot be read", async () => {
    const down = new Store(server({ down: true }));
    const none = new Store(server({ read: { body: refused("this instance runs no scheduler"), status: 404 } }));
    const failed = new Store(server({ read: { body: {}, status: 503 } }));

    await down.load();
    await none.load();
    await failed.load();

    expect(down.get()).toMatchObject({ current: null, unavailable: "the server did not answer" });
    expect(none.get()).toMatchObject({ current: null, unavailable: "this instance runs no scheduler" });
    expect(failed.get()).toMatchObject({ current: null, unavailable: "the server answered 503" });
  });

  it("keeps the last reading when a later read fails", async () => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();
    fetcher.mockImplementationOnce(() => Promise.reject(new Error("offline")));

    await store.load();

    expect(store.get().current?.on).toBe(true);
    expect(store.get().unavailable).toBe("the server did not answer");
  });

  it("turns admission off by PATCHing {autopilot} and shows the change the server pushes", async () => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();

    await store.setOn(false);

    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ autopilot: false }),
    });
    await vi.waitFor(() => expect(store.get().current?.on).toBe(false));
    expect(store.get().phase).toEqual({ kind: "idle" });
  });

  it("says why a change was refused, leaves the switch as it was, and clears on dismiss", async () => {
    const read = server();
    const fetcher = vi.fn<typeof fetch>((url, init) =>
      init?.method === "PATCH"
        ? answer(refused("Autopilot changes are taken only from loopback or a private address"), 403)
        : read(url, init),
    );
    const store = new Store(fetcher);
    await store.load();

    await store.setOn(false);

    expect(store.get().phase).toEqual({
      kind: "refused",
      reason: "Autopilot changes are taken only from loopback or a private address",
    });
    expect(store.get().current?.on).toBe(true);

    store.dismiss();

    expect(store.get().phase).toEqual({ kind: "idle" });
  });

  it("says the change did not reach the server when the server is down", async () => {
    const store = new Store(server({ down: true }));

    await store.setOn(false);

    expect(store.get().phase).toEqual({ kind: "refused", reason: "the change did not reach the server" });
  });

  it("reads the session cap with where it comes from, and null while the server does not serve it", async () => {
    const store = new Store(server());
    await store.load();
    expect(store.get().current!.sessionCap).toEqual({
      harness: "claude-code",
      limit: 4,
      source: "starpulse.toml",
      configLimit: 4,
    });

    const bare = new Store(server({ status: { ...STATUS, sessionCap: undefined } }));
    await bare.load();
    expect(bare.get().current!.sessionCap).toBeNull();
  });

  it("reads the cpu and memory limits with where they come from, and null while the server does not serve them", async () => {
    const store = new Store(server());
    await store.load();
    expect(store.get().current!.capacityLimits).toEqual({
      cpu: { limit: 80, source: "starpulse.toml", configLimit: 80 },
      memory: { limit: 85, source: "starpulse.toml", configLimit: 85 },
    });

    const bare = new Store(server({ status: STATUS }));
    await bare.load();
    expect(bare.get().current!.capacityLimits).toBeNull();

    const broken = new Store(server({ status: { ...STATUS, capacityLimits: { cpu: { limit: "high" } } } }));
    await broken.load();
    expect(broken.get().current).toBeNull();
  });

  it.each([
    ["cpu", "cpuLimit"],
    ["memory", "memoryLimit"],
  ] as const)("sets the %s limit by PATCHing {%s} and clears it with null", async (name, field) => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();

    await store.setLimit(name, 62.5);
    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ [field]: 62.5 }),
    });
    await vi.waitFor(() =>
      expect(store.get().current!.capacityLimits![name]).toMatchObject({ limit: 62.5, source: "admin" }),
    );

    await store.setLimit(name, null);
    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ [field]: null }),
    });
    await vi.waitFor(() => expect(store.get().current!.capacityLimits![name].source).toBe("starpulse.toml"));
  });

  it("says why the server refused a limit and keeps the one it had", async () => {
    const store = new Store(server());
    await store.load();

    await store.setLimit("cpu", 101);

    expect(store.get().phase).toEqual({
      kind: "refused",
      reason: "cpu limit must be a percent above 0 and at most 100",
    });
    expect(store.get().current!.capacityLimits!.cpu.limit).toBe(80);
  });

  it("reads every blocking gate with its use and limit, and the start-limit count", async () => {
    const blockedBy = [
      { name: "cpu", use: 95, limit: 80 },
      { name: "start-limit", use: 48, limit: 48, count: 3 },
    ];
    const store = new Store(server({ status: { ...STATUS, blockedBy } }));
    await store.load();
    expect(store.get().current!.blockedBy).toEqual([
      { name: "cpu", use: 95, limit: 80, count: null, waiting: null },
      { name: "start-limit", use: 48, limit: 48, count: 3, waiting: null },
    ]);

    const bare = new Store(server({ status: { ...STATUS, blockedBy: undefined } }));
    await bare.load();
    expect(bare.get().current!.blockedBy).toEqual([]);
  });

  it("sets the session cap by PATCHing {sessionCap} and clears it with null", async () => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();

    await store.setSessionCap(7);
    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ sessionCap: 7 }),
    });
    await vi.waitFor(() =>
      expect(store.get().current!.sessionCap).toEqual({
        harness: "claude-code",
        limit: 7,
        source: "admin",
        configLimit: 4,
      }),
    );

    await store.setSessionCap(null);
    expect(fetcher).toHaveBeenLastCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ sessionCap: null }),
    });
    await vi.waitFor(() => expect(store.get().current!.sessionCap!.source).toBe("starpulse.toml"));
  });

  it("says why the server refused a session cap and keeps the one it had", async () => {
    const store = new Store(server());
    await store.load();

    await store.setSessionCap(0);

    expect(store.get().phase).toEqual({ kind: "refused", reason: "session cap must be a whole number above zero" });
    expect(store.get().current!.sessionCap!.limit).toBe(4);
  });

  it("sends one change at a time", async () => {
    const fetcher = server();
    const store = new Store(fetcher);
    await store.load();
    fetcher.mockClear();

    await Promise.all([store.setOn(false), store.setOn(true)]);

    expect(fetcher.mock.calls.filter(([, init]) => init?.method === "PATCH")).toHaveLength(1);
  });
});

describe("a meter's level", () => {
  const d = (used: number, limit = 10): Dimension => ({
    name: "sessions",
    label: "Sessions",
    used,
    limit,
    unit: "",
    detail: "",
  });

  it("is quiet under 80% of the limit, near from there to the limit, and over past it", () => {
    expect([d(7), d(8), d(10), d(11)].map(level)).toEqual(["ok", "near", "near", "over"]);
  });
});
