// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SpendPhase } from "../../api";
import { SpendRail, SpendRows, compactWte, fetchSpend, forgetSpend, phasesOf } from "./spend";

const phase = (over: Partial<SpendPhase>): SpendPhase => ({
  task: "TASK-1", phase: "implement", steps: 3, input: 0, output: 0, cache_read: 0, cache_write: 0, wte: 1000,
  compactions: 0, models: ["claude-sonnet-5-5"], kind: "execute", size: 3,
  task_wte: 2500, norm_wte: null, above_norm: false, phase_norm_wte: null, norm_profile: null, no_norm_reason: null, phase_above_norm: false, overcounted: false, ...over,
});
const answer = (spend: SpendPhase[]) => vi.fn(async () => ({ ok: true, json: async () => ({ spend, spendSplits: [] }) }) as unknown as Response);

/** The tasks a fetcher was asked for, by the Detail URL each call read. */
const asked = (fetcher: { mock: { calls: unknown[][] } }) => fetcher.mock.calls.map(([url]) => String(url).replace("/api/tasks/", ""));
/** A fetcher answering each task's Detail: its `spend` and the `splits` that involve it, or a refusal for a task in `down`. */
const detailsOf = (own: Record<string, SpendPhase[]>, splits: object[], down: () => string[] = () => []) => vi.fn(async (url: string) => {
  const id = url.replace("/api/tasks/", "");
  if (down().includes(id)) return { ok: false } as Response;
  return { ok: true, json: async () => ({ spend: own[id] ?? [], spendSplits: splits.filter((s) => Object.values(s).includes(id)) }) } as unknown as Response;
});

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
beforeEach(forgetSpend);
afterEach(() => {
  for (const { root, host } of mounted.splice(0)) { act(() => root.unmount()); host.remove(); }
  vi.unstubAllGlobals();
});

describe("spend", () => {
  it("compacts weighted tokens", () => {
    expect([812, 4200, 130_000, 1_300_000].map(compactWte)).toEqual(["812", "4.2K", "130K", "1.3M"]);
  });

  it("picks the unit after rounding", () => {
    expect([999_700, 99_960, 999.6].map(compactWte)).toEqual(["1.0M", "100K", "1.0K"]);
  });

  it("says the total reads high only on a task holding spend from before calls were counted once", async () => {
    expect(await draw(<SpendRows rows={[phase({ overcounted: true })]} />)).toContain("reads high");
    expect(await draw(<SpendRows rows={[phase({})]} />)).not.toContain("reads high");
  });

  it("keeps one task's phases in lifecycle order", () => {
    const rows = [phase({ phase: "deliver" }), phase({ task: "TASK-2" }), phase({ phase: "setup" })];
    expect(phasesOf(rows, "TASK-1").map((r) => r.phase)).toEqual(["setup", "deliver"]);
  });

  it("asks the server once a minute, and again after a few seconds when it failed", async () => {
    const fetcher = answer([phase({})]);
    await fetchSpend("TASK-1", fetcher, 0);
    await fetchSpend("TASK-1", fetcher, 30_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(asked(fetcher)).toEqual(["TASK-1"]);
    await fetchSpend("TASK-2", fetcher, 30_000);
    expect(asked(fetcher)).toEqual(["TASK-1", "TASK-2"]);
    forgetSpend();
    expect(await fetchSpend("TASK-1", vi.fn(async () => ({ ok: false }) as Response), 0)).toBeNull();
    forgetSpend();
    expect(await fetchSpend("TASK-1", vi.fn(async () => { throw new Error("down"); }), 0)).toBeNull();
    const retry = answer([phase({})]);
    expect(await fetchSpend("TASK-1", retry, 1_000)).toBeNull();
    expect((await fetchSpend("TASK-1", retry, 6_000))?.spend).toHaveLength(1);
  });

  it("bounds a split-out task's read that never settles, then reads again and fills in its total", async () => {
    vi.useFakeTimers();
    try {
      const spendSplits = [{ umbrella: "TASK-1", member: "M1", task: "TASK-2" }];
      vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
      await draw(<SpendRail task="TASK-1" spend={{ spend: [phase({})], spendSplits }} open={() => {}} />);
      const bar = () => document.querySelector('.spend-row[data-phase="split"]')?.textContent;
      expect(bar()).toBeUndefined();
      await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
      expect(bar()).toContain("spend unavailable");
      vi.stubGlobal("fetch", detailsOf({ "TASK-2": [phase({ task: "TASK-2", task_wte: 4200 })] }, spendSplits));
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(bar()).toBe("Split out4.2K1 task, billed on its own");
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["the umbrella", "TASK-1", "Split-out tasks", "TASK-2member M1 · no spend in 7 days", "TASK-2"],
    ["the task split out of it", "TASK-2", "Billed before the split to", "TASK-1as member M1", "TASK-1"],
  ])("links a split-out member's spend from %s to the other task", async (_, task, label, row, other) => {
    const spendSplits = [{ umbrella: "TASK-1", member: "M1", task: "TASK-2" }];
    const fetcher = detailsOf({}, spendSplits);
    vi.stubGlobal("fetch", fetcher);
    const open = vi.fn();

    const text = await draw(<SpendRail task={task} spend={{ spend: [], spendSplits }} open={open} />);
    await act(async () => { document.querySelector<HTMLButtonElement>("button.dep")!.click(); });

    expect(text).toContain("No spend in the last 7 days");
    expect(text).toContain(`${label}${row}`);
    expect(open.mock.calls).toEqual([[other]]);
    // only an umbrella reads the tasks split out of it: its own Detail already came with the rail
    expect(asked(fetcher)).toEqual(task === "TASK-1" ? ["TASK-2"] : []);
  });

  it("draws the umbrella a bar summing its split-out tasks' own spend and lists each task with its spend", async () => {
    const spendSplits = [{ umbrella: "TASK-1", member: "M1", task: "TASK-2" }, { umbrella: "TASK-1", member: "M2", task: "TASK-3" }];
    const own: Record<string, SpendPhase[]> = { "TASK-1": [phase({})], "TASK-2": [phase({ task: "TASK-2", task_wte: 4200, overcounted: true })], "TASK-3": [] };
    vi.stubGlobal("fetch", detailsOf(own, spendSplits));
    const open = vi.fn();

    await draw(<SpendRail task="TASK-1" spend={{ spend: own["TASK-1"], spendSplits }} open={open} />);
    const bar = document.querySelector('.spend-row[data-phase="split"]');
    const rows = [...document.querySelectorAll<HTMLButtonElement>("button.dep")];
    await act(async () => { rows[0].click(); });

    expect(bar?.textContent).toBe("Split out4.2K2 tasks, each billed on its own");
    expect(bar?.querySelector(".bar i")).not.toBeNull();
    expect(rows.map((r) => r.textContent)).toEqual(["TASK-2member M1 · 4.2K WTE · reads high", "TASK-3member M2 · no spend in 7 days"]);
    expect(open.mock.calls).toEqual([["TASK-2"]]);
  });

  it("reads a split-out task's failed spend again and fills in its total", async () => {
    vi.useFakeTimers();
    try {
      const spendSplits = [{ umbrella: "TASK-1", member: "M1", task: "TASK-2" }];
      let down = true;
      vi.stubGlobal("fetch", detailsOf({ "TASK-2": [phase({ task: "TASK-2", task_wte: 4200 })] }, spendSplits, () => (down ? ["TASK-2"] : [])));
      await draw(<SpendRail task="TASK-1" spend={{ spend: [phase({})], spendSplits }} open={() => {}} />);
      const bar = () => document.querySelector('.spend-row[data-phase="split"]')?.textContent;
      expect(bar()).toContain("spend unavailable");

      down = false;
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });

      expect(bar()).toBe("Split out4.2K1 task, billed on its own");
    } finally {
      vi.useRealTimers();
    }
  });

  it("draws no split bar on a task with nothing split out of it", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    await draw(<SpendRail task="TASK-1" spend={{ spend: [phase({})], spendSplits: [] }} open={() => {}} />);
    expect(document.querySelector('.spend-row[data-phase="split"]')).toBeNull();
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("flags a task far above its norm and names each phase with its steps, compactions and models", async () => {
    const text = await draw(<SpendRows rows={[
      phase({ phase: "setup", wte: 150, steps: 1, task_wte: 90_000, norm_wte: 20_000, above_norm: true }),
      phase({ phase: "implement", wte: 89_850, compactions: 2, task_wte: 90_000, norm_wte: 20_000, above_norm: true }),
    ]} />);
    expect(text).toContain("90.0K WTE");
    expect(text).toContain("4.5× norm (20.0K)");
    expect(text).toContain("1 step");
    expect(text).toContain("3 steps · 2 compactions · sonnet-5-5");
  });

  it("names the norm's kind, size and profile in the flag's tooltip, with ? for a null profile", async () => {
    const flagged = (norm_profile: string | null) => draw(<SpendRows rows={[phase({ task_wte: 90_000, norm_wte: 20_000, above_norm: true, norm_profile })]} />)
      .then(() => [...document.body.querySelectorAll(".spend-flag")].at(-1)?.getAttribute("title"));
    expect(await flagged("opus-unknown")).toBe("Median for execute size 3 on opus-unknown: 20.0K WTE");
    expect(await flagged(null)).toBe("Median for execute size 3 on ?: 20.0K WTE");
  });

  it("says why a task has no norm, in the reason the report gives", async () => {
    for (const reason of ["batch umbrella", "under 5 peers in kind × size"]) {
      const text = await draw(<SpendRows rows={[phase({ no_norm_reason: reason })]} />);
      expect(text).toContain(`no norm: ${reason}`);
    }
    expect(await draw(<SpendRows rows={[phase({ norm_wte: 2000 })]} />)).not.toContain("no norm");
  });

  it("shows the norm without a flag under 3x, and an empty state for a task with no spend", async () => {
    const near = await draw(<SpendRows rows={[phase({ norm_wte: 2000 })]} />);
    expect(near).not.toContain("× norm");
    expect(near).toContain("norm 2.0K");
    expect(await draw(<SpendRail task="TASK-1" spend={{ spend: [phase({ task: "TASK-9" })], spendSplits: [] }} open={() => {}} />)).toContain("No spend in the last 7 days");
    expect(await draw(<SpendRail task="TASK-1" spend={null} open={() => {}} />)).toContain("Spend unavailable");
    expect(await draw(<SpendRail task="TASK-1" spend={undefined} open={() => {}} />)).toContain("Reading spend");
  });
});
