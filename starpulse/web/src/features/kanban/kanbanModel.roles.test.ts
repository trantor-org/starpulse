// The Kanban model over a Board whose States are renamed: the snapshot's roles say which State is which.
import { describe, expect, it } from "vitest";
import type { Snapshot } from "../../api";
import { merge } from "../../render/sky";
import { KEEPS_DEFAULT, type BoardKeeps } from "../../shared/boardKeep";
import { kanbanTasks } from "./kanbanModel";
import { RENAMED_NAMES, RENAMED_ROLES } from "./rolesFixtures";

const machine = { states: Object.entries(RENAMED_NAMES).map(([id, name]) => ({ id, name })), transitions: [] } as never;
const snapshot = (agents: { id: string; state: string; previous?: string; start_criteria?: unknown[] }[]): Snapshot => ({
  graphs: ["board"], dags: [], flows: [{ name: "board", machine, agents: agents.map((a) => ({ title: a.id, model: "", ...a })) }],
  pulls: {}, settled: {}, error: null, now: 600, roles: RENAMED_ROLES,
}) as unknown as Snapshot;

describe("the cards drawn from a snapshot with renamed States", () => {
  it("carry the snapshot's roles onto the sky", () => {
    expect(merge(snapshot([])).roles).toEqual(RENAMED_ROLES);
  });

  it("mark a card released when it moved from the waiting State to the ready State", () => {
    const cards = kanbanTasks(merge(snapshot([
      { id: "T-1", state: "todo", previous: "parked" }, { id: "T-2", state: "todo", previous: "inbox" }, { id: "T-3", state: "parked", previous: "todo" },
    ])));

    expect(cards.map((c) => [c.id, c.released])).toEqual([["T-1", true], ["T-2", false], ["T-3", false]]);
  });

  it("leave the finished State's cards off the open set a card's dependencies count", () => {
    const cards = kanbanTasks(merge(snapshot([
      { id: "T-1", state: "shipped" }, { id: "T-2", state: "doing", dependencies: ["T-1"] } as never,
    ])));

    expect(cards.find((c) => c.id === "T-2")!.openDeps).toBe(0);
  });

  describe("under a view's keep", () => {
    const NOON = Date.UTC(2026, 10, 26, 19, 0) / 1000; // 12:00 America/Phoenix
    const at = (state: string, id: string, ago: number) => ({ id, state, entered: NOON - ago }) as never;
    const ids = (keeps: BoardKeeps, now = NOON) => kanbanTasks({ ...merge({ ...snapshot([at("shipped", "D-new", 3600), at("shipped", "D-old", 30 * 3600), at("doing", "OPEN", 900 * 3600)]), now }), keeps }).map((c) => c.id);

    it("hold a Done card only as long as the Kanban's hours, and an open task whatever its age", () => {
      expect(ids({ ...KEEPS_DEFAULT, kanban: { keep: "hours", hours: 24 } })).toEqual(["D-new", "OPEN"]);
      expect(ids({ ...KEEPS_DEFAULT, kanban: { keep: "hours", hours: 48 } })).toEqual(["D-new", "D-old", "OPEN"]);
    });

    it("drop a Done card at America/Phoenix midnight, and once the clock passes any window keep the open task", () => {
      expect(ids({ ...KEEPS_DEFAULT, kanban: { keep: "midnight", hours: 24 } })).toEqual(["D-new", "OPEN"]);
      expect(ids({ ...KEEPS_DEFAULT, kanban: { keep: "midnight", hours: 24 } }, NOON + 13 * 3600)).toEqual(["OPEN"]);
      expect(ids({ ...KEEPS_DEFAULT, kanban: { keep: "hours", hours: 720 } }, NOON + 1000 * 3600)).toEqual(["OPEN"]);
    });

    it("drop every Done card when the Kanban keeps none, whatever the Star Map keeps", () => {
      expect(ids({ starmap: { keep: "hours", hours: 720 }, kanban: { keep: "off", hours: 24 } })).toEqual(["OPEN"]);
    });
  });

  it("name the open event criteria of a card in the waiting State and no other", () => {
    const start_criteria = [
      { id: "e1", kind: "event", gate: "start", subject: "deploy.applied", met: false },
      { id: "e2", kind: "event", gate: "start", subject: "done", met: true },
    ];
    const cards = kanbanTasks(merge(snapshot([{ id: "T-1", state: "parked", start_criteria }, { id: "T-2", state: "todo", start_criteria }])));

    expect(cards.map((c) => c.waitsOn)).toEqual([["deploy.applied"], []]);
  });
});
