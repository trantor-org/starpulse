// @vitest-environment jsdom
// A page that opens on another view holds no renderer: the feed alone reads the board, and reads only what the selected view draws.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RawTask, Snapshot } from "../api";
import { HudStore } from "./hud";
import { ADMIN_DEFAULTS } from "../features/admin/adminPrefs";
import { BoardKeepStore } from "../features/admin/boardKeep";
import { jobsData } from "../tests/jobsFixtures";

const stream = vi.hoisted(() => ({
  opened: [] as unknown[],
  snapshot: null as null | ((s: Snapshot) => void),
  close: vi.fn(),
  wantJobs: vi.fn(),
}));
vi.mock("../api/pageStream", async (original) => ({
  ...(await original<typeof import("../api/pageStream")>()),
  openStream: (handlers: { snapshot: (s: Snapshot) => void }, _post: unknown, _watch: unknown, view: unknown) => {
    stream.opened.push(view);
    stream.snapshot = handlers.snapshot;
    return { close: stream.close, wantJobs: stream.wantJobs };
  },
}));

const machine = {
  states: ["ready", "in_progress"].map((id, i) => ({ id, name: id, initial: i === 0, final: false })),
  transitions: [],
};
const task = (id: string, state: string): RawTask => ({ id, title: id, state, model: "standard", labels: [] });
const snap = (jobsRead?: boolean): Snapshot => ({
  graphs: ["board"],
  flows: [{ name: "board", agents: [task("TASK-1", "ready")], machine }],
  dags: [
    {
      id: "row",
      name: "temporal/deliver",
      status: "SUCCEEDED",
      runId: "r1",
      startedOn: "",
      finishedOn: "2026-10-11T00:00:00Z",
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [],
    },
  ],
  domains: [{ name: "Delivery", dags: [{ name: "temporal/deliver" }] }],
  cues: [],
  settled: {},
  error: null,
  now: 1_700_000_000,
  ...(jobsRead === undefined
    ? {}
    : {
        jobsRead,
        ...(jobsRead && {
          jobs: jobsData({
            now: 0,
            dags: [
              {
                id: "row",
                name: "temporal/deliver",
                status: "SUCCEEDED",
                runId: "r1",
                startedOn: "",
                finishedOn: "2026-10-11T00:00:00Z",
                schedule: [],
                rerun: null,
                startUrl: "",
                steps: [],
              },
            ],
            domains: [{ name: "Delivery", dags: [{ name: "temporal/deliver" }] }],
          }).model,
        }),
      }),
});

beforeEach(() => {
  stream.opened.length = 0;
  stream.close.mockClear();
  stream.wantJobs.mockClear();
});
afterEach(() => vi.useRealTimers());

const open = async (jobs?: boolean) => {
  const { boardFeed } = await import("./boardFeed");
  const hud = new HudStore();
  const feed = boardFeed(hud, () => ADMIN_DEFAULTS, new BoardKeepStore().keeps, jobs);
  feed.start();
  return { hud, feed };
};

describe("the Board's feed on a page without the Star Map", () => {
  it("opens a stream that asks for no other machines' rows and no jobs", async () => {
    await open();

    expect([stream.opened, stream.wantJobs.mock.calls.length]).toEqual([["kanban"], 0]);
  });

  it("fills the cards the Kanban draws from the first snapshot, with the jobs not yet read", async () => {
    const { hud, feed } = await open();

    stream.snapshot!(snap(false));

    await vi.waitFor(() => expect(hud.get().cards.map((c) => c.id)).toEqual(["TASK-1"]));
    expect(hud.get().jobsRead).toBe(false);
    feed.stop();
  });

  it("asks the stream for the jobs when the Jobs view is selected, and draws them once they are read", async () => {
    const { hud, feed } = await open();
    feed.wantJobs();
    expect(stream.wantJobs).toHaveBeenCalledTimes(1);

    stream.snapshot!(snap(true));

    await vi.waitFor(() => expect(hud.get().jobsRead).toBe(true));
    expect(hud.get().dagData?.model.rows.map((r) => r.name)).toEqual(["temporal/deliver"]);
    feed.stop();
  });

  it("closes its stream when stopped", async () => {
    const { feed } = await open();

    feed.stop();

    expect(stream.close).toHaveBeenCalledTimes(1);
  });
});
