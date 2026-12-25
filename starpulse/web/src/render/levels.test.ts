import { describe, expect, it } from "vitest";
import {
  BOARD,
  drawnFlow,
  hostOf,
  openName,
  opens,
  pathKey,
  pathTo,
  phaseOf,
  startPath,
  taskKicker,
  taskTraits,
  tree,
  type Level,
  type Path,
} from "./levels";
import { deriveTies } from "../api/ties";
import { crumbs } from "../features/level/Crumb";
import { search } from "../features/level/search";
import { build } from "./scene";
import { merge, Moves } from "./sky";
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
  it("opens the Board's sub-flow and every skill machine under the sub-flow's state, and a child under its parent", () => {
    expect(T.subs).toEqual({ in_progress: ["in-progress", "auditing-docs", "graph-traversal"] });
    expect(T.children).toEqual({
      "in-progress": [{ state: "pr_opened", machine: "triaging-cr-reviews", when: "a PR is open" }],
    });
  });

  it("finds the path down to any machine", () => {
    expect(pathTo(T, "in-progress")).toEqual(DELIVERY);
    expect(pathTo(T, "auditing-docs")).toEqual([...IN_PROGRESS, { kind: "machine", flow: "auditing-docs" }]);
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
    expect(startPath("/", "#sec-auditing-docs", null, T)).toEqual(pathTo(T, "auditing-docs"));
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

  it("opens the level `open=` names over the cached one, and the one a saved `focus=` names when only that is named", () => {
    expect(startPath("/", "", down("audit"), D, "scan")).toEqual(down("audit", "scan"));
    expect(startPath("/", "", down("audit"), D, "gone")).toEqual(down("audit"));
    expect(startPath("/", "", null, D, "in-progress")).toEqual(IN_PROGRESS);
  });

  it("reads `open=` on a demo page, whose address is a file under a folder, not a graph name", () => {
    expect(startPath("/starpulse-demo/pr-1/starpulse.html", "", null, D, "scan")).toEqual(down("audit", "scan"));
  });
});

describe("the screens of a phase's skills and of a skill's steps", () => {
  const link = (state: string, name: string, exits = {}) => ({ state, machine: name, exits, parent: "", when: "" });
  const flow = (name: string, ids: string[], links: ReturnType<typeof link>[] = [], parent?: string | null) => ({
    name,
    agents: [],
    machine: machine(ids, links),
    ...(parent !== undefined && { parent }),
  });
  const snap = {
    graphs: ["board", "in-progress", "build", "ui-design", "doc-audit"],
    flows: [
      flow("board", ["ready", "in_progress"], [link("in_progress", "in-progress", { recorded: "REVIEW" })]),
      flow("in-progress", ["build", "qa"], [link("build", "build", { done: "QA" }), link("build", "doc-audit")], null),
      flow("build", ["discovery"], [link("discovery", "ui-design")]),
      flow("ui-design", ["start"]),
      flow("doc-audit", ["start", "reading"]),
    ],
    dags: [],
    settled: {},
    error: null,
    now: 0,
    suns: {
      skills: {
        build: [
          {
            states: [
              { id: "no-skill", lines: [{ text: "No Skill", sub: false }] },
              {
                id: "doc-audit",
                lines: [
                  { text: "Doc", sub: false },
                  { text: "Audit", sub: false },
                  { text: "9999", sub: true },
                ],
              },
            ],
          },
        ],
      },
      steps: {},
    },
  } as unknown as Snapshot;
  const P = tree(snap),
    BUILD: Path = [...IN_PROGRESS, { kind: "phase", id: "build" }],
    AUDIT: Path = [...BUILD, { kind: "machine", flow: "doc-audit" }];
  /** The path a click on each sun in turn opens from the Board. */
  const clicked = (...suns: string[]) =>
    suns.reduce<Path>((path, sun) => {
      const next = opens(P, path, sun);
      return next ? [...path, next] : path;
    }, BOARD);

  it("open one below the other, from the Board down to the steps, and a step opens nothing", () => {
    expect(clicked("in_progress", "build")).toEqual(BUILD);
    expect(clicked("in_progress", "build", "doc-audit")).toEqual(AUDIT);
    expect(clicked("in_progress", "build", "ui-design").at(-1)).toEqual({ kind: "machine", flow: "ui-design" });
    expect(clicked("in_progress", "build", "doc-audit", "reading")).toEqual(AUDIT);
  });

  it("hold a machine entered from a skill under the skill's own screen", () => {
    const nested = { ...P, chains: { ...P.chains, scan: ["doc-audit"], lint: ["doc-audit", "scan"] } },
      SCAN: Path = [...AUDIT, { kind: "machine", flow: "scan" }];
    expect(pathTo(nested, "scan")).toEqual(SCAN);
    expect(pathTo(nested, "lint")).toEqual([...SCAN, { kind: "machine", flow: "lint" }]);
    expect(startPath("/", "", SCAN, nested)).toEqual(SCAN);
  });

  it("are named in the trail, each name the way back to its own screen", () => {
    expect(crumbs(AUDIT, [{ id: "in_progress", name: "In Progress", count: 1 }], P.names)).toEqual([
      { label: "Board", path: BOARD },
      { label: "In Progress", path: IN_PROGRESS },
      { label: "build", path: BUILD },
      { label: "Doc Audit", path: AUDIT },
    ]);
  });

  it("step back one screen at a time on Escape and right-click, once no panel is open and no zoom is held", () => {
    const back = (path: Path) => backStep({ panel: false, zoomed: false, depth: path.length });
    expect([AUDIT, BUILD, IN_PROGRESS, BOARD].map(back)).toEqual(["up", "up", "up", null]);
    expect(backStep({ panel: true, zoomed: false, depth: AUDIT.length })).toBe("panel");
  });

  it("reopen on a reload, and fall back to the Board once the skill is gone or the path skips a screen", () => {
    expect(startPath("/", "", AUDIT, P)).toEqual(AUDIT);
    expect(startPath("/", "", BUILD, P)).toEqual(BUILD);
    expect(startPath("/", "", [...BUILD, { kind: "machine", flow: "retired" }], P)).toEqual(BOARD);
    expect(startPath("/", "", [...BOARD, { kind: "phase", id: "build" }], P)).toEqual(BOARD);
    expect(startPath("/", "", [...IN_PROGRESS, { kind: "phase", id: "qa" }], P)).toEqual(BOARD);
  });
});

describe("every way into a machine", () => {
  const link = (state: string, name: string, exits = {}) => ({ state, machine: name, exits, parent: "", when: "" });
  const flows = [
    ["board", ["ready", "in_progress"], [link("in_progress", "in-progress", { recorded: "REVIEW" })]],
    [
      "in-progress",
      ["build", "qa", "deliver"],
      [
        link("build", "build", { done: "QA" }),
        link("build", "doc-audit"),
        link("qa", "qa", { done: "OUT" }),
        link("deliver", "deliver", { ready: "OUT" }),
        link("deliver", "cr-triage"),
      ],
    ],
    ["build", ["discovery"], [link("discovery", "ui-design")]],
    ["qa", ["code", "done"], []],
    ["deliver", ["pr_opened"], []],
    ["ui-design", ["start"], []],
    ["doc-audit", ["start", "reading"], []],
    ["cr-triage", ["start"], []],
    ["ci", ["opened", "running"], []],
  ].map(([name, ids, links]) => ({ name, agents: [], machine: machine(ids as string[], links as never) }));
  const ties = deriveTies(flows as never);
  const screen = (ids: string[]) => [
    {
      lines: 1,
      shape: 16 / 9,
      width: 1000,
      height: 560,
      zoom: 1,
      states: ids.map((id, i) => ({
        id,
        x: 100 + 200 * i,
        y: 200,
        r: 40,
        R: 90,
        lines: [{ text: id, size: 13, y: 0, sub: false }],
      })),
      paths: [],
    },
  ];
  const S = merge({
    graphs: flows.map((f) => f.name),
    flows: flows.map((f) => (f.name === "board" ? f : { ...f, ...ties[f.name as string] })),
    roles: { working: "in_progress" },
    dags: [],
    settled: {},
    error: null,
    now: 0,
    progress: { layout: screen(["build", "qa", "deliver"]).map((lv) => ({ ...lv, edges: [] })), lenses: [], tasks: [] },
    suns: {
      skills: {
        build: screen(["no-skill", "ui-design", "doc-audit"]),
        deliver: screen(["no-skill", "cr-triage"]),
      },
      steps: Object.fromEntries(flows.map((f) => [f.name, screen(f.machine.states.map((q) => q.id))])),
    },
  } as unknown as Snapshot);
  /** The suns the last level of `path` draws. */
  const suns = (path: Path) =>
    Object.keys(
      build({ S, moves: new Moves(), W: 1600, H: 900, T: 0, host: hostOf(path), phase: phaseOf(path) }, path.at(-1)!)
        .galaxies,
    );
  const ways: [string, (name: string) => Path][] = [
    [
      "search",
      (name) => {
        const hit = search(name, { tree: S.tree, states: [], counts: {}, cards: [] }).find((h) => h.label === name)!;
        return hit.target.kind === "machine" ? hit.target.path : BOARD;
      },
    ],
    ["/flow/<name>", (name) => startPath(`/flow/${name}`, "", null, S.tree)],
    ["#sec-<name>", (name) => startPath("/", `#sec-${name}`, null, S.tree)],
    ["?open=", (name) => startPath("/", "", null, S.tree, levelParam(`?open=${name}`))],
    ["?focus=", (name) => startPath("/", "", null, S.tree, levelParam(`?focus=${name}`))],
    ["the last shown screen", (name) => startPath("/", "", pathTo(S.tree, name), S.tree)],
  ];
  const UNDER: Path = [...BOARD, { kind: "state", id: "in_progress" }];

  it.each(ways)("opens %s as the machine's suns", (_, open) => {
    const drawn = Object.fromEntries(
      flows.filter((f) => f.name !== "board").map((f) => [f.name, suns(open(f.name as string))]),
    );
    expect(drawn).toEqual({
      "in-progress": ["build", "qa", "deliver"],
      build: ["no-skill", "ui-design", "doc-audit"],
      deliver: ["no-skill", "cr-triage"],
      qa: ["code", "done"],
      "ui-design": ["start"],
      "doc-audit": ["start", "reading"],
      "cr-triage": ["start"],
      ci: ["opened", "running"],
    });
  });

  it.each(ways)("opens %s of build and deliver, and of a skill, on the screens their suns open", (_, open) => {
    const BUILD: Path = [...UNDER, { kind: "phase", id: "build" }];
    expect(open("build")).toEqual(BUILD);
    expect(open("deliver")).toEqual([...UNDER, { kind: "phase", id: "deliver" }]);
    expect(open("ui-design")).toEqual([...BUILD, { kind: "machine", flow: "ui-design" }]);
    expect(open("qa")).toEqual([...UNDER, { kind: "machine", flow: "qa" }]);
  });

  it("falls back to the Board for a saved path of a retired screen", () => {
    const old = [...UNDER, { kind: "machine", flow: "build" }, { kind: "machine", flow: "ui-design" }] as Path;
    expect(startPath("/", "", old, S.tree)).toEqual(BOARD);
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
