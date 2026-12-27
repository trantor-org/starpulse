import { describe, expect, it } from "vitest";
import * as stream from "./pageStream";
import { storedOf } from "../render/sky";
import { machine } from "../tests/sceneFixtures";
// the rows and expected phases the server's own rule is held to
import phaseCases from "../../../../tests/fixtures/board/phase_cases.json";

describe("the phase a working Task is in, from its machine rows", () => {
  type Row = { machine: string; task: string; state: string; active: number };
  const link = (state: string, name: string) => ({ state, machine: name, exits: {}, when: "", parent: "" });
  const named = (name: string, ids: string[], submachines: ReturnType<typeof link>[] = [], over = {}) => ({
    name,
    ...machine(ids, { submachines }),
    ...over,
  });
  const cases = phaseCases as unknown as {
    machines: Record<string, { links: [string, string][]; rows: Omit<Row, "machine">[] }>;
    expect: Record<string, { phase: string; machine: string | null }>;
  };
  const CASE_ROWS = Object.entries(cases.machines).flatMap(([name, m]) => m.rows.map((r) => ({ ...r, machine: name })));
  const CASE_MACHINES = Object.entries(cases.machines).map(([name, m]) =>
    named(
      name,
      m.rows.map((r) => r.state),
      m.links.map(([state, to]) => link(state, to)),
    ),
  );

  /** What the page draws for `rows`, every task of them working since `entered`. */
  function drawn(rows: Row[], machines = CASE_MACHINES, entered = 0) {
    const held = stream.hold(
      {
        tasks: {
          position: 1,
          items: [...new Set(rows.map((r) => r.task))].map((id) => ({
            id,
            state: "in_progress",
            entered,
            prs: [],
            labels: [],
            dependencies: [],
          })),
          settled: [],
          milestoneDone: [],
          archivedToday: 0,
          machineTasks: rows.map((r) => ({ ...r, id: r.task })),
        },
        board: {
          taskPrefix: "T",
          roles: { working: "in_progress" },
          machines: [named("board", ["ready", "in_progress"], [link("in_progress", "in-progress")]), ...machines],
          layout: [],
        },
      } as never,
      null,
    );
    const snap = stream.skyOf(held, false, 1000);
    const cards = snap.flows.find((f) => f.name === "board")!.agents;
    return { snap, cards: Object.fromEntries(cards.map((c) => [c.id, c])) };
  }

  it("is the one the server picks for every shared case, with the machine the task runs in it", () => {
    const { cards } = drawn(CASE_ROWS);
    const got = Object.entries(cards).map(([id, c]) => [id, storedOf(c).phase, c.skill?.name ?? null]);
    expect(got.sort()).toEqual(Object.entries(cases.expect).map(([id, e]) => [id, e.phase, e.machine]));
  });

  it("is entered when the phase machine's row moved to it, else with the stay, and last moved with any of its rows", () => {
    const { cards } = drawn(CASE_ROWS, CASE_MACHINES, 2);
    const times = (id: string) => [storedOf(cards[id]).phaseEntered, storedOf(cards[id]).phaseActive];
    expect(["T-1", "T-3", "T-5"].map(times)).toEqual([
      [1, 9],
      [2, 9], // the phase machine has recorded no move of it
      [1, 1],
    ]);
  });

  it.each([
    ["names the phase past a later write of a step machine", false, "build"],
    ["leaves the step machine to name the phase once it finished before this stay", true, "deliver"],
  ])("has the phase machine %s", (_, final, phase) => {
    const rows = [
      { machine: "in-progress", task: "T-1", state: "build", active: 9 },
      { machine: "deliver", task: "T-1", state: "pushed", active: 25 },
    ];
    const machines = CASE_MACHINES.map((m) =>
      m.name === "in-progress" ? { ...m, states: m.states.map((s) => ({ ...s, final })) } : m,
    );
    expect(storedOf(drawn(rows, machines, 20).cards["T-1"]).phase).toBe(phase);
  });

  it("leaves the machines that hold a step of a phase out of what the page draws, and keeps the lenses' and a third party's", () => {
    const { snap } = drawn(CASE_ROWS, [
      named("in-progress", ["build", "qa"], [link("build", "build"), link("qa", "qa")]),
      named("build", ["green"], [link("green", "drafting"), link("green", "ci")]),
      named("drafting", ["start"]),
      named("qa", ["ux"], [], { lenses: true }),
      named("ci", ["running"], [], { source: "GitHub" }),
      named("alert", ["firing"]),
    ]);
    expect(snap.flows.map((f) => f.name)).toEqual(["board", "in-progress", "qa", "ci", "alert"]);
    expect(snap.steps).toEqual(["build", "drafting"]);
  });
});

describe("the page's sources", () => {
  const sources = import.meta.glob<string>(
    ["../**/*.ts", "../**/*.tsx", "!../**/*.test.ts", "!../**/*.test.tsx", "!../api/types.gen.ts"],
    { query: "?raw", import: "default", eager: true },
  );

  it("name no snapshot endpoint and keep no timed poll of one: every flow arrives over the stream", () => {
    const polling = Object.entries(sources).filter(([, text]) => /api\/snapshot|fetchSnapshot|\bpoll/i.test(text));

    expect(Object.keys(sources).length).toBeGreaterThan(5);
    expect(polling.map(([file]) => file)).toEqual([]);
  });

  it("keeps no timed GET refresh for level", () => {
    // clock-only setInterval (ago stamps) may share a file with apiFetch; ban the live-data refresh patterns
    const text = Object.entries(sources)
      .filter(([file]) => /orbit\/levelData/.test(file))
      .map(([, body]) => body)
      .join("\n");
    expect(text).not.toMatch(/setInterval/);
    expect(text).not.toMatch(/REFRESH_MS/);
  });

  it("keeps no timed refresh anywhere but the clock-only and non-data timers", () => {
    // each allowed timer repaints a clock stamp, a DOM busy state or a simulator, or counts the frames the browser still owes
    // before the first paint (boardMark.ts); none refetches live data
    const clockOnly = /\/(App\.tsx|Kanban\.tsx|Dags\.tsx|reload\.ts|boardFeed\.ts|boardMark\.ts)$/;
    const timed = Object.entries(sources)
      .filter(([file, text]) => !clockOnly.test(file) && /setInterval|REFRESH_MS/.test(text))
      .map(([file]) => file);
    const refreshing = Object.entries(sources)
      .filter(([, text]) => /REFRESH_MS/.test(text))
      .map(([file]) => file);
    const idle = Object.entries(sources)
      .filter(([file, text]) => clockOnly.test(file) && !/setInterval/.test(text))
      .map(([file]) => file);

    expect(timed).toEqual([]);
    expect(refreshing).toEqual([]);
    // an allowlisted file that no longer holds a timer is a stale entry: drop it from the list
    expect(idle).toEqual([]);
  });
});
