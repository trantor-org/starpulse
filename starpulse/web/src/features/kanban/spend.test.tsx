// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SpendPhase } from "../../api";
import { SpendRail, SpendRows, compactWte, phasesOf, type PhaseRow } from "./spend";

const phase = (over: Partial<SpendPhase>): SpendPhase => ({
  task: "TASK-1",
  phase: "implement",
  sessions: null,
  steps: 3,
  input: 0,
  output: 0,
  cache_read: 0,
  cache_write: 0,
  wte: 1000,
  compactions: 0,
  models: ["claude-sonnet-5-5"],
  background_models: [],
  kind: "execute",
  size: 3,
  task_wte: 2500,
  norm_wte: null,
  above_norm: false,
  phase_norm_wte: null,
  norm_profile: null,
  no_norm_reason: null,
  phase_above_norm: false,
  overcounted: false,
  ...over,
});
/** The row the rail draws for Build, as `phasesOf` sums it. */
const built = (over: Partial<SpendPhase>): PhaseRow => ({ ...phase(over), phase: "build" });
const mounted: { root: ReturnType<typeof createRoot>; host: HTMLElement }[] = [];
/** The text the element draws once React has run its effects. */
async function draw(ui: React.ReactElement): Promise<string> {
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  await act(async () => root.render(ui));
  mounted.push({ root, host });
  return host.textContent ?? "";
}
afterEach(() => {
  for (const { root, host } of mounted.splice(0)) {
    act(() => root.unmount());
    host.remove();
  }
  vi.unstubAllGlobals();
});

const topLine = () => [...document.body.querySelectorAll(".spend-total > *")];

describe("spend", () => {
  it("compacts weighted tokens", () => {
    expect([812, 4200, 130_000, 1_300_000].map(compactWte)).toEqual(["812", "4.2K", "130K", "1.3M"]);
  });

  it("picks the unit after rounding", () => {
    expect([999_700, 99_960, 999.6].map(compactWte)).toEqual(["1.0M", "100K", "1.0K"]);
  });

  it("says it reads high between an over-counted total and its norm flag, which keeps the median in its tooltip", async () => {
    const farAbove = { task_wte: 87_900, norm_wte: 1000, above_norm: true };
    await draw(<SpendRows rows={[phase({ ...farAbove, overcounted: true })]} />);
    expect(topLine().map((el) => el.textContent)).toEqual(["87.9K WTE", "reads high", "87.9× norm"]);
    expect(topLine()[2]?.getAttribute("title")).toContain("1.0K WTE");
  });

  it("keeps one task's phases in lifecycle order, its setup, discovery and implement as one Build", () => {
    const rows = [
      phase({ phase: "deliver" }),
      phase({ task: "TASK-2" }),
      phase({ phase: "setup", sessions: 2, wte: 100, compactions: 1 }),
      phase({
        phase: "discovery",
        models: ["claude-haiku-5-5", "claude-sonnet-5-5"],
        background_models: ["claude-haiku-5-5", "claude-sonnet-5-5"],
      }),
      phase({ phase: "implement", wte: 900, steps: 5 }),
    ];
    const [build, ...rest] = phasesOf(rows, "TASK-1");
    expect(rest.map((r) => r.phase)).toEqual(["deliver"]);
    expect(build).toMatchObject({ phase: "build", steps: 11, sessions: 2, wte: 2000, compactions: 1 });
    // sonnet ran a part as its own model, so it is no background one of the whole
    expect([build.models, build.background_models]).toEqual([
      ["claude-sonnet-5-5", "claude-haiku-5-5"],
      ["claude-haiku-5-5"],
    ]); // in the order the parts name them
  });

  it("draws a row for each of the four phases in lifecycle order", async () => {
    const seeded = (["review_fix", "qa", "deliver", "implement"] as const).map((name) => phase({ phase: name }));
    await draw(<SpendRail task="TASK-1" spend={seeded} />);
    const drawn = [...document.body.querySelectorAll(".spend-row")];
    expect(drawn.map((row) => [".ph", ".v"].map((part) => row.querySelector(part)?.textContent))).toEqual([
      ["Build", "1.0K"],
      ["QA", "1.0K"],
      ["Deliver", "1.0K"],
      ["Review fix", "1.0K"],
    ]);
  });

  it.each([
    [8, "6 steps · 8 sessions · sonnet-5-5"],
    [1, "6 steps · 1 session · sonnet-5-5"],
  ])("counts a task's %i bound sessions on Build's grey line, after its steps", async (sessions, line) => {
    await draw(
      <SpendRail task="TASK-1" spend={[phase({ phase: "setup", sessions }), phase({}), phase({ phase: "qa" })]} />,
    );
    const sub = (name: string) => document.body.querySelector(`[data-phase="${name}"] .sub`)?.textContent;
    expect(sub("build")).toBe(line);
    expect(sub("qa")).toBe("3 steps · sonnet-5-5");
  });

  it("flags a task far above its norm and names each phase with its steps, compactions and models", async () => {
    const text = await draw(
      <SpendRows
        rows={[
          phase({ phase: "qa", wte: 150, steps: 1, task_wte: 90_000, norm_wte: 20_000, above_norm: true }),
          built({
            wte: 89_850,
            compactions: 2,
            task_wte: 90_000,
            norm_wte: 20_000,
            above_norm: true,
          }),
        ]}
      />,
    );
    expect(topLine().map((el) => el.textContent)).toEqual(["90.0K WTE", "4.5× norm (20.0K)"]);
    expect(text).toContain("1 step");
    expect(text).toContain("3 steps · 2 compactions · sonnet-5-5");
  });

  it("names the models only background calls used apart from the ones the holder and its lenses ran on", async () => {
    const mixed = built({
      steps: 4,
      models: ["claude-haiku-4-5-20251001", "claude-sonnet-5-5"],
      background_models: ["claude-haiku-4-5-20251001"],
    });
    const alone = phase({
      phase: "qa",
      steps: 1,
      models: ["claude-haiku-5-5"],
      background_models: ["claude-haiku-5-5"],
    });
    const text = await draw(<SpendRows rows={[mixed, alone]} />);
    expect(text).toContain("4 steps · sonnet-5-5 · background: haiku-4-5");
    expect(text).toContain("1 step · background: haiku-5-5");
    expect(text).not.toContain("haiku-4-5, sonnet-5-5");
    // each name is one box, so a line that wraps never splits it
    const names = [...document.body.querySelectorAll('[data-phase="build"] .sub span')].map((el) => el.textContent);
    expect(names).toEqual(["sonnet-5-5", "haiku-4-5"]);
  });

  it("names a model without its date, once however its calls spelled it", async () => {
    const [dated, bare] = ["claude-haiku-4-5-20251001", "claude-haiku-4-5"];
    await draw(
      <SpendRows
        rows={[
          built({ models: [dated, bare] }),
          phase({ phase: "qa", models: [dated, bare], background_models: [dated] }),
        ]}
      />,
    );
    const subs = [...document.body.querySelectorAll(".sub")].map((el) => el.textContent);
    expect(subs.slice(0, 2)).toEqual(["3 steps · haiku-4-5", "3 steps · haiku-4-5"]);
  });

  it("names the norm's kind, size and profile in the flag's tooltip, with ? for a null profile", async () => {
    const flagged = (norm_profile: string | null) =>
      draw(<SpendRows rows={[phase({ task_wte: 90_000, norm_wte: 20_000, above_norm: true, norm_profile })]} />).then(
        () => [...document.body.querySelectorAll(".spend-flag")].at(-1)?.getAttribute("title"),
      );
    expect(await flagged("opus-unknown")).toBe("Median for execute size 3 on opus-unknown: 20.0K WTE");
    expect(await flagged(null)).toBe("Median for execute size 3 on ?: 20.0K WTE");
  });

  it("says why a task has no norm, in the reason the report gives", async () => {
    for (const reason of ["no kind or size", "under 5 peers in kind × size"]) {
      const text = await draw(<SpendRows rows={[phase({ no_norm_reason: reason })]} />);
      expect(text).toContain(`no norm: ${reason}`);
    }
    expect(await draw(<SpendRows rows={[phase({ norm_wte: 2000 })]} />)).not.toContain("no norm");
  });

  it("shows the norm without a flag under 3x, and an empty state for a task with no spend", async () => {
    const near = await draw(<SpendRows rows={[phase({ norm_wte: 2000 })]} />);
    expect(near).not.toContain("× norm");
    expect(near).toContain("norm 2.0K");
    expect(await draw(<SpendRail task="TASK-1" spend={[phase({ task: "TASK-9" })]} />)).toContain(
      "No spend in the last 7 days",
    );
    expect(await draw(<SpendRail task="TASK-1" spend={null} />)).toContain("Spend unavailable");
    expect(await draw(<SpendRail task="TASK-1" spend={undefined} />)).toContain("Reading spend");
  });
});
