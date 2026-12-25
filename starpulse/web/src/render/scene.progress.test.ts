import { describe, expect, it } from "vitest";
// the skill and step screens as the server lays them out, at the 16:9 canvas shape
import suns from "./fixtures/sun-layouts.json";
import { BOARD, opens, type Level, type Path } from "./levels";
import { build, edgePaths } from "./scene";
import { fitLevel } from "./zoom";
import { countOn, merge, Moves } from "./sky";
import { machine, laidOut } from "../tests/sceneFixtures";
import type { ProgressLayout, Snapshot } from "../api";

const at = (x: number, y: number) => ({ x, y });
const place = (id: string, name: string, x: number, y: number) => ({
  id,
  x,
  y,
  r: 40,
  R: 90,
  lines: [
    { text: name, size: 13, y: -2, sub: false },
    { text: "0", size: 11, y: 13, sub: true },
  ],
});
const path = (source: string, target: string, a: { x: number; y: number }, b: { x: number; y: number }) => ({
  source,
  target,
  bends: [a, at((a.x + b.x) / 2, (a.y + b.y) / 2), b],
});
const PHASES = [
  place("build", "Build", 200, 340),
  place("qa", "QA", 500, 200),
  place("deliver", "Deliver", 800, 340),
  place("review_fix", "Review fix", 700, 520),
];
/** The level the server lays out for the phases below, as it sends it. */
const layout: ProgressLayout = {
  lines: 1,
  shape: 16 / 9,
  width: 1000,
  height: 675,
  zoom: 1.5,
  states: PHASES,
  paths: [
    path("build", "qa", at(200, 340), at(500, 200)),
    path("qa", "build", at(500, 200), at(200, 340)),
    path("qa", "deliver", at(500, 200), at(800, 340)),
    path("review_fix", "deliver", at(700, 520), at(800, 340)),
  ],
  edges: [
    { side: "entry", state: "ready", name: "Ready", phase: "build", bends: [at(0, 340), at(80, 340), at(160, 340)] },
    {
      side: "exit",
      state: "review",
      name: "Review",
      phase: "deliver",
      bends: [at(840, 330), at(920, 330), at(1000, 330)],
    },
    { side: "exit", state: "done", name: "Done", phase: "deliver", bends: [at(840, 366), at(920, 366), at(1000, 366)] },
  ],
};
const task = (id: string, phase: string | null, skill?: string, substate?: string) => ({
  id,
  title: id,
  state: "in_progress",
  model: "",
  labels: [],
  stored: { phase, substate: substate ?? null },
  skill: skill ? { name: skill } : null,
});
/** The skills beside each phase; ui-design hangs off the phase's own machine, as the repository declares it. */
const SKILLS = {
  build: ["skill-authoring", "doc-audit", "doc-realignment", "dependency-update-review", "infra-audit", "mitigate"],
  deliver: ["cr-triage"],
};
const link = (state: string, name: string, exits = {}) => ({ state, machine: name, exits, when: "", parent: "" });
const sky = (
  tasks: ReturnType<typeof task>[],
  progress: { layout: ProgressLayout[] } | null = { layout: [layout] },
) => {
  const full = {
    graphs: ["board"],
    flows: [
      {
        name: "board",
        agents: tasks,
        machine: machine(["ready", "in_progress", "review", "done"], {
          transitions: [
            { source: "ready", target: "in_progress", event: "CLAIM" },
            { source: "in_progress", target: "review", event: "REVIEW" },
            { source: "in_progress", target: "done", event: "FINALIZE" },
          ],
          submachines: [link("in_progress", "in-progress", { review_recorded: "REVIEW" })],
        }),
      },
      {
        name: "in-progress",
        parent: null,
        agents: [],
        machine: machine(["build", "qa", "deliver", "review_fix"], {
          submachines: [
            link("build", "build", { docs_reconciled: "BUILD_DONE" }),
            link("deliver", "deliver", { pr_ready: "DELIVER_DONE" }),
            ...Object.entries(SKILLS).flatMap(([phase, names]) => names.map((name) => link(phase, name))),
          ],
        }),
      },
      { name: "build", agents: [], machine: machine(["discovery"], { submachines: [link("discovery", "ui-design")] }) },
      {
        name: "deliver",
        agents: [],
        machine: machine(["pr_opened"], { submachines: [link("pr_opened", "implementing-ui")] }),
      },
      ...["ui-design", "implementing-ui", ...Object.values(SKILLS).flat()].map((name) => ({
        name,
        agents: [],
        machine: machine(["start"]),
      })),
    ],
    dags: [],
    domains: [],
    settled: {},
    error: null,
    now: 1000,
    roles: { working: "in_progress", lanes: ["ready", "in_progress", "review"], done: "done" },
    progress,
    suns,
  } as unknown as Snapshot;
  const S = merge(laidOut(full)),
    moves = new Moves();
  moves.observe(S, 1000);
  return { S, moves, W: 1000, H: 675, T: 1000 };
};
const tasks = [
  task("PROJ-1", "build"),
  task("PROJ-2", "build", "ui-design", "mockup"),
  task("PROJ-3", "qa"),
  task("PROJ-4", "unheard-of"),
  task("PROJ-5", null),
];

const hostOf = (t: { host: object }) => (t.host as { id: string }).id;
const IN_PROGRESS: Path = [...BOARD, { kind: "state", id: "in_progress" }];

describe("the Build and Deliver screens", () => {
  const S = sky([
    task("PROJ-1", "build"),
    task("PROJ-2", "build", "ui-design", "start"),
    task("PROJ-3", "build", "doc-audit", "reading"),
    task("PROJ-4", "deliver", "implementing-ui", "start"),
    task("PROJ-5", "deliver", "deliver", "pr_opened"), // the phase's own machine is no skill
    task("PROJ-6", "qa"),
  ]);
  const screen = (id: string) => build({ ...S, W: 1920, H: 1080 }, { kind: "phase", id });

  it.each([
    [
      "build",
      [
        ["no-skill", "No Skill", 1],
        ["ui-design", "UI Design", 1],
        ["skill-authoring", "Skill Authoring", 0],
        ["doc-audit", "Doc Audit", 1],
        ["doc-realignment", "Doc Realignment", 0],
        ["dependency-update-review", "Dependency Update Review", 0],
        ["infra-audit", "Infra Audit", 0],
        ["mitigate", "Mitigate", 0],
      ],
    ],
    [
      "deliver",
      [
        ["no-skill", "No Skill", 1],
        ["implementing-ui", "Implementing UI", 1],
        ["cr-triage", "CR Triage", 0],
      ],
    ],
  ])("opens %s from its sun as one sun a skill, No Skill first, with no line between two", (phase, expected) => {
    expect(opens(S.S.tree, IN_PROGRESS, phase)).toEqual({ kind: "phase", id: phase });
    const scene = screen(phase),
      suns = Object.values(scene.galaxies);
    expect(suns.map((g) => [g.id, g.name, g.n])).toEqual(expected);
    // its count stands under its name, 0 included, and an empty sun has no orbit ring
    for (const g of suns) {
      expect(g.text.filter((l) => l.sub && l.text).map((l) => l.text)).toEqual([String(g.n)]);
      expect(!!g.rings?.length).toBe(g.n > 0);
    }
    expect([scene.bEdges, scene.entries, scene.exits]).toEqual([[], [], []]);
  });

  it("orbits each task of the phase round the skill it runs, and round No Skill when it runs none", () => {
    expect(screen("build").tasks.map((t) => [t.id, hostOf(t)])).toEqual([
      ["PROJ-1", "no-skill"],
      ["PROJ-2", "ui-design"],
      ["PROJ-3", "doc-audit"],
    ]);
    expect(screen("deliver").tasks.map((t) => [t.id, hostOf(t)])).toEqual([
      ["PROJ-5", "no-skill"],
      ["PROJ-4", "implementing-ui"],
    ]);
  });

  it("opens a skill from its sun, and nothing from No Skill or from a phase with no skills", () => {
    const at: Path = [...IN_PROGRESS, { kind: "phase", id: "build" }];
    expect(opens(S.S.tree, at, "doc-audit")).toEqual({ kind: "machine", flow: "doc-audit" });
    expect(opens(S.S.tree, at, "no-skill")).toBeNull();
    expect(opens(S.S.tree, IN_PROGRESS, "qa")).toBeNull();
  });

  it("draws nothing until the skills' places are read", () => {
    const bare = { ...S, S: { ...S.S, suns: undefined } };
    expect(build(bare, { kind: "phase", id: "build" }).galaxies).toEqual({});
  });
});

describe("a skill's steps", () => {
  const S = sky([
    task("PROJ-1", "deliver", "cr-triage", "fix_verified"),
    task("PROJ-2", "deliver", "cr-triage", "unheard-of"),
    task("PROJ-3", "deliver", "implementing-ui", "start"),
  ]);
  const steps: Level = { kind: "machine", flow: "cr-triage" };
  const scene = build({ ...S, W: 1920, H: 1080, phase: "deliver" }, steps);

  it("are one sun each, each task round the step it is on and one on no drawn step round the first", () => {
    expect(Object.keys(scene.galaxies)).toEqual(suns.steps["cr-triage"][0].states.map((q) => q.id));
    expect(scene.galaxies.fix_verified).toMatchObject({ name: "Fix Verified", n: 1 });
    expect(scene.tasks.map((t) => [t.id, hostOf(t)])).toEqual([
      ["PROJ-2", "start"],
      ["PROJ-1", "fix_verified"],
    ]);
  });

  it("draw as many tasks as search counts on the skill, and a phase's screen as many as on the phase", () => {
    const { tasks } = build({ ...S, W: 1920, H: 1080 }, { kind: "phase", id: "deliver" });
    expect([countOn(S.S, "cr-triage", "in_progress"), countOn(S.S, "deliver")]).toEqual([
      scene.tasks.length,
      tasks.length,
    ]);
    expect([scene.tasks.length, tasks.length]).toEqual([2, 3]);
  });

  it("are joined by one line a pair, headed at both ends where the pair moves both ways", () => {
    const lines = scene.bEdges.map((e) => [`${e.source}>${e.target}`, !!e.both]);
    expect(lines).toContainEqual(["start>audit_active", false]);
    expect(lines.filter(([, both]) => both)).toEqual([
      ["audit_reviewed>dismissal_replied", true],
      ["fix_verified>fix_resolved", true],
    ]);
  });
});

describe("the In Progress level", () => {
  const scene = build(sky(tasks), { kind: "state", id: "in_progress" });

  it("draws one sun for each phase of the machine, joined by the model's flow lines", () => {
    expect(Object.keys(scene.galaxies)).toEqual(["build", "qa", "deliver", "review_fix"]);
    expect(scene.bEdges.map((e) => `${e.source}>${e.target}`)).toEqual([
      "build>qa",
      "qa>build",
      "qa>deliver",
      "review_fix>deliver",
    ]);
    expect(scene.galaxies.qa).toMatchObject({ n: 1, name: "QA" });
    expect(scene.galaxies.build.text.filter((l) => l.sub).map((l) => l.text)).toEqual(["4"]); // its count, the layout's reserved lines under it left empty
    expect(scene.sun).toBeNull();
  });

  it("orbits each task outside the sun of its phase, an unknown or missing phase round the first", () => {
    expect(scene.tasks.map((t) => [t.id, (t.host as unknown as { id: string }).id])).toEqual([
      ["PROJ-1", "build"],
      ["PROJ-2", "build"], // it runs a skill, and orbits its phase like any other
      ["PROJ-4", "build"],
      ["PROJ-5", "build"],
      ["PROJ-3", "qa"],
    ]);
    for (const t of scene.tasks) expect(t.R).toBeGreaterThan((t.host as unknown as { r: number }).r);
  });

  it("runs a labelled path to the edge for each way in and out", () => {
    const sc = build(sky(tasks), { kind: "state", id: "in_progress" });
    edgePaths(sc, { k: 1, x: 0 }, 1000, (id) => id);
    expect([...sc.entries, ...sc.exits].map((l) => [l.lab!.name, l.source, l.target])).toEqual([
      ["Ready", "ready", "in_progress"],
      ["Review", "in_progress", "review"],
      ["Done", "in_progress", "done"],
    ]);
  });

  it("moves a task's dot to the sun of the phase it is in now", () => {
    const moved = build(sky([task("PROJ-1", "qa")]), { kind: "state", id: "in_progress" });
    expect(moved.tasks.map((t) => (t.host as unknown as { id: string }).id)).toEqual(["qa"]);
  });

  it("draws nothing while the model is still being read", () => {
    const bare = build(sky(tasks, null), { kind: "state", id: "in_progress" });
    expect([bare.galaxies, bare.tasks]).toEqual([{}, []]);
  });

  describe("the qa sun", () => {
    const LENSES = ["ux", "ui", "code", "simplify", "contract"];
    const qa = (id: string, round: number) => ({
      id,
      phase: "qa",
      branch: null,
      station: null,
      round,
      lenses: Object.fromEntries(LENSES.map((l) => [l, "queued"])),
    });
    const model = { layout: [layout], lenses: LENSES, tasks: [qa("PROJ-3", 1), qa("PROJ-6", 2), qa("PROJ-7", 5)] };
    const lensed = build(
      sky([task("PROJ-3", "qa"), task("PROJ-6", "qa"), task("PROJ-7", "qa"), task("PROJ-1", "build")], model as never),
      { kind: "state", id: "in_progress" },
    );

    it("circles the lenses of the qa machine round it and names three round lanes", () => {
      expect(lensed.lens).toMatchObject({ names: LENSES, host: lensed.galaxies.qa });
      expect(lensed.lens!.lanes).toHaveLength(3);
      expect(lensed.galaxies.qa.rings).toEqual(lensed.lens!.lanes);
      expect(lensed.lens!.R).toBeGreaterThan(lensed.lens!.lanes[2]);
    });

    it("sits each qa task on the lane of its round, round 3 and beyond on the last", () => {
      const lane = (id: string) => lensed.lens!.lanes.indexOf(lensed.tasks.find((t) => t.id === id)!.R);
      expect(["PROJ-3", "PROJ-6", "PROJ-7"].map(lane)).toEqual([0, 1, 2]);
      expect(lensed.tasks.find((t) => t.id === "PROJ-7")).toMatchObject({ round: 5, lensStates: { ux: "queued" } });
    });

    it("leaves every other phase's tasks as they were and draws no lenses without a qa machine", () => {
      expect(lensed.tasks.find((t) => t.id === "PROJ-1")!.lensStates).toBeUndefined();
      expect(build(sky([task("PROJ-3", "qa")]), { kind: "state", id: "in_progress" }).lens).toBeUndefined();
    });
  });

  describe("the names of the ways in and out", () => {
    const at2 = (x: number, y: number) => ({ x, y });
    const wide: ProgressLayout = {
      ...layout,
      width: 1477,
      height: 831,
      zoom: 1.22,
      states: [
        place("build", "Build", 308, 206),
        place("qa", "QA", 915, 622),
        place("deliver", "Deliver", 1114, 209),
        { ...place("review_fix", "Review fix", 1347, 597), r: 80, R: 124 },
      ],
      edges: [
        {
          side: "entry",
          state: "needs_attention",
          name: "Needs Attention",
          phase: "build",
          bends: [at2(0, 206), at2(100, 206), at2(200, 206)],
        },
        ...["Waiting", "Review", "Done", "Needs Attention", "Ready"].map((name, i) => ({
          side: "exit" as const,
          state: name.toLowerCase().replace(" ", "_"),
          name,
          phase: "review_fix",
          bends: [at2(1400, 525 + i * 36), at2(1440, 525 + i * 36), at2(1477, 525 + i * 36)],
        })),
      ],
    };
    const crowd = [task("PROJ-1", "review_fix")];

    it.each(
      [
        [1366, 768],
        [1920, 1080],
        [2560, 1440],
      ].flatMap(([w, h]) => [100, 125, 150].map((scale) => [w, h, scale])),
    )("keeps every name off a sun, its ring and its dots at %ix%i and %i%% text", (W, H, scale) => {
      const sc = build({ ...sky(crowd, { layout: [wide] }), W, H, scale }, { kind: "state", id: "in_progress" });
      const fit = fitLevel(sc, W, H);
      edgePaths(sc, fit, W, (id) => id);
      const px = ((11 * scale) / 100) * sc.labelScale!; // the size the page draws the name at
      const over: string[] = [];
      for (const l of [...sc.entries, ...sc.exits]) {
        const lab = l.lab!,
          w = (lab.name.length * (px * 0.56 + 0.6)) / fit.k,
          h = px / fit.k,
          x0 = lab.align === "left" ? lab.x : lab.x - w,
          y0 = lab.y - h;
        // the tail of a letter hangs a quarter of the type under the name, and the line's arrowhead stands 4 px over the line
        if ((l.reach!.y - lab.y) * fit.k < px * 0.25 + 4) over.push(`${lab.name} on its arrowhead`);
        for (const g of Object.values(sc.galaxies)) {
          const dx = Math.max(x0 - g.x, 0, g.x - (x0 + w)),
            dy = Math.max(y0 - g.y, 0, g.y - lab.y),
            gap = Math.hypot(dx, dy);
          if (gap < g.edge)
            over.push(
              `${lab.name} ${g.id} gap ${Math.round(gap)} edge ${Math.round(g.edge)} R ${Math.round(g.R)} k ${fit.k.toFixed(2)}`,
            );
        }
      }
      expect(over.join("; ")).toBe("");
    });
  });
});
