// @vitest-environment jsdom
// Freeze… asks its reason in a dialog over the open task, and a conflicted pull request looks the same with and without merge intent.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { card } from "../../tests/cards";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { detailOf, record, wholeOf } from "../../tests/taskViewFixtures";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { loadTaskDialog } from "./taskDialog";
import { spelled } from "../../tests/spelled";

const url = "https://github.com/o/r/pull/12";
const conflicted = (labels: string[]) =>
  card("TASK-1", "review", {
    labels,
    prs: [
      {
        number: 12,
        repo: "o/r",
        url,
        checks: "pass",
        conflicting: true,
        merged: false,
        merge_sha: null,
        merged_at: null,
        threads: 0,
        stale: false,
      },
    ],
    machines: [
      {
        machine: "ci",
        state: "conflicting",
        at: 2,
        trail: [
          { event: "PR_OPENED", state: "opened", at: 1, id: `ci:${url}:1` },
          { event: "CONFLICTED", state: "conflicting", at: 2, id: `ci:${url}:2` },
        ],
      },
    ],
  });

let host: HTMLDivElement, root: Root;
let answer: () => Response | Promise<Response>;
const writes: unknown[] = [];
const settle = () =>
  act(async () => {
    for (let i = 0; i < 8; i++) await Promise.resolve();
  });
const open = async (task: KanbanTask) => {
  const hud = { cards: [task], names: { ready: "Ready", review: "Review" }, roles: LIFECYCLE_ROLES };
  const moves = new MoveStore(vi.fn() as never);
  act(() =>
    root.render(
      <Kanban
        hud={hud as unknown as HudState}
        moves={moves}
        starts={new StartStore((async () => ({})) as never, moves)}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={null}
      />,
    ),
  );
  act(() => host.querySelector<HTMLElement>("#cols .card")!.click());
  await settle();
};
const box = () => document.querySelector<HTMLElement>("#efa [role=alertdialog]");
const modal = () => document.querySelector<HTMLElement>("#kbm [role=dialog]");
const button = (text: string) => [...box()!.querySelectorAll("button")].find((b) => b.textContent === text)!;
// from the body, so the document's listeners under the box hear whatever it lets through
const key = (init: KeyboardEventInit) =>
  act(
    async () =>
      void document.body.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init })),
  );
const editor = () => modal()!.querySelector<HTMLTextAreaElement>('textarea[data-field="description"]');
const draft = (text: string) => {
  act(() => modal()!.querySelector<HTMLElement>('[aria-label="Edit description"]')!.click());
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(editor(), text);
    editor()!.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const type = (text: string) =>
  act(() => {
    const reason = box()!.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(reason, text);
    reason.dispatchEvent(new Event("input", { bubbles: true }));
  });
const pick = (text: string) => {
  const row = [...document.querySelectorAll<HTMLElement>("#kbm [role=menuitem]")].find((r) => r.textContent === text)!;
  act(() => row.click());
};
const askFreeze = () => pick("Freeze…");

beforeAll(async () => void (await loadTaskDialog()));
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  writes.length = 0;
  answer = () => new Response("{}");
  vi.stubGlobal("fetch", async (_: string, init?: RequestInit) => {
    if (init?.method !== "PATCH") return new Response(JSON.stringify(spelled(wholeOf(detailOf(record)))));
    writes.push(JSON.parse(String(init.body)).changes);
    return answer();
  });
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("the freeze dialog", () => {
  it("keeps Freeze off until a reason is typed, then sends it and closes over the open task", async () => {
    await open(card("TASK-1", "ready"));
    askFreeze();

    expect(box()!.textContent).toContain("Freeze TASK-1?");
    type("  ");
    expect(button("Freeze").disabled).toBe(true);
    await key({ key: "Enter", ctrlKey: true });
    expect(writes).toEqual([]);

    type("waiting for the new host");
    act(() => button("Freeze").click());
    await settle();

    expect(writes).toEqual([{ frozen: { reason: "waiting for the new host" } }]);
    expect(box()).toBeNull();
    expect(modal()).not.toBeNull();
  });

  it("sends on Ctrl+Enter and closes alone on Escape", async () => {
    await open(card("TASK-1", "ready"));
    askFreeze();
    await key({ key: "Escape" });
    expect(box()).toBeNull();
    expect(modal()).not.toBeNull();

    askFreeze();
    type("hold");
    await key({ key: "Enter", ctrlKey: true });
    await settle();
    expect(writes).toEqual([{ frozen: { reason: "hold" } }]);
  });

  it("takes Escape and Ctrl+Enter over an open section editor, whose text stays", async () => {
    await open(card("TASK-1", "ready"));
    draft("half typed");
    askFreeze();
    await key({ key: "Escape" });
    expect(box()).toBeNull();
    expect(editor()!.value).toBe("half typed");

    askFreeze();
    type("hold");
    await key({ key: "Enter", ctrlKey: true });
    await settle();
    expect(editor()!.value).toBe("half typed");
    expect(writes).toEqual([{ frozen: { reason: "hold" } }]);
  });

  it("keeps Escape and Ctrl+Enter from the editor under it while the freeze is in flight", async () => {
    answer = () => new Promise<Response>(() => {});
    await open(card("TASK-1", "ready"));
    draft("half typed");
    askFreeze();
    type("hold");
    await key({ key: "Enter", ctrlKey: true });

    await key({ key: "Escape" });
    await key({ key: "Enter", ctrlKey: true });

    expect(box()).not.toBeNull();
    expect(editor()!.value).toBe("half typed");
    expect(writes).toEqual([{ frozen: { reason: "hold" } }]);
  });

  it("is modal: Tab and Shift+Tab go round its own controls", async () => {
    await open(card("TASK-1", "ready"));
    askFreeze();
    type("hold");
    const reason = box()!.querySelector("textarea");

    expect(box()!.getAttribute("aria-modal")).toBe("true");
    await key({ key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(button("Freeze"));
    await key({ key: "Tab" });
    expect(document.activeElement).toBe(reason);
  });

  it("has no part in Unfreeze, which is sent at once", async () => {
    await open(card("TASK-1", "ready", { frozen: { at: "2026-11-25T20:00:00Z", by: "operator", reason: "hold" } }));
    pick("Unfreeze");
    await settle();

    expect(box()).toBeNull();
    expect(writes).toEqual([{ frozen: null }]);
  });

  it("stays open with the cause when the freeze is refused", async () => {
    answer = () =>
      new Response(JSON.stringify(spelled({ error: { message: "it is already frozen" } })), { status: 409 });
    await open(card("TASK-1", "ready"));
    askFreeze();
    type("hold");
    await key({ key: "Enter", ctrlKey: true });
    await settle();

    expect(box()!.querySelector("[role=alert]")!.textContent).toBe("Not frozen: it is already frozen");
  });
});

describe("a Review task with a conflicted pull request", () => {
  it("keeps the modal's conflicting light and the card's conflict look, and the card says nothing of the request", async () => {
    const drawn: string[] = [];
    for (const labels of [[], ["automerge"]]) {
      await open(conflicted(labels));
      const cardEl = host.querySelector<HTMLElement>("#cols .card")!;

      expect(modal()!.querySelector(".pull .chk.fail")?.textContent).toBe("conflicting");
      expect(cardEl.querySelector(".pr.conflict")).not.toBeNull();
      expect(cardEl.textContent).not.toMatch(/merge when ready|automerge/i);
      drawn.push(cardEl.innerHTML);
    }
    expect(drawn[1]).toBe(drawn[0]);
  });
});
