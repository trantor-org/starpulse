// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore, type Post } from "./move";
import { StartStore } from "./start";
import { loadTaskDialog } from "./taskDialog";
import type { TaskRecord } from "./taskViewModel";
import { detailOf, wholeOf } from "../../tests/taskViewFixtures";
import { spelled } from "../../tests/spelled";

const WARNINGS = [
  { reason: "Review needs a ready pull request: run `starpulse command run ready`", skill: "deliver" },
  { reason: "Review needs every Acceptance Criterion checked", skill: "" },
];
const task: KanbanTask = {
  id: "TASK-1",
  title: "title TASK-1",
  lane: "in_progress",
  milestone: "",
  labels: [],
  assignee: "",
  dependencies: [],
  openDeps: 0,
  prs: [],
  pauseReason: "",
  live: null,
  moves: {
    review: {
      allowed: false,
      reason: WARNINGS[0].reason,
      skill: "deliver",
      actors: { operator: { allowed: true, reason: "", skill: "", warnings: WARNINGS } },
    },
  },
  entered: 0,
  created: null,
  workableSince: null,
  machines: [],
};
const record: TaskRecord = {
  title: "title TASK-1",
  priority: "High",
  labels: [],
  milestone: "",
  description: "",
  plan: "",
  notes: "",
  acceptanceCriteria: [],
  session: "",
};
const hud = { cards: [task], names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;

let host: HTMLDivElement, root: Root, post: ReturnType<typeof vi.fn<Post>>;
const settle = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await Promise.resolve();
  });
const box = () => document.querySelector<HTMLElement>("#efa [role=alertdialog]");
const press = (label: string) =>
  act(
    () =>
      void [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === label)!.click(),
  );
const pickReview = () => {
  act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());
  act(() => void document.querySelector<HTMLElement>('.mvmenu [role="menuitem"].warn')!.click());
};

beforeAll(async () => void (await loadTaskDialog()));
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok: true, json: async () => spelled(wholeOf(detailOf(record))) })),
  );
  post = vi.fn<Post>(async () => ({ ok: true }));
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  const moves = new MoveStore(post);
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
      />,
    ),
  );
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("the warn-and-confirm box from the task view's Move to", () => {
  it("lists each broken rule with Confirm and Cancel, and writes nothing until Confirm", async () => {
    pickReview();
    await settle();

    expect(box()?.textContent).toContain("Move TASK-1 to review?");
    expect(box()?.textContent).toContain("This move breaks 2 rules of the review lane.");
    expect(box()?.querySelectorAll(".rules .warn")).toHaveLength(2);
    expect(document.activeElement?.textContent).toBe("Cancel");
    expect(box()?.querySelector(".rules code")?.textContent).toBe("starpulse command run ready");
    expect(post).not.toHaveBeenCalled();
  });

  it("closes on Cancel with nothing written", async () => {
    pickReview();
    press("Cancel");
    await settle();

    expect(box()).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it("writes the move on Confirm and closes once the writer answers", async () => {
    pickReview();
    press("Confirm");
    await settle();

    expect(post).toHaveBeenCalledExactlyOnceWith("TASK-1", "review", "in_progress");
    expect(box()).toBeNull();
  });

  it("stays open on a refused Confirm with only Cancel live", async () => {
    post.mockResolvedValueOnce({ ok: false, reason: "changed", skill: "" });
    pickReview();
    press("Confirm");
    await settle();

    expect(box()?.querySelector('[role="alert"]')?.textContent).toContain("Not moved: changed");
    expect([...box()!.querySelectorAll("button")].map((b) => [b.textContent, b.disabled])).toEqual([
      ["Cancel", false],
      ["Confirm", true],
    ]);
  });

  it("cancels on Escape without closing the task view behind it", async () => {
    pickReview();
    act(() => void dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    await settle();

    expect(box()).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(document.querySelector("[role=dialog]")).not.toBeNull();
  });

  const key = async (name: string, init: KeyboardEventInit = {}) => {
    act(() => {
      const event = new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...init });
      (document.activeElement ?? document.body).dispatchEvent(event);
    });
    await settle();
  };
  const notes = () => document.querySelector<HTMLTextAreaElement>(".sec.on textarea");
  const saves = () => vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "PATCH");
  const moveWithNotesOpen = async () => {
    act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());
    await settle();
    act(() => document.querySelector<HTMLElement>('button.pen[aria-label="Edit notes"]')!.click());
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    act(() => {
      setter.call(notes(), "half a note");
      notes()!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    act(() => document.querySelector<HTMLElement>('.mvmenu [role="menuitem"].warn')!.click());
  };

  it("keeps Escape and Ctrl+Enter from the open editor while the move is in flight", async () => {
    post.mockReturnValueOnce(new Promise(() => {}));
    await moveWithNotesOpen();
    press("Confirm");

    await key("Escape");
    await key("Enter", { ctrlKey: true });

    expect(notes()?.value).toBe("half a note");
    expect(box()).not.toBeNull();
    expect(post).toHaveBeenCalledOnce();
    expect(saves()).toEqual([]);
  });

  it("keeps Ctrl+Enter and Escape from the open editor after a refusal", async () => {
    post.mockResolvedValueOnce({ ok: false, reason: "changed", skill: "" });
    await moveWithNotesOpen();
    press("Confirm");
    await settle();

    await key("Enter", { ctrlKey: true });
    expect(notes()?.value).toBe("half a note");
    expect(saves()).toEqual([]);
    await key("Escape");

    expect(box()).toBeNull();
    expect(notes()?.value).toBe("half a note");
  });

  it("steps Tab onto a rules list long enough to scroll", async () => {
    vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(500);
    await moveWithNotesOpen();

    await key("Tab", { shiftKey: true });

    expect(document.activeElement?.getAttribute("aria-label")).toBe("Broken rules");
    vi.restoreAllMocks();
  });

  it("keeps Tab and Shift+Tab inside the box", async () => {
    await moveWithNotesOpen();
    const focused = () => (box()!.contains(document.activeElement) ? document.activeElement!.textContent : "outside");

    await key("Tab");
    expect(focused()).toBe("Confirm");
    await key("Tab");
    expect(focused()).toBe("Cancel");
    await key("Tab", { shiftKey: true });
    expect(focused()).toBe("Confirm");
  });
});

describe("a board whose streamed moves leave the guards unjudged", () => {
  it("offers the Move to warning and asks on the verdicts read when the task opened", async () => {
    const unjudged: KanbanTask = { ...task, moves: { review: { allowed: true, reason: "", skill: "" } } };
    const judged = Object.entries(task.moves).map(([to, move]) => ({
      to,
      writers: [],
      warnings: [],
      ...move,
      actors: Object.entries(move.actors ?? {}).map(([actor, verdict]) => ({ actor, ...verdict })),
    }));
    const read = vi.fn(async (url: string) => ({
      ok: true,
      json: async () => (url.endsWith("/record") ? { ...spelled(wholeOf(detailOf(record))), moves: judged } : {}),
    }));
    vi.stubGlobal("fetch", read);
    const standing = vi.fn(async () => task.moves);
    const moves = new MoveStore(post, undefined, standing);
    act(() =>
      root.render(
        <Kanban
          hud={{ ...hud, cards: [unjudged] } as HudState}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
        />,
      ),
    );
    act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());
    await settle();
    act(() => void document.querySelector<HTMLElement>('.mvmenu [role="menuitem"].warn')!.click());
    await settle();

    // the menu offers the verdicts the modal's record read answered; the move itself is judged again by the store, as a drag is
    expect(read.mock.calls[0][0]).toBe("/api/v1/tasks/TASK-1/record");
    expect(standing).toHaveBeenCalledWith("TASK-1");
    expect(box()?.querySelectorAll(".rules .warn")).toHaveLength(2);
    expect(post).not.toHaveBeenCalled();
  });
});
