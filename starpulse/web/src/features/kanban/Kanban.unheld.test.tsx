// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { beforeEach, describe, expect, it } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { card } from "../../tests/cards";
import { mount } from "../../tests/mount";

let host: HTMLDivElement, root: Root;
const draw = (cards: KanbanTask[]) => {
  const hud = { cards, names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() =>
    root.render(
      <Kanban
        hud={hud}
        moves={moves}
        starts={new StartStore((async () => ({})) as never, moves)}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={null}
        onQuery={() => {}}
      />,
    ),
  );
};
const toggle = () => host.querySelector<HTMLButtonElement>("section[data-lane=in_progress] h2 button[aria-pressed]");
const ids = () =>
  [...host.querySelectorAll<HTMLElement>("section[data-lane=in_progress] .card")].map((c) => c.dataset.id);
const chip = (id: string) => host.querySelector<HTMLElement>(`.card[data-id=${id}] .who`)?.textContent;

const lane = [
  card("TASK-1", "in_progress", { assignee: "@agent-a" }),
  card("TASK-2", "in_progress", { assignee: "" }),
  card("TASK-3", "in_progress", { assignee: "" }),
  card("TASK-4", "in_progress", { assignee: "@agent-b" }),
  card("TASK-5", "ready", { assignee: "" }),
];

beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, "", "/");
  ({ host, root } = mount(null));
});

describe("the In Progress lane's unheld toggle", () => {
  it("counts the unheld cards, filters to them on a click and restores all on a second", () => {
    draw(lane);

    expect(toggle()!.textContent).toBe("2 unheld");
    expect(toggle()!.getAttribute("aria-pressed")).toBe("false");
    expect(ids().sort()).toEqual(["TASK-1", "TASK-2", "TASK-3", "TASK-4"]);

    act(() => toggle()!.click());
    expect(toggle()!.getAttribute("aria-pressed")).toBe("true");
    expect(ids().sort()).toEqual(["TASK-2", "TASK-3"]);

    act(() => toggle()!.click());
    expect(toggle()!.getAttribute("aria-pressed")).toBe("false");
    expect(ids()).toHaveLength(4);
  });

  it("draws no toggle when every card is held, and clears itself when the last unheld task is claimed", () => {
    draw(lane);
    act(() => toggle()!.click());

    draw(lane.map((t) => (t.id === "TASK-2" || t.id === "TASK-3" ? { ...t, assignee: "@agent-c" } : t)));
    expect(toggle()).toBeNull();
    expect(ids()).toHaveLength(4);

    draw(lane);
    expect(toggle()!.getAttribute("aria-pressed")).toBe("false");
  });

  it("composes with the milestone filter", () => {
    history.replaceState(null, "", "/?milestone=m-1");
    draw(lane.map((t) => (t.id === "TASK-3" ? { ...t, milestone: "m-1" } : t)));

    expect(toggle()!.textContent).toBe("1 unheld");
    act(() => toggle()!.click());
    expect(ids()).toEqual(["TASK-3"]);
  });
});

describe("the In Progress card's footer chip", () => {
  it("draws a held card with only its holder", () => {
    draw(lane);

    expect(chip("TASK-1")).toBe("agent-a");
    expect(chip("TASK-4")).toBe("agent-b");
  });

  it("draws an unheld card, in the working lane or outside it, as unassigned", () => {
    draw(lane);

    expect(chip("TASK-3")).toBe("unassigned");
    expect(chip("TASK-5")).toBe("unassigned");
  });
});
