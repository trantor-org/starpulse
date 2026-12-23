// @vitest-environment jsdom
// A listed card dropped on In progress asks how it starts, unless the verdict read when it lifts refuses the move.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { Kanban } from "../../templates/kanban/Kanban";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore } from "./start";

const card: KanbanTask = {
  id: "T-1",
  title: "title T-1",
  lane: "ready",
  milestone: "m-1",
  labels: [],
  assignee: "",
  dependencies: [],
  openDeps: 0,
  prs: [],
  pauseReason: "",
  live: null,
  moves: {},
  entered: 100,
  created: null,
  workableSince: null,
  machines: [],
};

let host: HTMLDivElement, root: Root;

const dropOnWorking = async (standing: KanbanTask["moves"]) => {
  const moves = new MoveStore((async () => ({ ok: true })) as never, undefined, async () => standing);
  const starts = new StartStore((async () => ({})) as never, moves);
  const hud = {
    cards: [card],
    names: { ready: "Ready", in_progress: "In progress" },
    roles: LIFECYCLE_ROLES,
    claims: {},
    settled: [],
    boardUrl: null,
  } as unknown as HudState;
  act(() =>
    root.render(
      <Kanban
        hud={hud}
        moves={moves}
        starts={starts}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={null}
      />,
    ),
  );
  const fire = (target: EventTarget, type: string, x: number) =>
    act(() => void target.dispatchEvent(new MouseEvent(type, { bubbles: true, button: 0, clientX: x, clientY: 10 })));
  const working = host.querySelector<HTMLElement>(`#cols .col[data-lane="in_progress"]`)!;
  document.elementFromPoint = () => working;
  fire(host.querySelector(`.card[data-id="T-1"]`)!, "pointerdown", 10);
  fire(window, "pointermove", 60);
  await act(async () => {});
  fire(window, "pointermove", 120);
  fire(window, "pointerup", 120);
  await act(async () => {});
  return starts.get().asking;
};

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  Element.prototype.scrollIntoView = () => {};
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("a listed card dropped on In progress", () => {
  it("asks how it starts when the read verdict allows the move", async () => {
    expect(await dropOnWorking({ in_progress: { allowed: true, reason: "", skill: "" } })).toMatchObject({
      task: { id: "T-1" },
    });
  });

  it("asks nothing when the read verdict refuses the move", async () => {
    expect(
      await dropOnWorking({ in_progress: { allowed: false, reason: "TASK-2 is not Done", skill: "" } }),
    ).toBeNull();
  });
});
