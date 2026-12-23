// The page's grouping: the open tasks that link to one another, folded into sectors nested under the blocker each waits on.
import { describe, expect, it } from "vitest";
import { foldClusters, type ClusterTask } from "./foldClusters";
import { listed, waitsOn } from "./fixtures";
import type { ClusterCell, ClustersModel, TaskSummary } from "../../api";

const fold = (...tasks: ClusterTask[]) => foldClusters(tasks, { waiting: "Waiting" }, ["done"]);
const task = (id: string, waits: string[] = [], over: Partial<TaskSummary> = {}) =>
  listed(id, { state: "waiting", dependencies: waitsOn(...waits), ...over });
const parkedOn = (id: string, owner: string) =>
  listed(id, {
    dependencies: [{ kind: "INCIDENT", task: { id: owner, key: owner }, criterion: null, question: null }],
  });

const cells = (roots: readonly ClusterCell[]): ClusterCell[] => roots.flatMap((c) => [c, ...cells(c.children)]);
const all = (model: ClustersModel) => model.sectors.flatMap((s) => cells(s.roots));
const cell = (model: ClustersModel, id: string) => all(model).find((c) => c.id === id)!;
type Shape = [string, Shape[]];
const shape = (c: ClusterCell): Shape => [c.id, c.children.map(shape)];

describe("foldClusters", () => {
  it("places no task without an open link: none through a Done dependency, a retro's gate or an archived task", () => {
    const model = fold(
      task("T-1"),
      task("T-2", ["T-3"]),
      task("T-3", [], { state: "done" }),
      task("T-4", ["T-5"]),
      task("T-5", ["T-6"], { type: "retro" }),
      task("T-6"),
      task("T-7", ["T-99"]),
      task("T-8", ["T-9"]),
      task("T-9"),
    );

    expect(
      all(model)
        .map((c) => c.id)
        .sort(),
    ).toEqual(["T-8", "T-9"]);
    expect([model.open, model.linked]).toEqual([8, 2]);
  });

  it("takes whether a dependency has finished from its done", () => {
    const waits = (id: string, done: boolean) => waitsOn(id).map((d) => ({ ...d, done }));
    const model = fold(
      task("T-1"),
      task("T-2", [], { dependencies: waits("T-1", true) }),
      task("T-3"),
      task("T-4", [], { dependencies: waits("T-3", false) }),
    );

    expect(
      all(model)
        .map((c) => c.id)
        .sort(),
    ).toEqual(["T-3", "T-4"]);
  });

  it("makes one sector of two roots sharing a waiter, the waiter under the blocker holding most", () => {
    const model = fold(task("T-1"), task("T-2"), task("T-3", ["T-2"]), task("T-4", ["T-1", "T-2"]));

    expect(model.sectors).toHaveLength(1);
    expect(model.sectors[0].roots.map(shape)).toEqual([
      [
        "T-2",
        [
          ["T-3", []],
          ["T-4", []],
        ],
      ],
      ["T-1", []],
    ]);
    const waiter = cell(model, "T-4");
    expect([waiter.waitsOn, waiter.drawnUnder, waiter.alternates]).toEqual([["T-1", "T-2"], "T-2", ["T-1"]]);
  });

  it("gives a tie in what two blockers hold to the lowest id by number", () => {
    const model = fold(task("T-9"), task("T-10"), task("T-11", ["T-10", "T-9"]));

    expect([cell(model, "T-11").drawnUnder, cell(model, "T-11").alternates]).toEqual(["T-9", ["T-10"]]);
  });

  it("nests a chain to its depth, each group counting its own tasks and naming its lane", () => {
    const model = fold(task("T-1"), task("T-2", ["T-1"]), task("T-3", ["T-2"]), task("T-4", ["T-3"]));

    expect(model.sectors[0].roots.map(shape)).toEqual([["T-1", [["T-2", [["T-3", [["T-4", []]]]]]]]]);
    expect(all(model).map((c) => [c.id, c.count, c.held, c.heldDirect])).toEqual([
      ["T-1", 4, 3, 1],
      ["T-2", 3, 2, 1],
      ["T-3", 2, 1, 1],
      ["T-4", 1, 0, 0],
    ]);
    const third = cell(model, "T-3");
    expect([model.sectors[0].count, third.upstream, third.downstream, third.lane]).toEqual([
      4,
      ["T-1", "T-2"],
      ["T-4"],
      "Waiting",
    ]);
  });

  it("breaks a cycle at the lowest id, whichever order the tasks arrive in", () => {
    const tasks = [task("T-1", ["T-2"]), task("T-2", ["T-1"]), task("T-3", ["T-1"])];
    const model = fold(...tasks);

    expect(model.sectors.flatMap((s) => s.roots.map(shape))).toEqual([
      [
        "T-1",
        [
          ["T-2", []],
          ["T-3", []],
        ],
      ],
    ]);
    expect(fold(...[...tasks].reverse())).toEqual(model);
  });

  it("names a sector by the milestone most of its tasks share, else by its largest root", () => {
    const m5 = { milestone: "m-5" };
    const model = fold(
      task("T-1", [], m5),
      task("T-2", ["T-1"], m5),
      task("T-3", ["T-1"], m5),
      task("T-4", ["T-1"]),
      task("T-7", [], m5),
      task("T-8", ["T-7"], { milestone: "m-6" }),
    );

    expect(model.sectors.map((s) => [s.name, s.count])).toEqual([
      ["m-5", 4],
      ["T-7", 2],
    ]);
  });

  it("roots a parked task's sector at the incident owner and flags it", () => {
    const model = fold(task("T-5"), task("T-6", ["T-5"]), task("T-9"), parkedOn("T-1", "T-9"), task("T-2", ["T-1"]));

    expect(model.sectors.map((s) => [s.id, s.incident, s.roots.map((r) => r.id)])).toEqual([
      ["T-9", true, ["T-9"]],
      ["T-5", false, ["T-5"]],
    ]);
    expect(cell(model, "T-1").drawnUnder).toBe("T-9");
  });

  it("flags a sector holding an incident owner that is drawn under another blocker", () => {
    const model = fold(task("T-1"), task("T-2", ["T-1"]), parkedOn("T-3", "T-2"));

    expect(model.sectors.map((s) => [s.id, s.incident])).toEqual([["T-1", true]]);
  });

  it("ranks the Biggest blockers of the board, a sector and a subtree, each over its own tasks", () => {
    const model = fold(
      task("T-1"),
      task("T-2", ["T-1"]),
      task("T-3", ["T-2"]),
      task("T-4", ["T-1"]),
      task("T-10"),
      task("T-11", ["T-10"]),
    );
    const [first, second] = model.sectors;

    expect(model.blockers).toEqual([
      { id: "T-1", held: 3 },
      { id: "T-2", held: 1 },
      { id: "T-10", held: 1 },
    ]);
    expect(first.blockers).toEqual([
      { id: "T-1", held: 3 },
      { id: "T-2", held: 1 },
    ]);
    expect(second.blockers).toEqual([{ id: "T-10", held: 1 }]);
    expect(cell(model, "T-2").blockers).toEqual([{ id: "T-2", held: 1 }]);
    expect(cell(model, "T-4").blockers).toEqual([]);
  });
});
