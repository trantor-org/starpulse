// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { forgetSpend } from "./spend";
import sheet from "../../style.css?raw";
import { props } from "../../tests/taskViewFixtures";

const row = { task: "TASK-1", phase: "implement", steps: 3, compactions: 2, models: ["claude-sonnet-5-5"], wte: 900, task_wte: 900, norm_wte: null, above_norm: false, no_norm_reason: "under 5 peers in kind × size" };
const answered = (spend: unknown[]) => ({ ok: true, json: async () => ({ data: { task: { spend, spendSplits: [] } } }) }) as Response;

/** The Spend section's boxes, without their text: every line has one fixed height, so equal boxes are an equal height. */
const boxes = (host: Element) => {
  const spend = [...host.querySelectorAll(".tvrail section")].find((s) => s.querySelector(".t")?.textContent === "Spend")!;
  return [...spend.querySelectorAll(".spend, .spend-total, .spend-row, .spend-row > *")].map((el) => el.classList.item(0));
};

afterEach(() => { forgetSpend(); vi.unstubAllGlobals(); document.body.innerHTML = ""; });

describe("the task view's Spend rail", () => {
  it.each([["one phase", [row]], ["no spend", []]])("holds its loaded height while the read is pending: %s", async (_, spend) => {
    let answer!: (response: Response) => void;
    const read = new Promise<Response>((resolve) => { answer = resolve; });
    vi.stubGlobal("fetch", vi.fn(() => read));
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    await act(async () => { root.render(<TaskView {...props({ task: { ...props().task, id: "TASK-1" } })} />); });
    const pending = boxes(host);
    expect(host.querySelector(".spend.skel .ghost")).not.toBeNull();

    await act(async () => { answer(answered(spend)); await new Promise((r) => setTimeout(r)); });

    expect(host.querySelector(".spend.skel")).toBeNull();
    expect(pending.filter((c) => c === "spend-row")).toHaveLength(5);
    expect(boxes(host)).toEqual(pending);
    act(() => root.unmount());
  });

  it("fixes each Spend line's height, so a long line never wraps it taller", () => {
    const rule = (selector: string) => sheet.split("\n").find((line) => line.startsWith(`#kbm .tvrail ${selector} {`)) ?? "";

    expect(rule(".spend-total")).toMatch(/flex-wrap: nowrap; .*height: calc\(/);
    expect(rule(".spend-row")).toMatch(/grid-template-rows: calc\([^;]+ 4px calc\(/);
    expect(rule(".spend-row .sub")).toContain("white-space: nowrap");
  });
});
