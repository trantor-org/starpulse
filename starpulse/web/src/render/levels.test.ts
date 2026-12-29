import { describe, expect, it } from "vitest";
import {
  BOARD,
  drawnFlow,
  hostOf,
  openName,
  opens,
  pathKey,
  pathTo,
  startPath,
  taskKicker,
  taskTraits,
  tree,
  type Level,
  type Path,
} from "./levels";
import { deriveTies, stepMachines } from "../api/ties";
import { search } from "../features/level/search";
import { merge } from "./sky";
import { backStep, levelParam } from "../shared/nav";
import type { Machine, Snapshot } from "../api";

const machine = (ids: string[], submachines: Machine["submachines"] = [], source?: string): Machine => ({
  ...(source ? { source } : {}),
  states: ids.map((id, i) => ({ id, name: id.replace(/_/g, " "), initial: i === 0, final: false })),
  transitions: [],
  submachines,
});
// The live shape: the Board opens In Progress into the delivery machine, which opens pr_opened into CR triage.
const SNAP: Snapshot = {
  graphs: ["board", "in-progress", "triaging-cr-reviews", "auditing-docs", "graph-traversal", "runs"],
  flows: [
    {
      name: "board",
      agents: [],
      machine: machine(
        ["ready", "in_progress", "review"],
        [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
      ),
    },
    {
      name: "in-progress",
      agents: [],
      machine: machine(
        ["worktree_ready", "pr_opened"],
        [
          {
            state: "pr_opened",
            machine: "triaging-cr-reviews",
            exits: {},
            parent: "in-progress",
            when: "a PR is open",
          },
        ],
      ),
    },
    { name: "triaging-cr-reviews", agents: [], machine: machine(["fetch", "done"]) },
  ],
  dags: [],
  settled: {},
  error: null,
  now: 0,
};
const T = tree(SNAP);
const IN_PROGRESS: Path = [...BOARD, { kind: "state", id: "in_progress" }];
const DELIVERY: Path = [...IN_PROGRESS, { kind: "machine", flow: "in-progress" }];

describe("the level tree", () => {
  it("opens the Board's sub-flow under its state and a child under its parent, and no machine nothing declares", () => {
    expect(T.subs).toEqual({ in_progress: ["in-progress"] });
    expect(T.children).toEqual({
      "in-progress": [{ state: "pr_opened", machine: "triaging-cr-reviews", when: "a PR is open" }],
    });
  });

  it("finds the path down to a declared machine, and none to another", () => {
    expect(pathTo(T, "in-progress")).toEqual(DELIVERY);
    expect(pathTo(T, "auditing-docs")).toBeNull();
    expect(pathTo(T, "triaging-cr-reviews")).toEqual([...DELIVERY, { kind: "machine", flow: "triaging-cr-reviews" }]);
  });
});

describe("a mapped machine", () => {
  const mapped: Snapshot = {
    ...SNAP,
    graphs: [...SNAP.graphs, "ci"],
    flows: [...SNAP.flows, { name: "ci", agents: [], machine: machine(["opened", "running"], [], "GitHub") }],
  };

  it("is found in the level tree by flow name, and only a machine that names a source is", () => {
    expect(tree(mapped).sources).toEqual({ ci: "GitHub" });
    expect(tree(SNAP).sources).toEqual({});
  });

  it("puts its source in a task's kicker, and a local machine's kicker names none", () => {
    expect(taskKicker("ci", "running", tree(mapped).sources!.ci)).toBe("task · ci · mapped from GitHub · running");
    expect(taskKicker("in-progress", "pr_opened")).toBe("task · in-progress · pr_opened");
  });
});

describe("old URLs", () => {
  it("map each retired page to the level that draws it", () => {
    expect(startPath("/board", "", null, T)).toEqual(BOARD);
    expect(startPath("/runs", "", null, T)).toEqual(BOARD);
    expect(startPath("/flow/in-progress", "", null, T)).toEqual(DELIVERY);
    expect(startPath("/flow/triaging-cr-reviews", "", null, T)).toEqual(pathTo(T, "triaging-cr-reviews"));
    expect(startPath("/", "#sec-triaging-cr-reviews", null, T)).toEqual(pathTo(T, "triaging-cr-reviews"));
  });

  it("reopen the cached path at the root, and the Board when there is none or it names a machine that is gone", () => {
    expect(startPath("/", "", DELIVERY, T)).toEqual(DELIVERY);
    expect(startPath("/", "", null, T)).toEqual(BOARD);
    expect(startPath("/", "", [...IN_PROGRESS, { kind: "machine", flow: "retired-skill" }], T)).toEqual(BOARD);
    expect(startPath("/flow/retired-skill", "", DELIVERY, T)).toEqual(BOARD);
  });

  it("fall back to the Board from a cached DAGs level, which the Star Map no longer has", () => {
    const dags = [...BOARD, { kind: "dags" }] as unknown as Path;

    expect(startPath("/", "", dags, T)).toEqual(BOARD);
  });

  it("open the Board from a saved fold address, a level the Star Map no longer has", () => {
    const fold = [...BOARD, { kind: "fold", dags: ["a", "b"], crit: ["a: writes X"] }] as unknown as Path;

    expect(startPath("/", "", fold, T)).toEqual(BOARD);
  });
});

describe("one flow under several Board states", () => {
  // The live shape of the mapped CI machine: In Progress and Review each open the same `ci` flow.
  const shared: Snapshot = {
    graphs: ["board", "in-progress", "ci", "runs"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: machine(
          ["ready", "in_progress", "review"],
          [
            { state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" },
            { state: "in_progress", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
            { state: "review", machine: "ci", exits: {}, parent: "board", when: "a PR is open" },
          ],
        ),
      },
      { name: "in-progress", agents: [], machine: machine(["worktree_ready"]) },
      { name: "ci", agents: [], machine: machine(["opened", "running"]) },
    ],
    dags: [],
    settled: {},
    error: null,
    now: 0,
  };
  const S = tree(shared);
  const under = (state: string): Path => [...BOARD, { kind: "state", id: state }, { kind: "machine", flow: "ci" }];

  it("lists the flow under each host", () => {
    expect(S.subs).toEqual({ in_progress: ["in-progress", "ci"], review: ["ci"] });
  });

  it("resolves the (state, flow) pair to its own level, and a bare flow to its first host", () => {
    expect(pathTo(S, "ci", "review")).toEqual(under("review"));
    expect(pathTo(S, "ci", "in_progress")).toEqual(under("in_progress"));
    expect(pathTo(S, "ci")).toEqual(under("in_progress"));
    expect(pathTo(S, "ci", "ready")).toBeNull();
    expect(pathKey(under("review"))).toBe("board/review/ci");
  });

  it("names the Board state a level sits under", () => {
    expect(hostOf(under("review"))).toBe("review");
    expect(hostOf(BOARD)).toBeUndefined();
  });

  it("reopens a cached path under either host, and the Board when the flow is not under that state", () => {
    expect(startPath("/", "", under("review"), S)).toEqual(under("review"));
    expect(startPath("/", "", under("in_progress"), S)).toEqual(under("in_progress"));
    expect(startPath("/", "", under("ready"), S)).toEqual(BOARD);
  });
});

describe("the machine whose states a level draws", () => {
  it("is the one a Board state opens first, and a machine level's own", () => {
    const at: Level[] = [
      { kind: "state", id: "in_progress" },
      { kind: "machine", flow: "ci" },
      { kind: "state", id: "review" },
      { kind: "board" },
    ];
    expect(at.map((l) => drawnFlow(T.subs, l))).toEqual(["in-progress", "ci", null, null]);
  });
});

describe("machines entered from the top, each a level of its own", () => {
  // The server's derivation (machine_ties.py): In Progress is the top, audit is entered from it, scan from audit, lint from scan.
  const derived = (name: string, parent: string | null, chain: string[]) => ({
    name,
    agents: [],
    machine: machine(["a", "b"]),
    parent,
    chain,
    ties: [],
  });
  const deep: Snapshot = {
    graphs: ["board", "in-progress", "audit", "scan", "lint", "runs"],
    flows: [
      {
        name: "board",
        agents: [],
        machine: machine(
          ["ready", "in_progress"],
          [{ state: "in_progress", machine: "in-progress", exits: {}, parent: "board", when: "" }],
        ),
      },
      derived("in-progress", null, []),
      derived("audit", "in-progress", []),
      derived("scan", "audit", ["audit"]),
      derived("lint", "scan", ["audit", "scan"]),
    ],
    dags: [],
    settled: {},
    error: null,
    now: 0,
  };
  const D = tree(deep);
  const down = (...flows: string[]): Path => [
    ...IN_PROGRESS,
    ...flows.map((flow): Level => ({ kind: "machine", flow })),
  ];

  it("opens one level per machine above it, and the top machine is the state level itself", () => {
    expect(pathTo(D, "in-progress")).toEqual(IN_PROGRESS);
    expect(pathTo(D, "audit")).toEqual(down("audit"));
    expect(pathTo(D, "lint")).toEqual(down("audit", "scan", "lint"));
    expect(pathKey(down("audit", "scan", "lint"))).toBe("board/in_progress/audit/scan/lint");
  });

  it("writes in `open=` the name that opens a level again, and none for a state level or the Board", () => {
    expect([IN_PROGRESS, down("audit"), down("audit", "scan", "lint"), BOARD].map((p) => openName(D, p))).toEqual([
      null,
      "audit",
      "lint",
      null,
    ]);
  });

  it("reopens a cached deep path while its chain still holds, and the Board when it does not", () => {
    expect(startPath("/", "", down("audit", "scan", "lint"), D)).toEqual(down("audit", "scan", "lint"));
    expect(startPath("/", "", down("lint"), D)).toEqual(BOARD);
  });

  it("opens the level `open=` names over the cached one, and the Board over it for a machine that is gone", () => {
    expect(startPath("/", "", down("audit"), D, "scan")).toEqual(down("audit", "scan"));
    expect(startPath("/", "", down("audit"), D, "gone")).toEqual(BOARD);
    expect(startPath("/", "", null, D, "in-progress")).toEqual(IN_PROGRESS);
  });

  it("reads `open=` on a demo page, whose address is a file under a folder, not a graph name", () => {
    expect(startPath("/starpulse-demo/pr-1/starpulse.html", "", null, D, "scan")).toEqual(down("audit", "scan"));
  });
});

describe("every way into a machine", () => {
  const link = (state: string, name: string, exits = {}) => ({ state, machine: name, exits, parent: "", when: "" });
  const all = [
    [
      "board",
      ["ready", "in_progress"],
      [link("in_progress", "in-progress", { recorded: "REVIEW" }), link("ready", "intake")],
    ],
    ["intake", ["open"], [link("open", "intake-check")]],
    ["intake-check", ["start"], []],
    [
      "in-progress",
      ["build", "qa", "deliver"],
      [
        link("build", "build", { done: "QA" }),
        link("build", "doc-audit"),
        link("qa", "qa", { done: "OUT" }),
        link("deliver", "deliver", { ready: "OUT" }),
      ],
    ],
    ["build", ["discovery"], [link("discovery", "ui-design")]],
    ["qa", ["code", "done"], []],
    ["deliver", ["pr_opened"], [link("pr_opened", "ci")]],
    ["ui-design", ["start"], []],
    ["doc-audit", ["start", "reading"], []],
    ["ci", ["opened", "running"], []],
    ["alert", ["firing"], [link("firing", "alert-notice")]],
    ["alert-notice", ["sent"], []],
    ["merge-rebase", ["rebasing"], []],
  ].map(([name, ids, links]) => ({
    ...machine(
      ids as string[],
      (links as object[]).map((l) => ({ ...l, parent: name })) as never,
      name === "ci" ? "GitHub" : undefined,
    ),
    name: name as string,
    ...(name === "qa" && { lenses: true as const }),
  }));
  const steps = stepMachines(all),
    flows = all.filter((m) => !steps.includes(m.name)).map((m) => ({ name: m.name, agents: [], machine: m }));
  const flowTies = deriveTies(flows as never, all as never);
  const S = merge({
    graphs: flows.map((f) => f.name),
    flows: flows.map((f) => (f.name === "board" ? f : { ...f, ...flowTies[f.name] })),
    steps,
    roles: { working: "in_progress" },
    dags: [],
    settled: {},
    error: null,
    now: 0,
  } as unknown as Snapshot);
  const ways: [string, (name: string) => Path][] = [
    [
      "search",
      (name) => {
        const hit = search(name, { tree: S.tree, states: [], counts: {}, cards: [] }).find((h) => h.label === name);
        return hit?.target.kind === "machine" ? hit.target.path : BOARD;
      },
    ],
    ["/flow/<name>", (name) => startPath(`/flow/${name}`, "", null, S.tree)],
    ["#sec-<name>", (name) => startPath("/", `#sec-${name}`, null, S.tree)],
    ["?open=", (name) => startPath("/", "", null, S.tree, levelParam(`?open=${name}`))],
    ["?focus=", (name) => startPath("/", "", null, S.tree, levelParam(`?focus=${name}`))],
  ];

  it("leaves out the machines that hold a step of a phase, and keeps the lenses' and a third party's", () => {
    expect(steps.sort()).toEqual(["build", "deliver", "doc-audit", "ui-design"]);
  });

  it.each(ways)(
    "opens %s of In Progress and of qa on In Progress, and of a third party's machine on its own screen",
    (_, open) => {
      expect([open("in-progress"), open("qa")]).toEqual([IN_PROGRESS, IN_PROGRESS]);
      expect(open("ci")).toEqual([...IN_PROGRESS, { kind: "machine", flow: "ci" }]);
    },
  );

  it.each(ways)("opens %s of a step machine, or of one no phase or Board state leads to, on the Board", (_, open) => {
    for (const name of [...steps, "alert", "alert-notice", "merge-rebase"]) expect(open(name)).toEqual(BOARD);
  });

  it.each(ways)("opens %s of a machine declared under another Board state's machine below that machine", (_, open) => {
    const intake: Path = [...BOARD, { kind: "state", id: "ready" }, { kind: "machine", flow: "intake" }];
    expect(open("intake-check")).toEqual([...intake, { kind: "machine", flow: "intake-check" }]);
  });

  it("counts on the In Progress sun only the machines that open", () => {
    expect(S.subs.in_progress).toEqual(["in-progress", "ci"]);
  });

  it("opens a Board state from its sun, and nothing from a phase's or a step's", () => {
    expect(opens(BOARD, "in_progress")).toEqual({ kind: "state", id: "in_progress" });
    expect(opens(IN_PROGRESS, "build")).toBeNull();
    expect(opens([...IN_PROGRESS, { kind: "machine", flow: "ci" }], "running")).toBeNull();
  });

  it("falls back to the Board for a saved path of a screen that is gone", () => {
    const build = { kind: "phase", id: "build" } as unknown as Level;
    for (const gone of [[build], [build, { kind: "machine", flow: "ui-design" }], [{ kind: "machine", flow: "qa" }]])
      expect(startPath("/", "", [...IN_PROGRESS, ...(gone as Level[])], S.tree)).toEqual(BOARD);
  });

  it("steps back one screen at a time on Escape and right-click, once no panel is open and no zoom is held", () => {
    const back = (path: Path) => backStep({ panel: false, zoomed: false, depth: path.length });
    expect([IN_PROGRESS, BOARD].map(back)).toEqual(["up", null]);
    expect(backStep({ panel: true, zoomed: false, depth: IN_PROGRESS.length })).toBe("panel");
  });
});

describe("the tooltip on each state indicator the Star Map draws", () => {
  it("names a task dot's tier: deep, standard, or other for a person or fast", () => {
    expect(taskTraits("deep", false)).toBe(" · deep agent");
    expect(taskTraits("standard", false)).toBe(" · standard agent");
    expect(taskTraits("fast", false)).toBe(" · other");
    expect(taskTraits(undefined, false)).toBe(" · other");
  });

  it("says a task dot has activity now only while it has", () => {
    expect(taskTraits("deep", true)).toBe(" · deep agent · activity now");
  });
});
