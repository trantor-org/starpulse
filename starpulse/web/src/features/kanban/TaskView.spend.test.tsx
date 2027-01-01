// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import sheet from "../../style.css?raw";
import { props } from "../../tests/taskViewFixtures";

const row = {
  phase: "implement",
  steps: 3,
  compactions: 2,
  models: ["claude-sonnet-5-5"],
  backgroundModels: [],
  wte: 900,
  noNormReason: "under 5 peers in kind × size",
};

/** The Spend section's boxes, without their text: equal boxes are an equal height until a grey line wraps. */
const boxes = (host: Element) => {
  const spend = [...host.querySelectorAll(".tvrail section")].find(
    (s) => s.querySelector(".t")?.textContent === "Spend",
  )!;
  return [...spend.querySelectorAll(".spend, .spend-total, .spend-row, .spend-row > *")].map((el) =>
    el.classList.item(0),
  );
};

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

describe("the task view's Spend rail", () => {
  it.each([
    ["one phase", [row]],
    ["no spend", []],
  ])("holds its loaded height while the read is pending: %s", async (_, spend) => {
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    const own = { ...props().task, id: "TASK-1" };
    await act(async () => {
      root.render(<TaskView {...props({ task: own })} />);
    });
    const pending = boxes(host);
    expect(host.querySelector(".spend.skel .ghost")).not.toBeNull();

    await act(async () => {
      root.render(
        <TaskView
          {...props({
            task: own,
            spend: { wte: 900, normWte: null, normRatio: null, sessions: 1, phases: spend } as never,
          })}
        />,
      );
    });

    expect(host.querySelector(".spend.skel")).toBeNull();
    expect(pending.filter((c) => c === "spend-row")).toHaveLength(4);
    expect(boxes(host)).toEqual(pending);
    const weights =
      "Weighted token equivalents: an uncached input token is 1, an output token 5 (3 on Grok 4.7), " +
      "and cache reads and writes at their model's published price";
    expect(host.querySelector(".spend-total .big")?.getAttribute("title")).toBe(spend.length ? weights : undefined);
    act(() => root.unmount());
  });

  it("fixes the total line's height, and lets a phase's grey line wrap whole past its one-line height", () => {
    const rule = (selector: string) =>
      sheet.split("\n").find((line) => line.startsWith(`#kbm .tvrail ${selector} {`)) ?? "";

    expect(rule(".spend-total")).toMatch(/flex-wrap: nowrap; .*height: calc\(/);
    expect(rule(".spend-row")).toMatch(/grid-template-rows: calc\([^;]+ 4px minmax\(calc\([^;]+, auto\);/);
    expect(rule(".spend-row .sub")).toContain("overflow-wrap: anywhere");
    expect(rule(".spend-row .sub")).not.toMatch(/nowrap|overflow: hidden|ellipsis/);
    expect(rule(".spend-row .sub span")).toContain("white-space: nowrap"); // a model's name, which breaks at no hyphen
  });
});
