// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore, startLane } from "./start";
import { card } from "../../tests/cards";

// every card asks startLane while it draws, so its calls count the cards a render drew
vi.mock("./start", async (actual) => {
  const start = await actual<typeof import("./start")>();
  return { ...start, startLane: vi.fn(start.startLane) };
});

const hud = {
  cards: [card("TASK-1"), card("TASK-2"), card("TASK-3")],
  names: {},
  roles: LIFECYCLE_ROLES,
  settled: [],
  stats: "live · 10:00 MST",
  dags: ["a"],
  pools: [],
  feed: [],
} as unknown as HudState;

let host: HTMLDivElement, root: Root;
const moves = new MoveStore(async () => ({ ok: true }) as never);
const starts = new StartStore((async () => ({})) as never, moves);
const noop = () => {};
const show = (h: HudState) =>
  act(() =>
    root.render(
      <Kanban
        hud={h}
        moves={moves}
        starts={starts}
        compact={false}
        starMap={noop}
        searchSlot={null}
        outlineSlot={null}
      />,
    ),
  );
const drawn = () => vi.mocked(startLane).mock.calls.length;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  show(hud);
  vi.mocked(startLane).mockClear();
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("a stream event that changes no card the board shows", () => {
  it("draws no card again", () => {
    // a dags event rewrites the clock, the DAG names and the feed, which the Kanban never shows
    show({ ...hud, stats: "live · 10:01 MST", dags: ["a", "b"], feed: [{ key: "k" }] } as unknown as HudState);

    expect(drawn()).toBe(0);
  });

  it("still draws the card that changes, and only that one", () => {
    show({ ...hud, cards: [card("TASK-1", "ready", { title: "renamed" }), ...hud.cards.slice(1)] });

    expect(drawn()).toBe(1);
    expect(host.querySelector('#cols .card[data-id="TASK-1"]')?.textContent).toContain("renamed");
  });
});

describe("a working card's footer holder", () => {
  const MIN = 60;
  const t0 = new Date("2026-11-16T10:00:00Z").getTime() / 1000;
  const working = (assignee: string, extra: Partial<KanbanTask> = {}): KanbanTask => ({
    ...card("TASK-9"),
    lane: "in_progress",
    assignee,
    ...extra,
  });
  const shown = (t: KanbanTask) => show({ ...hud, cards: [t] });
  const chip = () => host.querySelector<HTMLElement>(".card[data-id=TASK-9] .who")!;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
    vi.setSystemTime(t0 * 1000);
    // the board read its clock when the outer setup drew it, so this block's board starts on the fixed clock
    act(() => root.unmount());
    root = createRoot(host);
  });
  afterEach(() => vi.useRealTimers());

  it("draws a held card with only its holder, however long it has been held", () => {
    shown(working("@agent-a"));
    expect(chip().textContent).toBe("agent-a");

    act(() => void vi.advanceTimersByTime(30 * MIN * 1000));
    expect(chip().textContent).toBe("agent-a");
  });
});

describe("a card's total time in its lane", () => {
  const MIN = 60,
    HOUR = 3600;
  const t0 = new Date("2026-11-16T10:00:00Z").getTime() / 1000;
  const on = (lane: string, seconds: number, stays: number, open: number): KanbanTask => ({
    ...card("TASK-9"),
    lane,
    worked: { seconds, stays },
    timeBudget: null,
    entered: t0 - open,
  });
  const shown = (t: KanbanTask) => show({ ...hud, names: { in_progress: "In Progress" }, cards: [t] });
  const total = () => host.querySelector<HTMLElement>(".card[data-id=TASK-9] .foot .worked");

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval", "setTimeout", "clearTimeout"] });
    vi.setSystemTime(t0 * 1000);
    act(() => root.unmount());
    root = createRoot(host);
  });
  afterEach(() => vi.useRealTimers());

  it("adds the open stay to the closed ones, ticks it and counts it in the tooltip", () => {
    shown(on("in_progress", 3 * HOUR, 2, 14 * MIN));
    expect(total()?.textContent).toBe("3h 14m");
    expect(total()?.title).toBe("In Progress 3h 14m in total over 3 stays");

    act(() => void vi.advanceTimersByTime(MIN * 1000));
    expect(total()?.textContent).toBe("3h 15m");
  });

  it.each([
    [0, 47 * MIN, "47m"],
    [HOUR, HOUR + 14 * MIN, "2h 14m"],
    [26 * HOUR, HOUR, "1d 3h"],
  ])("draws %i closed and %i open seconds in two units", (closed, open, text) => {
    shown(on("in_progress", closed, closed ? 1 : 0, open));
    expect(total()?.textContent).toBe(text);
  });

  it("ticks an In Progress card into the warning colour and then red", () => {
    shown(on("in_progress", 0, 0, 14 * MIN));
    expect(total()?.className).toBe("worked");

    act(() => void vi.advanceTimersByTime(MIN * 1000));
    expect([total()?.textContent, total()?.className]).toEqual(["15m", "worked warm"]);

    act(() => void vi.advanceTimersByTime(15 * MIN * 1000));
    expect([total()?.textContent, total()?.className]).toEqual(["30m", "worked late"]);
  });
});
