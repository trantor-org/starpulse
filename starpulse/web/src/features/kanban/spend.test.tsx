// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SpendPhase, TaskSpend } from "../../api";
import { SpendRail, SpendRows, compactWte, phasesOf } from "./spend";

const phase = (over: Partial<SpendPhase> = {}): SpendPhase => ({
  phase: "implement",
  steps: 3,
  input: 0,
  output: 0,
  cacheRead: 0,
  cacheWrite: 0,
  wte: 1000,
  compactions: 0,
  models: ["claude-sonnet-5-5"],
  backgroundModels: [],
  phaseNormWte: null,
  normProfile: null,
  noNormReason: null,
  phaseAboveNorm: false,
  overcounted: false,
  ...over,
});
/** A task's spend of 2.5K WTE with no norm, unless `over` says so, over `phases`. */
const spent = (phases: SpendPhase[], over: Partial<TaskSpend> = {}): TaskSpend => ({
  id: "row",
  taskId: "0190a3c1-0000-7000-8000-000000000001",
  key: "TASK-1",
  keyLabel: "TASK",
  keyZeros: "",
  keyNumber: 1,
  keySuffix: "",
  title: "A task",
  kind: "execute",
  size: 3,
  profile: "sonnet-5-5-high",
  completedOn: null,
  sessions: 1,
  steps: 3,
  wte: 2500,
  normWte: null,
  normRatio: null,
  stepsRatio: null,
  wtePerStepRatio: null,
  phases,
  ...over,
});
/** The totals of a task at `wte` against a norm of `normWte`. */
const against = (wte: number, normWte: number) => ({ wte, normWte, normRatio: wte / normWte });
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
    await draw(<SpendRows spend={spent([phase({ overcounted: true })], against(87_900, 1000))} />);
    expect(topLine().map((el) => el.textContent)).toEqual(["87.9K WTE", "reads high", "87.9× norm"]);
    expect(topLine()[2]?.getAttribute("title")).toContain("1.0K WTE");
  });

  it("keeps the phases in lifecycle order, a task's setup, discovery and implement as one Build", () => {
    const rows = [
      phase({ phase: "deliver" }),
      phase({ phase: "setup", wte: 100, compactions: 1 }),
      phase({
        phase: "discovery",
        models: ["claude-haiku-5-5", "claude-sonnet-5-5"],
        backgroundModels: ["claude-haiku-5-5", "claude-sonnet-5-5"],
      }),
      phase({ phase: "implement", wte: 900, steps: 5 }),
    ];
    const [build, ...rest] = phasesOf(spent(rows, { sessions: 2 }));
    expect(rest.map((r) => r.phase)).toEqual(["deliver"]);
    expect(build).toMatchObject({ phase: "build", steps: 11, sessions: 2, wte: 2000, compactions: 1 });
    // sonnet ran a part as its own model, so it is no background one of the whole
    expect([build.models, build.backgroundModels]).toEqual([
      ["claude-sonnet-5-5", "claude-haiku-5-5"],
      ["claude-haiku-5-5"],
    ]); // in the order the parts name them
  });

  it("draws a row for each of the four phases in lifecycle order", async () => {
    const seeded = (["review_fix", "qa", "deliver", "implement"] as const).map((name) => phase({ phase: name }));
    await draw(<SpendRail spend={spent(seeded)} />);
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
    await draw(<SpendRail spend={spent([phase({ phase: "setup" }), phase(), phase({ phase: "qa" })], { sessions })} />);
    const sub = (name: string) => document.body.querySelector(`[data-phase="${name}"] .sub`)?.textContent;
    expect(sub("build")).toBe(line);
    expect(sub("qa")).toBe("3 steps · sonnet-5-5");
  });

  it("flags a task far above its norm and names each phase with its steps, compactions and models", async () => {
    const text = await draw(
      <SpendRows
        spend={spent(
          [phase({ phase: "qa", wte: 150, steps: 1 }), phase({ wte: 89_850, compactions: 2 })],
          against(90_000, 20_000),
        )}
      />,
    );
    expect(topLine().map((el) => el.textContent)).toEqual(["90.0K WTE", "4.5× norm (20.0K)"]);
    expect(text).toContain("1 step");
    expect(text).toContain("3 steps · 2 compactions · sonnet-5-5");
  });

  it("names the models only background calls used apart from the ones the holder and its lenses ran on", async () => {
    const mixed = phase({
      steps: 4,
      models: ["claude-haiku-4-5-20251001", "claude-sonnet-5-5"],
      backgroundModels: ["claude-haiku-4-5-20251001"],
    });
    const alone = phase({
      phase: "qa",
      steps: 1,
      models: ["claude-haiku-5-5"],
      backgroundModels: ["claude-haiku-5-5"],
    });
    const text = await draw(<SpendRows spend={spent([mixed, alone])} />);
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
        spend={spent([
          phase({ models: [dated, bare] }),
          phase({ phase: "qa", models: [dated, bare], backgroundModels: [dated] }),
        ])}
      />,
    );
    const subs = [...document.body.querySelectorAll(".sub")].map((el) => el.textContent);
    expect(subs.slice(0, 2)).toEqual(["3 steps · haiku-4-5", "3 steps · haiku-4-5"]);
  });

  it("names the norm's kind, size and profile in the flag's tooltip, with ? for a null profile", async () => {
    const flagged = (normProfile: string | null) =>
      draw(<SpendRows spend={spent([phase({ normProfile })], against(90_000, 20_000))} />).then(() =>
        [...document.body.querySelectorAll(".spend-flag")].at(-1)?.getAttribute("title"),
      );
    expect(await flagged("opus-unknown")).toBe("Median for execute size 3 on opus-unknown: 20.0K WTE");
    expect(await flagged(null)).toBe("Median for execute size 3 on ?: 20.0K WTE");
  });

  it("says why a task has no norm, in the reason the report gives", async () => {
    for (const reason of ["no kind or size", "under 5 peers in kind × size"]) {
      const text = await draw(<SpendRows spend={spent([phase({ noNormReason: reason })])} />);
      expect(text).toContain(`no norm: ${reason}`);
    }
    expect(await draw(<SpendRows spend={spent([phase()], against(2500, 2000))} />)).not.toContain("no norm");
  });

  it("shows the norm without a flag under 3x, and an empty state for a task with no spend", async () => {
    const near = await draw(<SpendRows spend={spent([phase()], against(2500, 2000))} />);
    expect(near).not.toContain("× norm");
    expect(near).toContain("norm 2.0K");
    expect(await draw(<SpendRail spend={spent([])} />)).toContain("No spend in the last 7 days");
    expect(await draw(<SpendRail spend={null} />)).toContain("Spend unavailable");
    expect(await draw(<SpendRail spend={undefined} />)).toContain("Reading spend");
  });
});
