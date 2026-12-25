import { describe, expect, it } from "vitest";
import * as stream from "./pageStream";
import suns from "../render/fixtures/sun-layouts.json";
import { build } from "../render/scene";
import { merge, Moves } from "../render/sky";
import { machine } from "../tests/sceneFixtures";
import type { Snapshot } from ".";

describe("the skill a working Task runs, from its machine rows", () => {
  const link = (state: string, name: string, exits = {}) => ({ state, machine: name, exits, when: "", parent: "" });
  const named = (name: string, ids: string[], submachines: ReturnType<typeof link>[] = []) => ({
    name,
    ...machine(ids, { submachines }),
  });
  const BUILD = ["skill-authoring", "doc-audit", "doc-realignment", "dependency-update-review", "infra-audit"];
  /** The repository's own links: ui-design hangs off the build machine and implementing-ui off the deliver machine. */
  const MACHINES = [
    named("board", ["ready", "in_progress"], [link("in_progress", "in-progress", { review_recorded: "REVIEW" })]),
    named(
      "in-progress",
      ["build", "qa", "deliver"],
      [
        link("build", "build", { docs_reconciled: "BUILD_DONE" }),
        link("deliver", "deliver", { pr_ready: "DELIVER_DONE" }),
        link("deliver", "cr-triage"),
        ...[...BUILD, "mitigate"].map((name) => link("build", name)),
      ],
    ),
    named("build", ["discovery", "green"], [link("discovery", "ui-design")]),
    named("deliver", ["pushed", "pr_opened"], [link("pr_opened", "implementing-ui")]),
    ...["ui-design", "implementing-ui", "cr-triage", ...BUILD, "mitigate"].map((name) => named(name, ["start"])),
  ];
  const row = (id: string, on: string, state: string, active: number) => ({ machine: on, id, task: id, state, active });

  /** Each task's sun on the screen of `phase`, from the rows `[task, machine, state]` in the order they moved. */
  function sunsOn(phase: "build" | "deliver", rows: [string, string, string][]) {
    const held = stream.hold(
      {
        tasks: {
          position: 1,
          items: [...new Set(rows.map(([id]) => id))].map((id) => ({
            id,
            state: "in_progress",
            prs: [],
            labels: [],
            dependencies: [],
          })),
          settled: [],
          milestoneDone: [],
          archivedToday: 0,
          machineTasks: rows.map(([id, on, state], i) => row(id, on, state, i + 1)),
        },
        board: { taskPrefix: "PROJ", roles: { working: "in_progress" }, machines: MACHINES, layout: [] },
      } as never,
      null,
    );
    const snap = { ...stream.skyOf(held, false, 1000), suns } as unknown as Snapshot;
    const scene = build(
      { S: merge(snap), moves: new Moves(), W: 1920, H: 1080, T: 1000 },
      { kind: "phase", id: phase },
    );
    return Object.fromEntries(scene.tasks.map((t) => [t.id, (t.host as { id?: string }).id]));
  }

  it.each([
    ...["ui-design", ...BUILD, "mitigate"].map((skill) => ["build", skill] as const),
    ...["implementing-ui", "cr-triage"].map((skill) => ["deliver", skill] as const),
  ])("puts a task in %s running %s on that skill's sun, and one running none on No Skill", (phase, skill) => {
    expect(
      sunsOn(phase, [
        ["PROJ-1", "in-progress", phase],
        ["PROJ-1", phase, "start"],
        ["PROJ-1", skill, "start"],
        ["PROJ-2", "in-progress", phase],
        ["PROJ-2", phase, "start"],
      ]),
    ).toEqual({ "PROJ-1": skill, "PROJ-2": "no-skill" });
  });

  it("puts a task back on No Skill once its phase's own machine has moved past the skill", () => {
    expect(
      sunsOn("build", [
        ["PROJ-1", "in-progress", "build"],
        ["PROJ-1", "ui-design", "start"],
        ["PROJ-1", "build", "green"],
      ]),
    ).toEqual({ "PROJ-1": "no-skill" });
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
