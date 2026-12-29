import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { UPDATING } from "../render/connection";
import { HudStore } from "../render/hud";
import { linkHandlers } from "../render/hudCompose";
import { pageBuild } from "./pageBuild";
import { IDLE_MS } from "./reload";
import { RETRY_CAP_MS } from "./retry";
import { openStream } from "./pageStream";
import { spelled } from "../tests/spelled";

const MACHINE = {
  name: "board",
  states: [{ id: "ready", initial: true, final: false, role: null, priority: 0 }],
  transitions: [],
  children: [],
  parents: [],
  geometry: { levels: [], review: null },
};
const HEALTH = { components: [{ name: "board", ready: true, detail: "" }], build: "b1", restarting: false, at: 1000 };
/** The 422 of a release newer than the page, which no longer takes a field the page's stream query sends. */
const refusal = (clientStale: { client: string; served: string } | null) => ({
  error: {
    code: 422,
    status: "INVALID_ARGUMENT",
    message: "invalid request: view",
    details: [{ reason: "UNKNOWN_FIELD", metadata: { field: "view", accepts: ["from", "sessions"], clientStale } }],
  },
});
const REFUSAL = refusal({ client: "", served: "f00dfeed" });

/** A server whose reads answer and whose stream connect is refused with `refusal`. */
function server(refusal: object) {
  const seen: string[] = [];
  const connects: number[] = [];
  const post = async (url: string) => {
    seen.push(url);
    if (url.startsWith("/api/v1/stream?"))
      return (connects.push(Date.now()), Response.json(spelled(refusal), { status: 422 }));
    if (url === "/api/v1/board")
      return Response.json(
        spelled({
          taskPrefix: "TASK",
          roles: { initial: "ready", final: "ready", startable: [], lanes: ["ready"] },
          views: {},
        }),
      );
    if (url === "/api/v1/machines/board") return Response.json(spelled(MACHINE));
    if (url.startsWith("/api/v1/machines?")) return Response.json(spelled({ machines: [MACHINE], nextPageToken: "" }));
    return Response.json(
      spelled({
        position: 7,
        tasks: [],
        milestones: [],
        sessions: [],
        rows: [],
        taskRelations: [],
        items: [],
        nextPageToken: "",
      }),
    );
  };
  /** The fake time between each stream connect and the one before it. */
  const gaps = () => connects.slice(1).map((at, i) => at - connects[i]);
  return {
    post,
    gaps,
    streams: () => seen.filter((u) => u.startsWith("/api/v1/stream?")).length,
    reads: () => seen.filter((u) => u === "/api/v1/board").length,
  };
}

function open(refusal: object) {
  const s = server(refusal),
    hud = new HudStore();
  const notes = linkHandlers(hud, { link: "live", lastAt: null, updating: false }, () => true);
  const watch = (on: { health(h: typeof HEALTH): void }) => (on.health(HEALTH), { close() {} });
  const stream = openStream({ snapshot: () => {}, live: () => {}, ...notes }, s.post, watch, "kanban");
  return { ...s, hud, stream };
}

describe("openStream on a page older than the served release", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps reconnecting after a 422 that does not call the client stale", async () => {
    const s = open(refusal(null));
    await vi.advanceTimersByTimeAsync(10);

    expect(s.streams()).toBeGreaterThan(1);
    expect(pageBuild.outdated()).toBe(false);
    s.stream.close();
  });

  it("spaces reconnects by a growing delay up to RETRY_CAP_MS while its reads succeed and its stream is refused", async () => {
    const s = open(refusal(null));
    await vi.advanceTimersByTimeAsync(5 * RETRY_CAP_MS);

    // the first gap is the immediate reconnect of a single drop
    expect(s.gaps()[0]).toBeLessThan(10);
    expect(s.gaps().slice(1, 7)).toEqual([250, 500, 1000, 2000, RETRY_CAP_MS, RETRY_CAP_MS]);
    s.stream.close();
  });

  it("opens no further connection, marks the page outdated and draws the reload note", async () => {
    const s = open(REFUSAL);
    await vi.advanceTimersByTimeAsync(2 * RETRY_CAP_MS);
    s.stream.view("star-map");
    s.stream.wantJobs();
    await vi.advanceTimersByTimeAsync(2 * RETRY_CAP_MS);

    expect([s.streams(), s.reads()]).toEqual([1, 1]);
    expect(pageBuild.outdated()).toBe(true);
    expect(s.hud.get()).toMatchObject({ live: "wait", note: UPDATING });
    await vi.dynamicImportSettled();
    s.stream.close();
  });

  it("reloads itself, left open, once the server names a newer build that no longer answers its reads", async () => {
    const reload = vi.fn(),
      ignored = () => {};
    const before = server(refusal(null));
    let build = "b1";
    const post = async (url: string) =>
      build === "b1" ? before.post(url) : Response.json({ error: { code: 404 } }, { status: 404 });
    const watch = (on: { health(h: typeof HEALTH): void }) => (on.health({ ...HEALTH, build }), { close() {} });
    const notes = linkHandlers(new HudStore(), { link: "live", lastAt: null, updating: false }, () => false);
    const stream = openStream({ snapshot: () => {}, live: () => {}, ...notes }, post, watch, "kanban");
    await vi.advanceTimersByTimeAsync(10);
    vi.stubGlobal("location", { reload });
    vi.stubGlobal("document", {
      querySelector: () => null,
      activeElement: null,
      hidden: false,
      addEventListener: ignored,
      removeEventListener: ignored,
    });
    vi.stubGlobal("addEventListener", ignored);
    vi.stubGlobal("removeEventListener", ignored);

    build = "b2";
    await vi.advanceTimersByTimeAsync(RETRY_CAP_MS);
    await vi.dynamicImportSettled();
    expect(reload).not.toHaveBeenCalled(); // someone may still be using it
    await vi.advanceTimersByTimeAsync(2 * IDLE_MS);

    expect(reload).toHaveBeenCalledTimes(1);
    stream.close();
  });
});
