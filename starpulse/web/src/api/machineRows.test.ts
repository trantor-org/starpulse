import { describe, expect, it } from "vitest";
import type { GraphMachine, MachineHistoryEntryV1 } from ".";
import { newestRows, trailRows } from "./machineRows";
import type { Ask } from "./v1";

const entry = (over: Partial<MachineHistoryEntryV1>): MachineHistoryEntryV1 => ({
  id: "row",
  machine: "build",
  key: "PROJ-1",
  keyLabel: "PROJ",
  keyZeros: "",
  keyNumber: 1,
  keySuffix: "",
  taskId: "u1",
  from: null,
  to: "coding",
  event: "START",
  by: null,
  occurredOn: 10,
  latest: true,
  final: false,
  ...over,
});

/** A server of the history list alone, and what it was asked. */
function fake(history: MachineHistoryEntryV1[]) {
  const asked: string[] = [];
  const ask: Ask = async <T>(url: string) => {
    asked.push(decodeURIComponent(url));
    return { position: 7, history, nextPageToken: "", totalSize: history.length } as T;
  };
  return { ask, asked };
}

const BUILD = {
  name: "build",
  states: [],
  transitions: [{ source: "coding", target: "coding", event: "SAVE" }],
} as unknown as GraphMachine;

describe("a machine's history as rows", () => {
  it("keeps the newest entry of a machine with no history, though it moved nothing", async () => {
    const { ask } = fake([entry({ machine: "harness", from: "active", to: "active", event: "NOTED" })]);
    const drawn = { name: "harness", stateOnly: true, states: [], transitions: [] } as unknown as GraphMachine;

    const rows = await trailRows(ask, "PROJ-1", "harness", [drawn]);

    expect(rows.find((r) => r.machine === "harness")!.trail).toEqual([{ state: "active", event: "NOTED", at: 10 }]);
  });

  it("holds where each thing is now, the lane a move left beside it, and no thing with no recorded state", async () => {
    const { ask, asked } = fake([
      entry({ machine: "board", from: "ready", to: "in_progress", occurredOn: 12 }),
      entry({}),
      entry({ machine: "launch", to: null }),
    ]);

    const { position, items } = await newestRows(ask, "-", "open=true");

    expect(asked).toEqual(["/api/v1/machines/-/history?pageSize=500&filter=open=true AND latest=true"]);
    expect(position).toBe(7);
    expect(items.map((r) => [r.machine, r.id, r.task, r.state, r.from, r.active])).toEqual([
      ["board", "PROJ-1", "PROJ-1", "in_progress", "ready", 12],
      ["build", "PROJ-1", "PROJ-1", "coding", null, 10],
    ]);
  });

  it("builds a trail oldest first, of the steps that moved the task or that its machine declares", async () => {
    const { ask, asked } = fake([
      entry({ from: "coding", to: "testing", event: "TEST", occurredOn: 14 }),
      entry({ from: "coding", event: "NOISE", occurredOn: 13, latest: false }),
      entry({ from: "coding", event: "SAVE", occurredOn: 12, latest: false }),
      entry({ latest: false }),
    ]);

    const rows = await trailRows(ask, "PROJ-1", "build", [BUILD]);

    expect(asked).toEqual(["/api/v1/machines/build/history?pageSize=500&filter=taskId=PROJ-1"]);
    expect(rows.map((r) => [r.machine, r.state, r.steps, r.trail!.map((s) => s.event)])).toEqual([
      ["build", "testing", 3, ["START", "SAVE", "TEST"]],
    ]);
  });

  it("leaves out an event its machine counts as no step, though the machine declares it from there", async () => {
    const noting = {
      ...BUILD,
      transitions: [{ source: "coding", target: "coding", event: "NOTED" }],
      unstepped: ["NOTED"],
    };
    const { ask } = fake([entry({ from: "coding", event: "NOTED", occurredOn: 12 }), entry({ latest: false })]);

    const [row] = await trailRows(ask, "PROJ-1", "build", [noting as GraphMachine]);

    expect([row!.steps, row!.trail!.map((s) => s.event)]).toEqual([1, ["START"]]);
  });

  it("counts one step of a task whose only entry left no state", async () => {
    const [row] = await trailRows(fake([entry({})]).ask, "PROJ-1", "build", [BUILD]);

    expect([row!.steps, row!.trail]).toEqual([1, [{ state: "coding", event: "START", at: 10 }]]);
  });

  it("gives a lane path each lane once in a row, and an empty one to a task whose lanes were never recorded", async () => {
    const lanes = fake([
      entry({ machine: "board", from: "ready", to: "ready", occurredOn: 12 }),
      entry({ machine: "board", from: "backlog", to: "ready", occurredOn: 11 }),
      entry({ machine: "board", to: "backlog" }),
    ]);

    const [path] = await trailRows(lanes.ask, "PROJ-1", "board", []);
    const [none] = await trailRows(fake([]).ask, "PROJ-2", "board", []);

    expect(path!.trail!.map((s) => s.state)).toEqual(["backlog", "ready"]);
    // the newest entry stayed in its lane, so the lane left is the last step's
    expect(path!.from).toBe("backlog");
    expect([none!.id, none!.trail]).toEqual(["PROJ-2", []]);
  });
});
