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
import { TaskView } from "./TaskView";
import { PRE_DRAW_REST_MS, RecordCache, type TaskRecord } from "./taskViewModel";

// every card asks startLane while it draws, so its calls count the cards a render drew
vi.mock("./start", async (actual) => {
  const start = await actual<typeof import("./start")>();
  return { ...start, startLane: vi.fn(start.startLane) };
});

// every modal body drawn calls TaskView, so its calls count the times the modal's tree was drawn
vi.mock("./TaskView", async (actual) => {
  const view = await actual<typeof import("./TaskView")>();
  return { ...view, TaskView: vi.fn(view.TaskView) };
});

const card = (id: string): KanbanTask => ({
  id, title: `title ${id}`, lane: "ready", milestone: "", labels: [], assignee: "", dependencies: [], openDeps: 0, prs: [], pauseReason: "", live: null, released: false, moves: {}, entered: 0, created: null, workableSince: null, machines: [],
});
const hud = { cards: [card("TASK-1"), card("TASK-2"), card("TASK-3")], names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
const record: TaskRecord = {
  title: "title TASK-1", priority: "High", labels: [], milestone: "", dependencies: [], description: "the full record's description", plan: "1. Write the test", notes: "the full record's notes",
  acceptanceCriteria: [], definitionOfDone: [], session: "",
};

let host: HTMLDivElement, root: Root, fetched: string[], histories: string[];
const cardOf = (id: string) => host.querySelector<HTMLElement>(`#cols .card[data-id="${id}"]`)!;
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); });
const hover = (el: HTMLElement) => act(() => void el.dispatchEvent(new MouseEvent("pointerover", { bubbles: true })));
const leave = (el: HTMLElement) => act(() => void el.dispatchEvent(new MouseEvent("pointerout", { bubbles: true, relatedTarget: document.body })));
const rest = () => act(async () => { await new Promise((r) => setTimeout(r, PRE_DRAW_REST_MS + 20)); for (let i = 0; i < 5; i++) await Promise.resolve(); });

/** What a request asks for: `record TASK-N` for the task query's record, `null` for any other task query, else its URL. */
const asked = (url: string, init?: RequestInit): string | null => {
  if (url !== "/graphql") return url;
  const { query, variables } = JSON.parse(String(init?.body));
  return /\brecord\b/.test(query) ? `record ${variables.id}` : null;
};
const recordReply = { ok: true, json: async () => ({ data: { task: { record } } }) };

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  fetched = [];
  histories = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const ask = asked(url, init);
    if (ask) fetched.push(ask);
    return recordReply;
  }));
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} />));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("opening a task's modal", () => {
  it("reads the record when a card is pressed or focused, before the click lands", async () => {
    act(() => void cardOf("TASK-1").dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })));
    await settle();
    expect(fetched).toEqual(["record TASK-1"]);

    act(() => cardOf("TASK-2").focus());
    await settle();
    expect(fetched).toEqual(["record TASK-1", "record TASK-2"]);
  });

  it("reads the revision count beside the record, not after it", async () => {
    let land: (v: unknown) => void = () => {};
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      const ask = asked(url, init);
      if (!ask) {
        const { query, variables } = JSON.parse(init?.body as string);
        if (query.includes("planRevisions")) histories.push(variables.id);
        return Promise.resolve({ ok: true, json: async () => ({ data: { task: { planRevisions: 2 } } }) });
      }
      fetched.push(ask);
      return new Promise((resolve) => { land = resolve; });
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(histories).toEqual(["TASK-3"]);
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");

    await act(async () => { land(recordReply); for (let i = 0; i < 5; i++) await Promise.resolve(); });
    expect(dialog()?.textContent).toContain("revised 2×");
    expect(histories).toEqual(["TASK-3"]);
  });

  it("reads the task's machine rows when it opens holding none, and lists them under Activity", async () => {
    const asked: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (url !== "/graphql") return { ok: true, json: async () => ({ record }) };
      const { query, variables } = JSON.parse(init?.body as string);
      if (!query.includes("machineTasks")) return { ok: true, json: async () => ({ data: { task: { planRevisions: 0 } } }) };
      asked.push(variables.id);
      const row = { machine: "build", state: "red_proven", model: "opus", steps: 3, active: 50, trail: [{ state: "red_proven", event: "RED_PROVEN", at: 50, id: 1 }] };
      return { ok: true, json: async () => ({ data: { task: { machineTasks: [row] } } }) };
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(asked).toEqual(["TASK-3"]);
    expect(dialog()?.textContent).toContain("RED_PROVEN");
  });

  it("reads every row of a task whose view holds only some, adding a machine's later held moves to its read trail", async () => {
    const trail = (...steps: [string, number][]) => steps.map(([event, at]) => ({ state: event.toLowerCase(), event, at, id: at }));
    const row = (machine: string, steps: [string, number][]) => ({ machine, state: "x", model: "opus", steps: steps.length, trail: trail(...steps) });
    const machines = [{ ...row("deliver", [["PUSHED", 40]]), at: 40 }, { ...row("ci", [["CI_PASSED", 90]]), at: 90 }];
    const held = { ...hud, cards: [{ ...card("TASK-3"), machines }] } as unknown as HudState;
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={held} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} />));
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (url !== "/graphql") return { ok: true, json: async () => ({ record }) };
      if (!JSON.parse(init?.body as string).query.includes("machineTasks")) return { ok: true, json: async () => ({ data: { task: { planRevisions: 0 } } }) };
      const read = [{ ...row("deliver", [["COMMITTED", 30], ["PUSHED", 40]]), active: 40 }, { ...row("ci", [["CI_FAILED", 50]]), active: 50 }];
      return { ok: true, json: async () => ({ data: { task: { machineTasks: read } } }) };
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("COMMITTED");
    expect(dialog()?.textContent).toContain("CI_PASSED");
    expect(dialog()?.textContent).toContain("CI_FAILED");
  });

  it("draws the held record's notes at once when it is past the fresh window, then reads it again", async () => {
    // focus reads ahead without arming the pre-draw rest timer, which on a loaded runner would draw the modal before the click
    act(() => cardOf("TASK-1").focus());
    await settle();
    const fresh = vi.spyOn(RecordCache.prototype, "fresh").mockReturnValue(undefined);
    try {
      act(() => cardOf("TASK-1").click());
      expect(dialog()?.textContent).toContain("the full record's notes");
      // the second read starts after the modal's effect runs, however many ticks a loaded runner takes to get there
      await act(() => vi.waitFor(() => expect(fetched).toHaveLength(2)));
    } finally {
      fresh.mockRestore();
    }
  });

  it("reads the record while the pointer rests on the card, so the click draws the full record without another request", async () => {
    hover(cardOf("TASK-1"));
    await settle();
    expect(fetched).toEqual(["record TASK-1"]);

    act(() => cardOf("TASK-1").click());

    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    await settle();
    expect(fetched).toEqual(["record TASK-1"]);
  });

  it("draws a record the boot read ahead at once, with no second request", async () => {
    const boot = new RecordCache();
    boot.readAhead("TASK-1");
    await settle();
    fetched.length = 0;
    act(() => root.unmount());
    root = createRoot(host);
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} records={boot} />));

    act(() => cardOf("TASK-1").click());

    expect(dialog()?.textContent).toContain("the full record's notes");
    await settle();
    expect(fetched).toEqual([]);
  });

  it("marks the modal busy until a record no hover read ahead arrives", async () => {
    act(() => cardOf("TASK-2").click());

    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
    await settle();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(fetched).toEqual(["record TASK-2"]);
  });

  it("draws a record that landed after the modal rendered but before its effect ran, instead of staying busy for good", async () => {
    // the read ahead lands between the modal's render (which saw no record) and its effect (which sees one): a click or a
    // pre-draw under load puts a macrotask between the two
    const rendered = vi.mocked(TaskView).mock.calls.length;
    const fresh = vi.spyOn(RecordCache.prototype, "fresh").mockImplementation(() => ({
      at: Date.now(),
      read: Promise.resolve(record),
      get got() { return vi.mocked(TaskView).mock.calls.length > rendered ? record : undefined; },
    }));
    try {
      act(() => cardOf("TASK-2").click());
      await settle();

      expect(dialog()?.getAttribute("aria-busy")).toBe("false");
      expect(dialog()?.textContent).toContain("the full record's notes");
    } finally {
      fresh.mockRestore();
    }
  });

  it("shows the task's description once the opened drawer's read lands, with a placeholder until then", async () => {
    act(() => cardOf("TASK-2").click());

    expect(dialog()?.querySelector('.skel[aria-label="Description"]')).not.toBeNull();
    await settle();
    expect(dialog()?.querySelector('.skel[aria-label="Description"]')).toBeNull();
    expect(dialog()?.textContent).toContain("the full record's description");
  });

  it("shows a failed record read, with a retry that draws the record, instead of staying busy", async () => {
    vi.mocked(fetch).mockImplementationOnce(async (url, init) => { fetched.push(asked(String(url), init)!); throw new TypeError("network"); });
    act(() => cardOf("TASK-2").click());
    await settle();

    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.querySelector("[role=alert]")?.textContent).toContain("could not be read");
    expect(dialog()?.textContent).not.toContain("the full record's notes");

    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
    await settle();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-2", "record TASK-2"]);
  });

  it("reads the record again when the read ahead of the click failed, rather than showing that failure", async () => {
    vi.mocked(fetch).mockImplementationOnce(async (url, init) => { fetched.push(asked(String(url), init)!); throw new TypeError("network"); });
    hover(cardOf("TASK-1"));
    await rest();
    act(() => cardOf("TASK-1").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-1", "record TASK-1"]);
  });

  it("reads the record again when the read ahead fails after the modal was drawn ahead, rather than showing that failure", async () => {
    let fail: (e: unknown) => void = () => {};
    vi.mocked(fetch).mockImplementationOnce((url, init) => {
      fetched.push(asked(String(url), init)!);
      return new Promise((_, reject) => { fail = reject; });
    });
    hover(cardOf("TASK-1"));
    await rest();
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
    await act(async () => { fail(new TypeError("network")); });
    await settle();
    act(() => cardOf("TASK-1").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-1", "record TASK-1"]);
  });

  it("draws a rested card's modal hidden and inert, so the click shows that same dialog instead of building one", async () => {
    hover(cardOf("TASK-1"));
    await rest();

    const drawn = dialog();
    expect(drawn).not.toBeNull();
    expect(drawn?.closest("[inert]")).not.toBeNull();
    expect(drawn?.getAttribute("aria-busy")).toBe("false");
    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(dialog()).toBe(drawn);

    act(() => cardOf("TASK-1").click());

    expect(dialog()).toBe(drawn);
    expect(drawn?.closest("[inert]")).toBeNull();
    expect(drawn?.textContent).toContain("the full record's notes");
  });

  it("shows the modal drawn ahead without drawing its tree again, at the click or after it", async () => {
    hover(cardOf("TASK-1"));
    await rest();
    expect(dialog()).not.toBeNull();
    vi.mocked(TaskView).mockClear();

    act(() => cardOf("TASK-1").click());
    expect(TaskView).not.toHaveBeenCalled();
    await rest();
    expect(TaskView).not.toHaveBeenCalled();
    // the modal now covers the card, so the browser ends its hover: a board render that changes nothing the modal shows
    leave(cardOf("TASK-1"));
    expect(TaskView).not.toHaveBeenCalled();
  });

  it("draws a rested card's modal before its record lands, and fills it when the record lands after the click", async () => {
    let land: (v: unknown) => void = () => {};
    vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
      const ask = asked(url, init);
      if (!ask) return Promise.resolve({ ok: true, json: async () => ({ data: { task: { planRevisions: 0 } } }) });
      fetched.push(ask);
      return new Promise((resolve) => { land = resolve; });
    }));
    hover(cardOf("TASK-1"));
    await rest();

    const drawn = dialog();
    expect(drawn?.closest("[inert]")).not.toBeNull();
    expect(drawn?.getAttribute("aria-busy")).toBe("true");
    act(() => cardOf("TASK-1").click());
    expect(dialog()).toBe(drawn);

    await act(async () => { land(recordReply); for (let i = 0; i < 5; i++) await Promise.resolve(); });
    expect(drawn?.getAttribute("aria-busy")).toBe("false");
    expect(drawn?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-1"]);
  });

  it("draws no modal for a pointer that passes over a card without resting, and drops the hidden one when the pointer leaves", async () => {
    hover(cardOf("TASK-1"));
    leave(cardOf("TASK-1"));
    await rest();
    expect(dialog()).toBeNull();

    hover(cardOf("TASK-2"));
    await rest();
    expect(dialog()).not.toBeNull();
    leave(cardOf("TASK-2"));
    await settle();
    expect(dialog()).toBeNull();
  });

  it("leaves the board's cards undrawn as the modal opens and closes", async () => {
    // the clock's catch-up tick after mount redraws the board on its own; let it pass before counting
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    vi.mocked(startLane).mockClear();

    act(() => cardOf("TASK-1").click());
    await settle();
    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));

    expect(dialog()).toBeNull();
    const redrawn = vi.mocked(startLane).mock.calls.map(([t]) => t.id).filter((id) => id !== "TASK-1");
    expect(redrawn).toEqual([]);
  });

  describe("when the open task's status changes", () => {
    const rerender = (cards: KanbanTask[]) => {
      const moves = new MoveStore(async () => ({ ok: true }) as never);
      act(() => root.render(<Kanban hud={{ ...hud, cards } as HudState} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} />));
    };
    const remounted = (removed: Node[], first: Element | null) => removed.filter((n) => n === first || (n as Element).contains?.(first));
    const watchDialog = () => {
      const first = dialog();
      const removed: Node[] = [];
      const watch = new MutationObserver((records) => records.forEach((r) => r.removedNodes.forEach((n) => removed.push(n))));
      watch.observe(document.body, { childList: true, subtree: true });
      return { first, removed, stop: () => watch.disconnect() };
    };

    it("keeps the same dialog mounted when the task changes lane", async () => {
      act(() => cardOf("TASK-1").click());
      await settle();
      const { first, removed, stop } = watchDialog();

      rerender(hud.cards.map((t) => (t.id === "TASK-1" ? { ...t, lane: "review" } : t)));
      await settle();
      stop();

      expect(dialog()).toBe(first);
      expect(remounted(removed, first)).toEqual([]);
      expect(first?.textContent).toContain("review");
    });

    it("keeps the same dialog mounted while a live snapshot leaves the task out and returns it", async () => {
      act(() => cardOf("TASK-1").click());
      await settle();
      const { first, removed, stop } = watchDialog();

      rerender(hud.cards.filter((t) => t.id !== "TASK-1"));
      rerender(hud.cards.map((t) => (t.id === "TASK-1" ? { ...t, lane: "review" } : t)));
      await settle();
      stop();

      expect(dialog()).toBe(first);
      expect(remounted(removed, first)).toEqual([]);
      expect(first?.textContent).toContain("review");
    });

    it("keeps the same dialog mounted when the record of the task a snapshot left out answers before it returns", async () => {
      act(() => cardOf("TASK-1").click());
      await settle();
      const { first, removed, stop } = watchDialog();

      rerender(hud.cards.filter((t) => t.id !== "TASK-1"));
      await settle();
      expect(dialog()).toBe(first);
      rerender(hud.cards);
      await settle();
      stop();

      expect(dialog()).toBe(first);
      expect(remounted(removed, first)).toEqual([]);
    });
  });
});
