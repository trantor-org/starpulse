// @vitest-environment jsdom
// The task view's header holds the lane's own action and the ⋯ menu; the Status pill opens the moves.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { props, record, stubWrites, task } from "../../tests/taskViewFixtures";
import { spelled } from "../../tests/spelled";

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
  let tag = 0;
  write = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(spelled({ etag: `e${++tag}` }))));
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
      { changes: { labels: ["needs-review", "automerge"] } },
      { etag: "e1", changes: { labels: ["needs-review"] } }, // the second click writes over what the first one answered
    ]);
  });

  it("shows why a save was refused and stays as it was before the click", async () => {
    write.mockResolvedValue(
      new Response(JSON.stringify(spelled({ error: { message: "The task changed." } })), { status: 409 }),
    );
    const shown = vi.fn();
    Element.prototype.scrollIntoView = shown;
    // a busy host can bring the next frame before React has drawn the refusal
    vi.stubGlobal("requestAnimationFrame", (frame: FrameRequestCallback) => queueMicrotask(() => frame(0)));
    show(inLane("review"));
    await click(merge()!);

    expect(shown.mock.contexts).toEqual([one(".editrefusal")]);
    expect(one(".editrefusal").textContent).toBe("Save refused. The task changed.");
    expect(merge()!.textContent).toBe("Merge when ready");
    expect(merge()!.getAttribute("aria-pressed")).toBe("false");
  });

  it("approves every open sign-off in the write that asks for the merge, and neither when it is refused", async () => {
    const signOff = (n: number, over: object = {}) => ({
      ...{ n, text: `Sign-off ${n}`, checked: false, proof: "sign-off" as const },
      ...over,
    });
    const acceptanceCriteria = [
      { n: 1, text: "It works", checked: false },
      signOff(2),
      signOff(3, { checked: true }),
      signOff(4, { text: "~~Sign-off 4~~ dropped" }),
      signOff(5),
    ];
    Element.prototype.scrollIntoView = vi.fn();
    write.mockResolvedValueOnce(
      new Response(JSON.stringify(spelled({ error: { message: "The board said no." } })), { status: 422 }),
    );
    show(inLane("review", { record: { ...record, acceptanceCriteria } }));
    await click(merge()!);

    expect(one(".editrefusal").textContent).toBe("Save refused. The board said no.");
    expect(merge()!.getAttribute("aria-pressed")).toBe("false");

    await click(merge()!);

    const approvals = [
      { n: 2, text: "Sign-off 2" },
      { n: 5, text: "Sign-off 5" },
    ];
    const press = { labels: ["needs-review", "automerge"], approvals };
    expect(sent().map((body) => body.changes)).toEqual([press, press]);
    expect(merge()!.getAttribute("aria-pressed")).toBe("true");

    await click(merge()!);
    expect(sent()[2].changes).toEqual({ labels: ["needs-review"] });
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

  it("waits for a save that added a criterion to read it back", async () => {
    let answer!: (response: Response) => void;
    write.mockResolvedValue(new Response(JSON.stringify(spelled({ changed: ["acceptanceCriteria"] }))));
    // the read back of the task is held open, so it goes past stubWrites, which answers it at once
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
      init?.method ? write(url, init) : new Promise<Response>((done) => (answer = done)),
    );
    show(inLane("review", { initialEditing: "acceptanceCriteria" }));
    await click(one(".sec.on .add"));
    const added = [...host.querySelectorAll<HTMLTextAreaElement>(".sec.on textarea")].at(-1)!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(added, "one more");
      added.dispatchEvent(new Event("input", { bubbles: true }));
    });

    await click(one(".savebtn"));
    await click(merge()!);
    expect(write).toHaveBeenCalledTimes(1);

    write.mockResolvedValue(new Response(JSON.stringify(spelled({ changed: ["labels"] }))));
    await act(async () => answer(new Response("{}", { status: 404 })));
    await click(merge()!);
    expect(write).toHaveBeenCalledTimes(2);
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

    const lit = () => document.getElementById(menu.getAttribute("aria-activedescendant")!);
    const rows = () => menu.querySelectorAll("[role=menuitem]");

    expect(menu.hidden).toBe(true);
    press(pill, "ArrowDown");
    expect(menu.hidden).toBe(false);
    expect(menu.textContent).toContain("Move to");
    expect(menu.getAttribute("aria-label")).toBe("Move to");
    expect(words(".mvmenu [role=menuitem] .g")).toEqual(["→", "⊘"]);
    expect(document.activeElement).toBe(menu);
    expect(lit()).toBe(rows()[0]);
    press(menu, "ArrowDown");
    expect(lit()).toBe(rows()[1]);
    press(menu, "Escape");
    expect(menu.hidden).toBe(true);
    expect(document.activeElement).toBe(pill);
    expect(close).not.toHaveBeenCalled();

    press(pill, "ArrowDown");
    press(menu, "Enter");
    expect(move).toHaveBeenCalledExactlyOnceWith("in_progress");
  });

  it("closes an open menu alone on Escape while a section editor is open, keeping what was typed", async () => {
    show({ initialEditing: "description" });
    const editor = () => host.querySelector<HTMLTextAreaElement>('textarea[data-field="description"]');
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(editor(), "half typed");
      editor()!.dispatchEvent(new Event("input", { bubbles: true }));
    });

    for (const [button, menu] of [
      [".dots", ".moremenu"],
      [".tvrail .lanebtn", ".mvmenu"],
    ]) {
      await click(one(button));
      press(document.activeElement as HTMLElement, "Escape");

      expect(one(menu).hidden, menu).toBe(true);
      expect(editor()?.value, menu).toBe("half typed");
    }
    press(document.activeElement as HTMLElement, "Escape");
    expect(editor()).toBeNull();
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

  it("offers Archive… only in a state the board does not say ends a task", () => {
    const menuIn = (lane: string) => {
      show(inLane(lane, { archive: () => {}, freeze: () => {}, ended: ["shipped"] }));
      return rows().map((r) => r.textContent);
    };

    expect(menuIn("shipped")).toEqual(["Hide task", "Freeze…"]);
    expect(menuIn("done")).toEqual(["Hide task", "Freeze…", "Archive…"]);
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
