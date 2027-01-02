// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore, fetchStanding } from "./move";
import { StartStore, startLane } from "./start";
import { loadTaskDialog } from "./taskDialog";
import { TaskView } from "./TaskView";
import { DETAIL_TIMEOUT_MS, DetailCache, READ_AHEAD_MS, type TaskRecord } from "./taskViewModel";
import { card } from "../../tests/cards";
import { sendThrough } from "../../shared/timings";
import { detailOf as flatDetail, wholeOf, noRelations } from "../../tests/taskViewFixtures";
import { spelled } from "../../tests/spelled";

// every card asks startLane while it draws, so its calls count the cards a render drew
vi.mock("./start", async (actual) => {
  const start = await actual<typeof import("./start")>();
  return { ...start, startLane: vi.fn(start.startLane) };
});

// every modal body drawn calls TaskView, so its calls count the times the modal's tree was drawn
// the comments read beside the record is TaskView.activity.test.tsx's
vi.mock("./taskViewModel", async (actual) => ({
  ...(await actual<typeof import("./taskViewModel")>()),
  openComments: async () => [],
  fetchComments: async () => [],
}));
vi.mock("./TaskView", async (actual) => {
  const view = await actual<typeof import("./TaskView")>();
  return { ...view, TaskView: vi.fn(view.TaskView) };
});

const hud = {
  cards: [card("TASK-1"), card("TASK-2"), card("TASK-3")],
  names: {},
  roles: LIFECYCLE_ROLES,
} as unknown as HudState;
const record: TaskRecord = {
  title: "title TASK-1",
  priority: "High",
  labels: [],
  milestone: "",
  description: "the full record's description",
  plan: "1. Write the test",
  notes: "the full record's notes",
  acceptanceCriteria: [],
  session: "",
};

let host: HTMLDivElement, root: Root, fetched: string[];
const cardOf = (id: string) => host.querySelector<HTMLElement>(`#cols .card[data-id="${id}"]`)!;
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const settle = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await Promise.resolve();
  });
const hover = (el: HTMLElement) => act(() => void el.dispatchEvent(new MouseEvent("pointerover", { bubbles: true })));

/** A Task's Detail as the page holds it. */
const detailOf = (over: object = {}) => flatDetail(record, { planRevisions: 2, ...over });

/** The task's rows as its record read answers them: each machine's row with its whole trail. */
const ROWS = [
  {
    machine: "build",
    key: "TASK-1",
    taskId: "0190-uuid",
    state: "red_proven",
    steps: 3,
    activeOn: 50,
    trail: [{ state: "red_proven", event: "RED_PROVEN", occurredOn: 50, id: "1" }],
  },
];

/** What a request asks for: `record TASK-N` or `spend TASK-N` for a task's read, else its URL. */
const asked = (url: string): string => {
  const [, id] = /^\/api\/v1\/tasks\/([^/?]+)\/record$/.exec(url) ?? [];
  if (id) return `record ${id}`;
  return url.startsWith(SPEND) ? `spend ${url.slice(SPEND.length)}` : url;
};
const SPEND = "/api/v1/spend?view=FULL&filter=taskId%3D";
/** Stubs fetch with `read`, the open task's read of what it holds answered with none, so `read` sees the other requests alone. */
const stubReads = (read: (url: string) => unknown) =>
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => (url.startsWith("/api/v1/taskRelations?") ? reply(noRelations()) : read(url))),
  );
const spent = (wte: number) => ({
  sessions: 1,
  wte,
  normWte: null,
  normRatio: null,
  phases: [
    {
      phase: "implement",
      steps: 1,
      compactions: 0,
      models: [],
      backgroundModels: [],
      wte,
      overcounted: false,
      noNormReason: "no kind or size",
    },
  ],
});
const reply = (body: object) => ({ ok: true, status: 200, json: async () => spelled(body) });
const whole = (over: object = {}, detail: object = {}) => wholeOf(detailOf(detail), { rows: ROWS, ...over });
const recordReply = reply(whole());

beforeAll(async () => void (await loadTaskDialog()));
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  fetched = [];
  stubReads(async (url) => {
    fetched.push(asked(url));
    return recordReply;
  });
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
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
      />,
    ),
  );
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("opening a task's modal", () => {
  it("draws the record from the task's own fields, its moves from the read's members and its spend from its own read, never from record, moves, spend or lanePath of the task", async () => {
    const move = (allowed: boolean) => ({
      to: "review",
      allowed,
      reason: allowed ? "" : "refused",
      skill: "",
      writers: [],
      warnings: [],
      actors: [],
    });
    const held = whole(
      { moves: [move(true)] },
      {
        record: { ...record, description: "the old record's description", notes: "the old record's notes" },
        moves: [move(false)],
        spend: [spent(777_000)],
        lanePath: [{ at: 1, from: "nowhere", to: "elsewhere", by: "nobody" }],
      },
    );
    // the moves name the lanes of the cards above, which the test's page state spells itself
    stubReads(async (url: string) =>
      url.startsWith(SPEND)
        ? reply({ spend: [spent(900)] })
        : { ...reply(held), json: async () => ({ ...spelled(held), moves: [move(true)] }) },
    );
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("the full record's description");
    expect(dialog()?.textContent).not.toContain("the old record's");
    expect(dialog()?.textContent).toContain("900 WTE");
    expect(dialog()?.textContent).not.toContain("777K");
    expect(dialog()?.querySelector(".mvmenu [role=menuitem]")?.className).toBe("ok");
    expect(dialog()?.textContent).not.toContain("elsewhere");
  });

  it("says the spend is unavailable when the list holds no record of the task", async () => {
    stubReads(async (url) => (url.startsWith(SPEND) ? reply({ spend: [] }) : recordReply));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("Spend unavailable");
  });

  it("sends the record and spend reads together, none for rows, moves, milestone, docs or actor faults, and draws the record while spend is still out", async () => {
    const urls: string[] = [];
    let answer!: (spend: ReturnType<typeof reply>) => void;
    const spending = new Promise<ReturnType<typeof reply>>((done) => (answer = done));
    stubReads(async (url) => {
      urls.push(url);
      if (url.startsWith(SPEND)) return spending;
      return reply(
        wholeOf(flatDetail({ ...record, milestone: "m-1", documentation: ["doc-2"] }, { planRevisions: 2 }), {
          rows: ROWS,
          milestone: { title: "The milestone", description: "", specs: ["doc-1 — spec"] },
          docs: [
            { key: "doc-1", title: "The spec", type: "specification" },
            { key: "doc-2", title: "A report", type: "postmortem" },
          ],
          faults: [{ reason: "the host answered 502", startedOn: "2026-12-26T16:00:00Z" }],
        }),
      );
    });
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(urls).toEqual(["/api/v1/tasks/TASK-3/record", `${SPEND}TASK-3`]);
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    for (const text of [
      "revised 2×",
      "RED_PROVEN",
      "The milestone",
      "The spec",
      "A report",
      "the host answered 502",
      "Reading spend…",
    ])
      expect(dialog()?.textContent).toContain(text);

    answer(reply({ spend: [spent(900)] }));
    await settle();
    expect(dialog()?.textContent).toContain("900 WTE");
  });

  it("reads no task's record on a page load, a hover, a focus or a press, only once the click opens its modal", async () => {
    const urls: string[] = [];
    stubReads(async (url) => {
      urls.push(url);
      return recordReply;
    });
    const taskReads = () => urls.filter((url) => /^\/api\/v1\/(tasks\/|spend)/.test(url));
    const moves = new MoveStore(async () => ({ ok: true }) as never, undefined, fetchStanding);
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
    const el = cardOf("TASK-1");
    hover(el);
    act(() => el.focus());
    act(() => void el.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true })));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 120));
    });
    expect(taskReads()).toEqual([]);

    act(() => el.click());
    await settle();
    expect(taskReads().map(asked)).toEqual(["record TASK-1", "spend TASK-1"]);
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
  });

  const close = () => act(() => void dialog()!.querySelector<HTMLElement>('[aria-label="Close"]')!.click());

  it("draws nothing an earlier open read when a card is opened again, only what the new click reads", async () => {
    act(() => cardOf("TASK-3").click());
    await settle();
    close();
    stubReads(() => new Promise(() => {}));

    act(() => cardOf("TASK-3").click());

    expect(dialog()?.textContent).not.toContain("the full record's notes");
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
  });

  it("sends the record and spend reads on the click itself, before the modal draws", () => {
    const drawn: boolean[] = [];
    stubReads(async () => {
      drawn.push(dialog() !== null);
      return new Promise(() => {});
    });

    act(() => cardOf("TASK-3").click());

    expect(drawn).toEqual([false, false]);
  });

  it("reads every row of a task whose view holds only some, adding a machine's later held moves to its read trail", async () => {
    const trail = (...steps: [string, number][]) =>
      steps.map(([event, at]) => ({ state: event.toLowerCase(), event, at, id: at }));
    const row = (machine: string, steps: [string, number][]) => ({
      machine,
      state: "x",
      model: "opus",
      steps: steps.length,
      trail: trail(...steps),
    });
    const machines = [
      { ...row("deliver", [["PUSHED", 40]]), at: 40 },
      { ...row("ci", [["CI_PASSED", 90]]), at: 90 },
    ];
    const tree = { states: [], subs: {}, children: {}, steps: ["drafting"] }; // a step machine, which the page draws nowhere
    const held = { ...hud, tree, cards: [{ ...card("TASK-3"), machines }] } as unknown as HudState;
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() =>
      root.render(
        <Kanban
          hud={held}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
        />,
      ),
    );
    // the record read's own shape of the same rows
    const read = (machine: string, steps: [string, number][]) => ({
      ...row(machine, steps),
      key: "TASK-3",
      activeOn: steps.at(-1)![1],
      trail: trail(...steps).map(({ at, ...step }) => ({ ...step, occurredOn: at })),
    });
    const rows = [
      read("deliver", [
        ["COMMITTED", 30],
        ["PUSHED", 40],
      ]),
      read("ci", [["CI_FAILED", 50]]),
      read("drafting", [["DRAFTED", 45]]),
    ];
    stubReads(async () => reply(whole({ rows })));
    act(() => cardOf("TASK-3").click());
    await settle();

    expect(dialog()?.textContent).toContain("COMMITTED");
    expect(dialog()?.textContent).toContain("CI_PASSED");
    expect(dialog()?.textContent).toContain("CI_FAILED");
    expect(dialog()?.textContent).not.toMatch(/drafting|DRAFTED/);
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
          records={boot}
        />,
      ),
    );
    now = READ_AHEAD_MS;

    act(() => cardOf("TASK-1").click());

    expect(dialog()?.textContent).toContain("the full record's notes");
    await settle();
    expect(fetched).toEqual(["record TASK-1", "spend TASK-1"]);
  });

  it("draws a record the boot read ahead at once, with no second request", async () => {
    const boot = new DetailCache();
    boot.readAhead("TASK-1");
    await settle();
    fetched.length = 0;
    act(() => root.unmount());
    root = createRoot(host);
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
          records={boot}
        />,
      ),
    );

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
    expect(fetched).toEqual(["record TASK-2", "spend TASK-2"]);
  });

  it("draws a record that landed after the modal rendered but before its effect ran, instead of staying busy for good", async () => {
    // the read ahead lands between the modal's render (which saw no record) and its effect (which sees one): a click or a
    // pre-draw under load puts a macrotask between the two
    const rendered = vi.mocked(TaskView).mock.calls.length;
    const fresh = vi.spyOn(DetailCache.prototype, "fresh").mockImplementation(() => ({
      at: Date.now(),
      read: Promise.resolve(whole() as never),
      spend: Promise.resolve(null),
      get got() {
        return (vi.mocked(TaskView).mock.calls.length > rendered ? whole() : undefined) as never;
      },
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
    vi.mocked(fetch).mockImplementationOnce(async (url) => {
      fetched.push(asked(String(url)));
      throw new TypeError("network");
    });
    act(() => cardOf("TASK-2").click());
    await settle();

    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.querySelector("[role=alert]")?.textContent).toBe(
      "The server could not be reached. Reload the page. Retry",
    );
    expect(dialog()?.textContent).not.toContain("the full record's notes");

    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
    await settle();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-2", "spend TASK-2", "record TASK-2", "spend TASK-2"]);
  });

  it("shows the retry when the re-read of a task that changed lane fails, and judges its menu once it reads", async () => {
    let down = false;
    const judged = { to: "review", allowed: true, reason: "", skill: "", writers: [], warnings: [], actors: [] };
    stubReads(async () => {
      if (down) throw new TypeError("network");
      return { ...reply({}), json: async () => ({ ...spelled(whole()), moves: [judged] }) };
    });
    act(() => cardOf("TASK-3").click());
    await settle();

    down = true;
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    const moved = {
      ...hud,
      cards: hud.cards.map((t) => (t.id === "TASK-3" ? { ...t, lane: "in_progress" } : t)),
    } as HudState;
    act(() =>
      root.render(
        <Kanban
          hud={moved}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
        />,
      ),
    );
    await settle();
    expect(dialog()?.querySelector("[role=alert]")?.textContent).toContain("could not be reached");
    expect(dialog()?.textContent).toContain("the full record's notes");

    down = false;
    act(() => dialog()!.querySelector<HTMLButtonElement>("[role=alert] button")!.click());
    expect(dialog()?.getAttribute("aria-busy")).toBe("true");
    await settle();
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.querySelector(".mvmenu [role=menuitem]")?.className).toBe("ok");
  });

  it("keeps what it drew, saying nothing, when a re-read in the same lane fails", async () => {
    act(() => cardOf("TASK-3").click());
    await settle();

    stubReads(async () => {
      throw new TypeError("network");
    });
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    const roles = { ...LIFECYCLE_ROLES, waiting: "another" };
    act(() =>
      root.render(
        <Kanban
          hud={{ ...hud, roles } as HudState}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
        />,
      ),
    );
    await settle();

    expect(fetch).toHaveBeenCalled();
    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.textContent).toContain("RED_PROVEN");
  });

  it("reads the record again when the read ahead of the click failed, rather than showing that failure", async () => {
    vi.mocked(fetch).mockImplementationOnce(async (url) => {
      fetched.push(asked(String(url)));
      throw new TypeError("network");
    });
    const boot = new DetailCache();
    boot.readAhead("TASK-1");
    await settle();
    act(() => root.unmount());
    root = createRoot(host);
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
          records={boot}
        />,
      ),
    );
    act(() => cardOf("TASK-1").click());
    await settle();

    expect(dialog()?.querySelector("[role=alert]")).toBeNull();
    expect(dialog()?.getAttribute("aria-busy")).toBe("false");
    expect(dialog()?.textContent).toContain("the full record's notes");
    expect(fetched).toEqual(["record TASK-1", "spend TASK-1", "record TASK-1"]);
  });

  it("leaves the board's cards undrawn as the modal opens and closes", async () => {
    // the clock's catch-up tick after mount redraws the board on its own; let it pass before counting
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
    vi.mocked(startLane).mockClear();

    act(() => cardOf("TASK-1").click());
    await settle();
    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));

    expect(dialog()).toBeNull();
    const redrawn = vi
      .mocked(startLane)
      .mock.calls.map(([t]) => t.id)
      .filter((id) => id !== "TASK-1");
    expect(redrawn).toEqual([]);
  });

  describe("when the open task's status changes", () => {
    const rerender = (cards: KanbanTask[]) => {
      const moves = new MoveStore(async () => ({ ok: true }) as never);
      act(() =>
        root.render(
          <Kanban
            hud={{ ...hud, cards } as HudState}
            moves={moves}
            starts={new StartStore((async () => ({})) as never, moves)}
            compact={false}
            starMap={() => {}}
            searchSlot={null}
            outlineSlot={null}
          />,
        ),
      );
    };
    const remounted = (removed: Node[], first: Element | null) =>
      removed.filter((n) => n === first || (n as Element).contains?.(first));
    const watchDialog = () => {
      const first = dialog();
      const removed: Node[] = [];
      const watch = new MutationObserver((records) =>
        records.forEach((r) => r.removedNodes.forEach((n) => removed.push(n))),
      );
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
      stubReads(async () => reply(whole({}, { state, startCriteria })));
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
    const moves = new MoveStore(async () => ({ ok: true }) as never),
      starts = new StartStore((async () => ({})) as never, moves);
    const opening = { id: "TASK-9" };
    const draw = (cards: HudState["cards"]) =>
      act(() =>
        root.render(
          <Kanban
            hud={{ ...hud, cards }}
            opening={opening}
            moves={moves}
            starts={starts}
            compact={false}
            starMap={() => {}}
            searchSlot={null}
            outlineSlot={null}
          />,
        ),
      );

    draw(hud.cards);
    await settle();
    expect(dialog()).toBeNull();
    draw([...hud.cards, card("TASK-9")]);
    await settle();
    await act(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

    expect(dialog()).not.toBeNull();
    expect(sent).toEqual([]);
  });

  const UNREACHED = "The server could not be reached. Reload the page. Retry";
  const alert = () => dialog()!.querySelector("[role=alert]")?.textContent;

  it.each([
    ["an error", async () => Response.json({}, { status: 500 })],
    ["a body that is not JSON", async () => new Response("<html>")],
  ])("says a record read answered with %s could not be read, with its Retry", async (_name, answer) => {
    vi.mocked(fetch).mockImplementationOnce(answer);

    act(() => cardOf("TASK-3").click());
    await act(() => new Promise((done) => setTimeout(done)));

    expect(alert()).toBe("The full record could not be read. Retry");
  });

  it("says the server could not be reached when the record read times out", async () => {
    vi.useFakeTimers();
    vi.mocked(fetch).mockImplementationOnce(
      (_url, init) =>
        new Promise((_, reject) => init!.signal!.addEventListener("abort", () => reject(new Error("aborted")))),
    );

    act(() => cardOf("TASK-3").click());
    await act(() => vi.advanceTimersByTimeAsync(DETAIL_TIMEOUT_MS));
    vi.useRealTimers();

    expect(alert()).toBe(UNREACHED);
  });

  it("is not reported for an open whose read failed, since the retry also counts the reader's wait", async () => {
    vi.stubGlobal("__boot", { faroUrl: "/faro" });
    const sent: string[] = [];
    sendThrough((name) => sent.push(name));
    vi.mocked(fetch).mockImplementationOnce(async () => {
      throw new TypeError("network");
    });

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
