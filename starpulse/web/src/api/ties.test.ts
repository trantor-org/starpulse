import { describe, expect, it } from "vitest";
import { deriveTies } from "./ties";

type Sub = { state: string; machine: string; when?: string };
const flow = (
  name: string,
  over: {
    submachines?: Sub[];
    launches?: Record<string, { skill: string | null; machine: string | null }>;
  } = {},
) =>
  ({
    name,
    machine: {
      name,
      states: [{ id: "work" }],
      submachines: over.submachines ?? [],
      launches: over.launches ?? {},
    },
  }) as never;

describe("deriveTies", () => {
  const flows = [
    flow("board", {
      submachines: [{ state: "in_progress", machine: "in-progress" }],
      launches: { sweep: { skill: "auditing", machine: null }, tick: { skill: null, machine: "scheduler" } },
    }),
    flow("in-progress", { submachines: [{ state: "pr", machine: "triage", when: "a PR is open" }] }),
    flow("triage", { submachines: [{ state: "work", machine: "evals" }] }),
    flow("evals"),
    flow("auditing"),
    flow("scheduler"),
  ];

  it("takes the Board's first submachine as the In Progress machine, and nests a machine under the one that enters it, else under In Progress", () => {
    const d = deriveTies(flows);

    expect([d["in-progress"], d.triage, d.evals, d.auditing].map((m) => [m.parent, m.chain])).toEqual([
      [null, []],
      ["in-progress", []],
      ["triage", ["triage"]],
      ["in-progress", []],
    ]);
  });

  it("lists a declared tie before a DAG launch's, each with where it enters", () => {
    const d = deriveTies(flows);

    expect(d.triage.ties).toEqual([
      { kind: "declared", machine: "in-progress", state: "pr", dag: null, when: "a PR is open" },
    ]);
    expect(d.auditing.ties).toEqual([{ kind: "dag", machine: null, state: null, dag: "sweep", when: "" }]);
    expect(d.scheduler.ties.map((t) => t.dag)).toEqual(["tick"]);
  });

  it("nothing nests without an In Progress machine", () => {
    const d = deriveTies([flow("board"), flow("triage")]);

    expect([d.triage.parent, d.triage.chain]).toEqual([null, []]);
  });

  it("breaks a loop of declared ties back to the In Progress machine", () => {
    const loop = [
      flows[0],
      flows[1],
      flow("a", { submachines: [{ state: "x", machine: "b" }] }),
      flow("b", { submachines: [{ state: "x", machine: "a" }] }),
    ];

    const d = deriveTies(loop);

    expect([d.a.parent, d.b.parent]).toEqual(["in-progress", "a"]);
  });
});
