// @vitest-environment jsdom
// The task view's header holds the lane's own action and the ⋯ menu; the Status pill opens the moves.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { props, stubWrites, task } from "../../tests/taskViewFixtures";

const frozen = { at: "2026-11-25T20:00:00Z", by: "operator", reason: "waiting for the new host" };

let host: HTMLDivElement, root: Root, write: ReturnType<typeof vi.fn<typeof fetch>>;
type Over = Partial<Parameters<typeof TaskView>[0]>;
const show = (over: Over = {}) => act(() => root.render(<TaskView {...props(over)} />));
const inLane = (lane: string, over: Over = {}): Over => ({ ...over, task: { ...task, ...over.task, lane }, lane });
const one = (selector: string) => host.querySelector<HTMLElement>(selector)!;
const words = (selector: string) => [...host.querySelectorAll(selector)].map((e) => e.textContent);
const click = (e: HTMLElement) => act(async () => e.click());
const press = (e: HTMLElement, key: string) =>
  act(() => void e.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })));
const merge = () => [...host.querySelectorAll("button")].find((b) => b.textContent?.endsWith("Merge when ready"));
const sent = () => write.mock.calls.map(([, init]) => JSON.parse(String(init!.body)));
const phone = () =>
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 900px)",
    addEventListener() {},
    removeEventListener() {},
  }));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  write = vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ changed: ["labels"] })));
  stubWrites(write);
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("Merge when ready", () => {
  it("adds the automerge label on a click and takes it back on the next, one task edit each", async () => {
    show(inLane("review"));
    await click(merge()!);

    expect(merge()!.textContent).toBe("✓ Merge when ready");
    expect(merge()!.getAttribute("aria-pressed")).toBe("true");
    expect(words(".tvrail .chip")).toContain("automerge");

    await click(merge()!);

    expect(merge()!.textContent).toBe("Merge when ready");
    expect(merge()!.getAttribute("aria-pressed")).toBe("false");
    expect(sent()).toMatchObject([
      { base: { labels: ["needs-review"] }, changes: { labels: ["needs-review", "automerge"] } },
      { base: { labels: ["needs-review", "automerge"] }, changes: { labels: ["needs-review"] } },
    ]);
  });

  it("shows why a save was refused and stays as it was before the click", async () => {
    write.mockResolvedValue(new Response(JSON.stringify({ error: "The task changed." }), { status: 409 }));
    const shown = vi.fn();
    Element.prototype.scrollIntoView = shown;
    show(inLane("review"));
    await click(merge()!);
    await act(() => new Promise<void>((done) => requestAnimationFrame(() => done())));

    expect(shown.mock.contexts).toEqual([one(".editrefusal")]);
    expect(one(".editrefusal").textContent).toBe("Save refused. The task changed.");
    expect(merge()!.textContent).toBe("Merge when ready");
    expect(merge()!.getAttribute("aria-pressed")).toBe("false");
  });

  it("leaves an edit in progress open with what was typed", async () => {
    show(inLane("review", { initialEditing: "description" }));
    const editor = one('textarea[data-field="description"]') as HTMLTextAreaElement;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(editor, "half typed");
      editor.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(merge()!);

    expect((one('textarea[data-field="description"]') as HTMLTextAreaElement).value).toBe("half typed");
    expect(sent()[0].changes).toEqual({ labels: ["needs-review", "automerge"] });
  });

  it("is Review's alone: Ready starts a session in its place and every other lane has neither", () => {
    const action = () => words(".startbtn");
    show(inLane("review"));
    expect(action()).toEqual(["Merge when ready"]);
    show(inLane("ready"));
    expect(action()).toEqual(["▶ Start session"]);
    for (const lane of ["in_progress", "waiting", "needs_attention", "done"]) {
      show(inLane(lane));
      expect(action(), lane).toEqual([]);
    }
  });
});

describe("the header", () => {
  it("holds the id, the Star Map link, the lane's action, ⋯ and close, and nothing the menus took over", () => {
    show(inLane("review", { archive: () => {}, freeze: () => {} }));

    expect(words(".tvhead :is(.tvmeta a, .tvmeta button)")).toEqual([
      "TASK-9",
      "Open in Star Map ↗",
      "Merge when ready",
      "⋯",
      "✕",
    ]);
    expect(one(".tvhead .tvlane")).toBeNull();
  });

  it("gives the action its own row under the title on a phone and drops the Star Map link", () => {
    phone();
    show(inLane("review"));
    const title = one(".titlerow");

    expect(title.compareDocumentPosition(merge()!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(one(".tvhead").textContent).not.toContain("Star Map");
  });
});

describe("the Status pill", () => {
  it("opens Move to with the task's moves, their marks and the arrow keys, and Escape closes only the menu", () => {
    const move = vi.fn(),
      close = vi.fn();
    show({ move, close });
    const pill = one(".tvrail .lanebtn"),
      menu = one(".mvmenu");

    expect(menu.hidden).toBe(true);
    press(pill, "ArrowDown");
    expect(menu.hidden).toBe(false);
    expect(menu.textContent).toContain("Move to");
    expect(words(".mvmenu [role=menuitem] .g")).toEqual(["→", "⊘"]);
    press(pill, "Escape");
    expect(menu.hidden).toBe(true);
    expect(close).not.toHaveBeenCalled();

    press(pill, "ArrowDown");
    press(pill, "Enter");
    expect(move).toHaveBeenCalledExactlyOnceWith("in_progress");
  });

  it("closes its menu when the pointer goes down elsewhere", async () => {
    show();
    await click(one(".tvrail .lanebtn"));
    act(() => void one(".tvleft").dispatchEvent(new Event("pointerdown", { bubbles: true })));

    expect(one(".mvmenu").hidden).toBe(true);
  });

  it("has a frozen task's reason under it, and the header does not", () => {
    show({ task: { ...task, frozen } });

    expect(one(".tvrail .rs .row + .frozenote").textContent).toContain("waiting for the new host");
    expect(one(".tvhead .frozenote")).toBeNull();
  });
});

describe("the ⋯ menu", () => {
  const rows = () => [...host.querySelectorAll<HTMLElement>(".moremenu [role=menuitem]")];

  it("lists Hide task, Freeze… and Archive…, each doing its own", async () => {
    const hide = vi.fn(),
      freeze = vi.fn(),
      archive = vi.fn();
    show({ hide, freeze, archive });

    expect(rows().map((r) => r.textContent)).toEqual(["Hide task", "Freeze…", "Archive…"]);
    for (const [i, act] of [hide, freeze, archive].entries()) {
      await click(one(".dots"));
      await click(rows()[i]);
      expect(act).toHaveBeenCalledOnce();
      expect(one(".moremenu").hidden).toBe(true);
    }
  });

  it("offers no freeze where the page cannot write one", () => {
    show();

    expect(rows().map((r) => r.textContent)).toEqual(["Hide task"]);
  });

  it("offers Unfreeze in place of Freeze… on a frozen task", async () => {
    const freeze = vi.fn(),
      unfreeze = vi.fn();
    show({ freeze, unfreeze, archive: () => {}, task: { ...task, frozen } });

    expect(rows().map((r) => r.textContent)).toEqual(["Hide task", "Unfreeze", "Archive…"]);
    await click(one(".dots"));
    await click(rows()[1]);
    expect(unfreeze).toHaveBeenCalledOnce();
    expect(freeze).not.toHaveBeenCalled();
  });
});
