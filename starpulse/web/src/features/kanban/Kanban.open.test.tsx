// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore, fetchStanding } from "./move";
import { StartStore, startLane } from "./start";
import { TaskView } from "./TaskView";
import { DetailCache, READ_AHEAD_MS, type TaskRecord } from "./taskViewModel";
import { card } from "../../tests/cards";
import { sendThrough } from "../../shared/timings";
import { detailOf as flatDetail } from "../../tests/taskViewFixtures";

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

const hud = { cards: [card("TASK-1"), card("TASK-2"), card("TASK-3")], names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
const record: TaskRecord = {
  title: "title TASK-1", priority: "High", labels: [], milestone: "", dependencies: [], description: "the full record's description", plan: "1. Write the test", notes: "the full record's notes",
  acceptanceCriteria: [], definitionOfDone: [], session: "",
};

let host: HTMLDivElement, root: Root, fetched: string[];
const cardOf = (id: string) => host.querySelector<HTMLElement>(`#cols .card[data-id="${id}"]`)!;
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); });
const hover = (el: HTMLElement) => act(() => void el.dispatchEvent(new MouseEvent("pointerover", { bubbles: true })));

/** A Task's Detail as GET /api/tasks/{id} answers it. */
const detailOf = (over: object = {}) => flatDetail(record, { planRevisions: 2, ...over });

const TRACE = /^\/api\/tasks\/[^/]+\/rows$/;
/** The task's moves and spend reads, each answering no item. */
const OWN = /^\/api\/tasks\/[^/]+\/(moves|spend)$/;
const nothing = { ok: true, status: 200, json: async () => ({ items: [] }) };
/** The task's rows as GET /api/tasks/{id}/rows answers them: each machine's row with its whole trail. */
const traceOf = (rows: object[] = [{ machine: "build", state: "red_proven", model: "opus", steps: 3, active: 50, trail: [{ state: "red_proven", event: "RED_PROVEN", at: 50, id: "1" }] }]) => ({ ok: true, status: 200, json: async () => ({ position: 1, items: rows }) });

/** What a request asks for: `record TASK-N` for a task's Detail, else its URL. */
const asked = (url: string): string => {
  const id = /^\/api\/tasks\/([^/?]+)$/.exec(url)?.[1];
  return id ? `record ${id}` : url;
};
const recordReply = { ok: true, status: 200, json: async () => detailOf() };

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  fetched = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (TRACE.test(url)) return traceOf();
    if (OWN.test(url)) return nothing;
    fetched.push(asked(url));
    return recordReply;
  }));
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("opening a task's modal", () => {
  it("draws the record from the Detail's own fields, and moves and spend from their own reads, never from record, moves, spend or lanePath of the Detail body", async () => {
    const move = (allowed: boolean) => ({ to: "review", allowed, reason: allowed ? "" : "refused", skill: "", writers: [], warnings: [], actors: [] });
    const spend = (wte: number) => ({ task: "TASK-3", phase: "implement", steps: 1, compactions: 0, models: [], background_models: [], wte, task_wte: wte, norm_wte: null, above_norm: false, overcounted: false, no_norm_reason: "no kind or size" });
    const reply = (body: object) => ({ ok: true, status: 200, json: async () => body });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/moves")) return reply({ items: [move(true)] });
      if (url.endsWith("/spend")) return reply({ items: [spend(900)] });
      return TRACE.test(url) ? traceOf() : reply(detailOf({
        record: { ...record, description: "the old record's description", notes: "the old record's notes" },
        moves: [move(false)], spend: [spend(777_000)], lanePath: [{ at: 1, from: "nowhere", to: "elsewhere", by: "nobody" }],
      }));
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("the full record's description");
    expect(dialog()?.textContent).not.toContain("the old record's");
    expect(dialog()?.textContent).toContain("900 WTE");
    expect(dialog()?.textContent).not.toContain("777K");
    expect(dialog()?.querySelector(".mvmenu [role=menuitem]")?.className).toBe("ok");
    expect(dialog()?.textContent).not.toContain("elsewhere");
  });

  it("reads the task's Detail once, over GET /api/tasks/{id}, and draws every section from it with no /graphql request", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      if (OWN.test(url)) return nothing;
      return TRACE.test(url) ? traceOf() : { ok: true, status: 200, json: async () => detailOf() };
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(urls).toEqual(["/api/tasks/TASK-3", "/api/tasks/TASK-3/rows", "/api/tasks/TASK-3/moves", "/api/tasks/TASK-3/spend"]);
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.textContent).toContain("revised 2×");
    expect(dialog()?.textContent).toContain("RED_PROVEN");
  });

  it("sends the rows, moves and spend reads only once the Detail has answered, so none of them holds back the record", async () => {
    const urls: string[] = [];
    let answer: (reply: object) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      if (OWN.test(url)) return nothing;
      return TRACE.test(url) ? traceOf() : new Promise((r) => { answer = r; });
    }));
    act(() => cardOf("TASK-3").click());
    await settle();
    expect(urls).toEqual(["/api/tasks/TASK-3"]);

    answer(recordReply);
    await settle();
    expect(urls).toEqual(["/api/tasks/TASK-3", "/api/tasks/TASK-3/rows", "/api/tasks/TASK-3/moves", "/api/tasks/TASK-3/spend"]);
  });

  it("reads no task's detail, rows, moves or spend on a page load, a hover, a focus or a press, only once the click opens its modal", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      if (OWN.test(url)) return nothing;
      return TRACE.test(url) ? traceOf() : recordReply;
    }));
    const taskReads = () => urls.filter((url) => url.startsWith("/api/tasks/"));
    const moves = new MoveStore(async () => ({ ok: true }) as never, undefined, fetchStanding);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />));
    const el = cardOf("TASK-1");
    hover(el);
    act(() => el.focus());
    act(() => void el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })));
    await act(async () => { await new Promise((r) => setTimeout(r, 120)); });
    expect(taskReads()).toEqual([]);

    act(() => el.click());
    await settle();
    expect(taskReads().map(asked)).toEqual(["record TASK-1", "/api/tasks/TASK-1/rows", "/api/tasks/TASK-1/moves", "/api/tasks/TASK-1/spend"]);
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
  });

  const close = () => act(() => void dialog()!.querySelector<HTMLElement>('[aria-label="Close"]')!.click());

  it("draws nothing an earlier open read when a card is opened again, only what the new click reads", async () => {
    act(() => cardOf("TASK-3").click());
    await settle();
    close();
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));

    act(() => cardOf("TASK-3").click());

    expect(dialog()?.textContent).not.toContain("the full record's notes");
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
  });

  it("sends one milestone read for a modal that opens on a record already read ahead", async () => {
    const milestones: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/milestones/")) milestones.push(url);
      if (TRACE.test(url)) return traceOf();
      if (OWN.test(url)) return nothing;
      return { ok: true, status: 200, json: async () => (url === "/api/tasks/TASK-1" ? flatDetail({ ...record, milestone: "m-1" }, {}) : { items: [], id: "m-1", title: "M", description: "", specs: [] }) };
    }));
    const boot = new DetailCache();
    boot.readAhead("TASK-1");
    await settle();
    act(() => root.unmount());
    root = createRoot(host);
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} records={boot} />));

    act(() => cardOf("TASK-1").click());
    await settle();

    expect(milestones).toEqual(["/api/milestones/m-1"]);
  });

  it("sends the Detail read on the click itself, before the modal draws", () => {
    const drawn: boolean[] = [];
    vi.stubGlobal("fetch", vi.fn(async () => {
      drawn.push(dialog() !== null);
      return new Promise(() => {});
    }));

    act(() => cardOf("TASK-3").click());

    expect(drawn).toEqual([false]);
  });

  it("sends the milestone read as the Detail answers, before the record draws, so Docs do not wait a render behind", async () => {
    const drawn: boolean[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.startsWith("/api/milestones/")) drawn.push(dialog()!.textContent!.includes("the full record's notes"));
      if (TRACE.test(url)) return traceOf();
      if (OWN.test(url)) return nothing;
      return { ok: true, status: 200, json: async () => (url === "/api/tasks/TASK-3" ? flatDetail({ ...record, milestone: "m-1" }, {}) : { items: [], id: "m-1", title: "M", description: "", specs: [] }) };
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(drawn).toEqual([false]);
  });

  it("stays busy until the rows, moves, spend and Docs reads have each answered, and no section is left to fill", async () => {
    const waiting = new Map<string, () => void>();
    vi.stubGlobal("fetch", vi.fn((url: string) => {
      if (url === "/api/tasks/TASK-3") return Promise.resolve({ ok: true, status: 200, json: async () => flatDetail({ ...record, milestone: "m-1" }, {}) });
      const reply = TRACE.test(url) ? traceOf() : OWN.test(url) ? nothing : { ok: true, status: 200, json: async () => (url.startsWith("/api/docs") ? { items: [] } : { id: "m-1", title: "M", description: "", specs: ["doc-1 — spec"] }) };
      return new Promise((resolve) => waiting.set(url.split("?")[0], () => resolve(reply)));
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    for (const url of ["/api/tasks/TASK-3/rows", "/api/tasks/TASK-3/moves", "/api/tasks/TASK-3/spend", "/api/milestones/m-1", "/api/docs"]) {
      expect(dialog()?.getAttribute("aria-busy"), url).toBe("true");
      waiting.get(url)!();
      await settle();
    }
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
  });

  it("reads every row of a task whose view holds only some, adding a machine's later held moves to its read trail", async () => {
    const trail = (...steps: [string, number][]) => steps.map(([event, at]) => ({ state: event.toLowerCase(), event, at, id: at }));
    const row = (machine: string, steps: [string, number][]) => ({ machine, state: "x", model: "opus", steps: steps.length, trail: trail(...steps) });
    const machines = [{ ...row("deliver", [["PUSHED", 40]]), at: 40 }, { ...row("ci", [["CI_PASSED", 90]]), at: 90 }];
    const held = { ...hud, cards: [{ ...card("TASK-3"), machines }] } as unknown as HudState;
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={held} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />));
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const read = [{ ...row("deliver", [["COMMITTED", 30], ["PUSHED", 40]]), active: 40 }, { ...row("ci", [["CI_FAILED", 50]]), active: 50 }];
      if (TRACE.test(url)) return traceOf(read);
      return OWN.test(url) ? nothing : recordReply;
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("COMMITTED");
    expect(dialog()?.textContent).toContain("CI_PASSED");
    expect(dialog()?.textContent).toContain("CI_FAILED");
  });

  it("draws the held record's notes at once when it is past the fresh window, then reads it again", async () => {
    let now = 0;
    const boot = new DetailCache(undefined, () => now);
    boot.readAhead("TASK-1");
    await settle();
    fetched.length = 0;
    act(() => root.unmount());
    root = createRoot(host);
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} records={boot} />));
    now = READ_AHEAD_MS;

    act(() => cardOf("TASK-1").click());

    expect(dialog()?.textContent).toContain("the full record's notes");
    await settle();
    expect(fetched).toEqual(["record TASK-1"]);
  });

  it("draws a record the boot read ahead at once, with no second request", async () => {
    const boot = new DetailCache();
    boot.readAhead("TASK-1");
    await settle();
    fetched.length = 0;
    act(() => root.unmount());
    root = createRoot(host);
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} records={boot} />));

    act(() => cardOf("TASK-1").click());

    expect(dialog()?.textContent).toContain("the full record's notes");
    await settle();
    expect(fetched).toEqual([]);
  });

  it("marks the modal busy until a record no read ahead arrives", async () => {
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
    const fresh = vi.spyOn(DetailCache.prototype, "fresh").mockImplementation(() => ({
      at: Date.now(),
      read: Promise.resolve(detailOf()),
      get got() { return vi.mocked(TaskView).mock.calls.length > rendered ? detailOf() : undefined; },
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
    vi.mocked(fetch).mockImplementationOnce(async (url) => { fetched.push(asked(String(url))); throw new TypeError("network"); });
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

  it("shows a failed rows read with the same retry, which draws the rows, rather than an activity list that reads as empty", async () => {
    let down = true;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (OWN.test(url)) return nothing;
      if (!TRACE.test(url)) return recordReply;
      if (down) throw new TypeError("network");
      return traceOf();
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")?.textContent).toContain("could not be read");

    down = false;
    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    await settle();
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.textContent).toContain("RED_PROVEN");
  });

  it("shows a failed moves read with the same retry, which judges the menu, rather than offering unjudged columns in silence", async () => {
    let down = true;
    const judged = { to: "review", allowed: true, reason: "", skill: "", writers: [], warnings: [], actors: [] };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.endsWith("/moves")) {
        if (down) throw new TypeError("network");
        return { ok: true, status: 200, json: async () => ({ items: [judged] }) };
      }
      if (OWN.test(url)) return nothing;
      return TRACE.test(url) ? traceOf() : recordReply;
    }));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")?.textContent).toContain("could not be read");

    down = false;
    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    await settle();
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.querySelector(".mvmenu [role=menuitem]")?.className).toBe("ok");
  });

  it("reads the record again when the read ahead of the click failed, rather than showing that failure", async () => {
    vi.mocked(fetch).mockImplementationOnce(async (url) => { fetched.push(asked(String(url))); throw new TypeError("network"); });
    const boot = new DetailCache();
    boot.readAhead("TASK-1");
    await settle();
    act(() => root.unmount());
    root = createRoot(host);
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} records={boot} />));
    act(() => cardOf("TASK-1").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-1", "record TASK-1"]);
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
      act(() => root.render(<Kanban hud={{ ...hud, cards } as HudState} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />));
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

    it("drops a wait criterion once the task leaves Waiting", async () => {
      let state = String(LIFECYCLE_ROLES.waiting);
      const startCriteria = [{ id: "rows", kind: "event", subject: "task.done.TASK-2", met: false }];
      vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        if (TRACE.test(url)) return traceOf();
        if (OWN.test(url)) return nothing;
        return { ...recordReply, json: async () => detailOf({ state, startCriteria }) };
      }));
      rerender(hud.cards.map((t) => (t.id === "TASK-1" ? { ...t, lane: state } : t)));
      act(() => cardOf("TASK-1").click());
      await settle();
      expect(dialog()?.textContent).toContain("Start Criteria");

      state = "review";
      rerender(hud.cards.map((t) => (t.id === "TASK-1" ? { ...t, lane: state } : t)));
      await settle();

      expect(dialog()?.textContent).not.toContain("Start Criteria");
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

describe("a task modal's timing", () => {
  it("is not reported for an open that drew no modal, however late its card arrives", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    const moves = new MoveStore(async () => ({ ok: true }) as never), starts = new StartStore((async () => ({})) as never, moves);
    const opening = { id: "TASK-9" };
    const draw = (cards: HudState["cards"]) => act(() => root.render(<Kanban hud={{ ...hud, cards }} opening={opening} moves={moves} starts={starts} compact={false} starMap={() => {}} searchSlot={null} outlineSlot={null} />));

    draw(hud.cards);
    await settle();
    expect(dialog()).toBeNull();
    draw([...hud.cards, card("TASK-9")]);
    await settle();
    await act(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

    expect(dialog()).not.toBeNull();
    expect(sent).toEqual([]);
  });

  it("is not reported for an open whose read failed, since the retry also counts the reader's wait", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    vi.mocked(fetch).mockImplementationOnce(async () => { throw new TypeError("network"); });

    act(() => cardOf("TASK-3").click());
    await settle();
    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    await settle();
    await act(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(sent).toEqual([]);
  });

  it("is reported once per open, after the modal holds its full record", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: { name: string; busy: string | null | undefined }[] = [];
    sendThrough((name) => sent.push({ name, busy: dialog()?.getAttribute("aria-busy") }));

    act(() => cardOf("TASK-3").click());
    await settle();

    await vi.waitFor(() => expect(sent).toEqual([{ name: "task_modal", busy: "false" }]));
  });
});
