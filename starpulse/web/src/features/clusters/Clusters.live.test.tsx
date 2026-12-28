// @vitest-environment jsdom
// The Clusters view draws what the page derives from `GET /api/v1/tasks` and follows the Tasks stream: a link or open-state change is derived again and
// the chart animates to it, a lane change recolours in place, and no change that names a held milestone reads anything.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountAsync } from "../../tests/mount";
import { Clusters } from "./Clusters";
import { boardTasks, listed, relationsPage, tasksPage, waitsOn } from "./fixtures";
import { sseBody } from "../../tests/sseBody";
import { v1Change, v1Milestones } from "../../tests/v1Answers";
import type { ClusterTask } from "./foldClusters";
import { spelled } from "../../tests/spelled";
import { lower } from "../../shared/upper";

const LIST = "/api/v1/tasks?pageSize=250&filter=ended%3Dfalse";
const STREAM = (from: number) => `/api/v1/tasks?from=${from}&filter=ended%3Dfalse`;
const RELATIONS = "/api/v1/taskRelations?pageSize=1000&filter=done%3Dfalse";
const MILESTONES = "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse";
const BY_NAME = "/api/v1/milestones?pageSize=250&filter=id";
const roles = (s: string) =>
  ({ ready: "ready", working: "working", waiting: "waiting", review: "review", attention: "attention" })[lower(s)];
const closed = ["done"];

let host: HTMLElement, slot: HTMLElement;
const q = (sel: string) => host.querySelector<SVGElement | HTMLElement>(sel);
const qa = (sel: string) => [...host.querySelectorAll<SVGElement | HTMLElement>(sel)];
const star = (id: string) => q(`#cl .star[data-id="${id}"]`);
const role = (id: string) => star(id)!.querySelector(".dot")!.getAttribute("data-role");
const outline = (id: string) => star(id)!.querySelector(".cell")!.getAttribute("d");
const outlines = () => qa("#cl .cell").map((c) => c.getAttribute("d"));
const crumb = () => q("#cl-crumb")!.textContent;
const click = (el: Element) => act(() => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
const rows = () => [...slot.querySelectorAll<HTMLElement>(".lb-row .id")].map((r) => r.textContent);

type Card = Partial<ClusterTask> | null;
const change = (position: number, id: string, over: Card, event: object | null = null) =>
  v1Change({ position, id, event, card: over === null ? null : listed(id, over) });

/** The server: the list read answers `page`, and each tasks stream is a body the test pushes `next` frames into. */
function server(pages: Record<string, object> = {}) {
  const calls: string[] = [];
  let send: ((change: unknown) => void) | undefined, close: (() => void) | undefined;
  const state = {
    page: tasksPage(),
    relations: relationsPage(),
    refused: false,
    gone: false,
    fail: false,
    unlisted: false,
    named: null as string[] | null,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      // the milestone list every read makes beside its tasks is left out of `calls`
      if (url === MILESTONES)
        return state.unlisted ? new Response("{}", { status: 503 }) : Response.json(spelled(v1Milestones(["m-500"])));
      // a milestone asked by name is refused unless the test names it
      if (url.startsWith(BY_NAME)) {
        calls.push(url);
        return state.named ? Response.json(spelled(v1Milestones(state.named))) : new Response("{}", { status: 503 });
      }
      calls.push(url);
      if (url === RELATIONS)
        return state.refused ? new Response("{}", { status: 503 }) : Response.json(state.relations);
      if (url.startsWith(LIST))
        return state.fail ? new Response("{}", { status: 503 }) : Response.json(spelled(pages[url] ?? state.page));
      if (state.gone) {
        state.gone = false;
        return new Response("{}", { status: 410 });
      }
      const open = sseBody();
      send = open.send;
      close = open.close;
      return open.response;
    }),
  );
  const push = async (c: unknown) => {
    await vi.waitFor(() => expect(send).toBeDefined());
    await act(async () => {
      send!(c);
      await Promise.resolve();
    });
  };
  const reads = () => calls.filter((u) => u.startsWith(LIST));
  const streams = () => calls.filter((u) => u.startsWith("/api/v1/tasks?from="));
  return { calls, reads, streams, state, push, close: () => close!() };
}

/** requestAnimationFrame under the test's hand: `frame(ms)` runs what is queued with a clock that moved `ms` since the last. */
function clock() {
  let queue: FrameRequestCallback[] = [],
    now = 0;
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => queue.push(cb));
  vi.stubGlobal("cancelAnimationFrame", () => {
    queue = [];
  });
  return (ms: number) =>
    act(() => {
      now += ms;
      const run = queue;
      queue = [];
      run.forEach((cb) => cb(now));
    });
}

let api: ReturnType<typeof server>, frame: ReturnType<typeof clock>;
const view = (known: readonly string[] | null = closed) => (
  <Clusters roleOf={roles} open={vi.fn()} blockersSlot={slot} closed={known} names={{ review: "Review" }} />
);
const mount = async (known?: readonly string[] | null) => {
  slot = document.body.appendChild(document.createElement("section"));
  const mounted = await mountAsync(view(known));
  host = mounted.host;
  return mounted;
};
const start = async (pages?: Record<string, object>) => {
  api = server(pages);
  frame = clock();
  await mount();
};
const settle = () => {
  frame(0);
  frame(10_000);
  frame(10_000);
};
const drawn = (text: string) => vi.waitFor(() => expect(crumb()).toContain(text));

afterEach(() => {
  slot.remove();
  vi.unstubAllGlobals();
});

describe("the Clusters view reads the task list", () => {
  it("draws the linked open tasks of one list read and follows the stream from its position, reading no view", async () => {
    await start();

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(qa("#cl .cell")).toHaveLength(6);
    expect(qa("#cl .groups .sector")).toHaveLength(2);
    expect(qa("#cl .sec-l").map((t) => t.textContent)).toEqual(["m-500 · 4"]);
    expect(star("TASK-21")!.getAttribute("style")).toContain("--hue: var(--fail)");
    expect(api.calls).toEqual([RELATIONS, LIST, STREAM(1)]);
  });

  it.each([
    ["the relations'", 9, 4],
    ["the list's", 4, 9],
  ])(
    "follows the stream from %s position when it is the earlier, so no change between the two is missed",
    async (_, list, relations) => {
      api = server();
      frame = clock();
      api.state.page = tasksPage(undefined, list);
      api.state.relations = relationsPage(undefined, relations);
      await mount();

      expect(api.streams()).toEqual([STREAM(4)]);
    },
  );

  it("is not drawn when the relations are refused", async () => {
    api = server();
    frame = clock();
    api.state.refused = true;
    await mount();

    await vi.waitFor(() => expect(q(".cl-note")!.textContent).toContain("could not be read"));
  });

  it("drops a link a stream card no longer holds", async () => {
    await start();

    await api.push(change(2, "TASK-13", { milestone: "m-500", dependencies: [] }));

    await drawn("9 open · 5 linked");
  });

  const pagesOf = () => [
    { ...tasksPage(boardTasks().slice(0, 3), 7), nextPageToken: "TASK-12" },
    tasksPage(boardTasks().slice(3), 9),
  ];

  it("reads every page of the list and follows the stream from the first one's position", async () => {
    const [first, second] = pagesOf();
    await start({ [LIST]: first!, [`${LIST}&pageToken=TASK-12`]: second! });

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual([RELATIONS, LIST, `${LIST}&pageToken=TASK-12`, STREAM(1)]);
  });

  it("takes the pages index.html's head asked for, and asks for none itself", async () => {
    const [first, second] = pagesOf();
    vi.stubGlobal("__earlyList", {
      [LIST]: Promise.resolve(Response.json(spelled(first))),
      [`${LIST}&pageToken=TASK-12`]: Promise.resolve(Response.json(spelled(second))),
      [RELATIONS]: Promise.resolve(Response.json(relationsPage())),
    });
    await start();

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual([STREAM(1)]);
  });

  it("asks for the page itself when the head's read failed", async () => {
    const failed = Promise.reject(new TypeError("offline"));
    failed.catch(() => {});
    vi.stubGlobal("__earlyList", { [LIST]: failed });
    await start();

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual([RELATIONS, LIST, STREAM(1)]);
  });

  it("draws tasks that name no milestone though the milestone list is refused", async () => {
    api = server();
    frame = clock();
    api.state.unlisted = true;
    api.state.page = tasksPage(boardTasks().map((t) => ({ ...t, milestone: null })));
    await mount();

    await drawn("9 open · 6 linked");
  });

  it("asks again for a refused milestone key when the same change comes again", async () => {
    await start();
    const named = change(2, "TASK-30", { milestone: "m-601", dependencies: waitsOn("TASK-10") });
    const asked = () => api.calls.filter((u) => u.startsWith(BY_NAME));

    await api.push(named);
    await drawn("7 linked");
    await api.push(named);

    await vi.waitFor(() => expect(asked()).toHaveLength(2));
  });

  it("names the closed milestone of a finished task, which the list of those not closed leaves out", async () => {
    api = server();
    frame = clock();
    api.state.named = ["m-7"];
    api.state.page = tasksPage(boardTasks().map((t) => (t.id === "TASK-40" ? { ...t, milestone: "m-7" } : t)));
    await mount([]); // no state closes a task here, so the finished one is drawn
    settle();
    await act(async () => void star("TASK-40")!.dispatchEvent(new PointerEvent("pointerover", { bubbles: true })));

    expect(q("#cl-tip .tip-g")!.textContent).toContain("milestonem-7");
  });

  it("draws nothing until it knows which states close a task, then draws", async () => {
    api = server();
    frame = clock();
    const mounted = await mount(null);
    expect(qa("#cl .cell")).toHaveLength(0);

    await act(async () => mounted.root.render(view()));
    expect(crumb()).toBe("Clusters9 open · 6 linked");
  });
});

describe("the Clusters view follows the Tasks stream", () => {
  beforeEach(() => start());

  it.each([
    ["a dependency add", change(2, "TASK-30", { dependencies: waitsOn("TASK-10") }), "9 open · 7 linked"],
    ["a dependency reaching Done", change(2, "TASK-20", { state: "done" }), "8 open · 4 linked"],
    ["an archive", change(2, "TASK-13", null), "8 open · 5 linked"],
    ["a task reopened from Done", change(2, "TASK-40", {}), "10 open · 7 linked"],
  ])("draws %s and reads nothing for it", async (_, c, counts) => {
    await api.push(c);

    await drawn(counts);
    expect(api.reads()).toHaveLength(1);
  });

  it("animates from the old cells to the new ones, then settles", async () => {
    const was = outline("TASK-13");
    await api.push(change(2, "TASK-30", { dependencies: waitsOn("TASK-10") }));
    await drawn("7 linked");
    frame(0);
    frame(200);
    const mid = outline("TASK-13");
    frame(10_000);
    const now = outline("TASK-13");
    expect(mid).not.toBe(was);
    expect(mid).not.toBe(now);
    expect(now).not.toBe(was);
  });

  it("recolours a star in place for a lane move", async () => {
    const was = outlines();
    expect(role("TASK-12")).toBe("working");

    await api.push(change(2, "TASK-12", { state: "review", milestone: "m-500", dependencies: waitsOn("TASK-11") }));

    await vi.waitFor(() => expect(role("TASK-12")).toBe("review"));
    settle();
    expect(outlines()).toEqual(was);
  });

  it("leaves the chart alone for a machine move and a task that links to nothing", async () => {
    const was = outlines();
    await api.push(
      change(2, "TASK-13", null, {
        task: "TASK-13",
        machine: "qa",
        event: "RED",
        from: "a",
        to: "b",
        at: "2026-12-16T00:00:00Z",
      }),
    );
    await api.push(change(3, "TASK-99", { dependencies: waitsOn("TASK-40") }));
    await drawn("10 open · 6 linked");
    settle();

    expect(star("TASK-13")).not.toBeNull();
    expect(outlines()).toEqual(was);
  });

  it("removes an incident's sector when its owner closes while drawn", async () => {
    await api.push(change(2, "TASK-20", { state: "done" }));
    await drawn("4 linked");
    settle();

    expect(star("TASK-20")).toBeNull();
    expect(qa("#cl .groups .sector")).toHaveLength(1);
  });

  it("keeps the drill and narrows Biggest blockers to it for a link change inside it", async () => {
    click(star("TASK-13")!);
    expect(rows()).toEqual(["TASK-10", "TASK-11"]);

    await api.push(change(2, "TASK-30", { dependencies: waitsOn("TASK-10") }));

    await drawn("5 tasks · roots 10");
    expect(crumb()).toContain("Clusters › m-500");
    expect(slot.querySelector(".lb-row .w")!.textContent).toBe("4");
  });

  it("falls back to the nearest surviving parent when the drilled task is gone", async () => {
    click(star("TASK-13")!);
    click(star("TASK-11")!);
    expect(crumb()).toContain("112 tasks");

    await api.push(change(2, "TASK-11", { state: "done" }));

    await vi.waitFor(() => expect(crumb()).toBe("Clusters › m-5002 tasks · roots 10"));
  });

  it("reads the list again on a 410 REREAD, and follows the stream from the new position", async () => {
    slot.remove();
    api = server();
    api.state.gone = true;
    await mount();

    await vi.waitFor(() => expect(api.streams()).toHaveLength(2));
    expect(api.reads()).toHaveLength(2);
    expect(api.streams().at(-1)).toBe(STREAM(1));
  });

  it("follows the stream again from the last position it sent when it closes, and reads no list", async () => {
    await api.push(change(5, "TASK-12", { state: "working", milestone: "m-500", dependencies: waitsOn("TASK-11") }));
    act(() => api.close());

    await vi.waitFor(() => expect(api.streams()).toHaveLength(2));
    expect(api.streams().at(-1)).toBe(STREAM(5));
    expect(api.reads()).toHaveLength(1);
  });

  it("keeps the chart and reads again when a re-read fails, without the could-not-be-read note", async () => {
    api.state.fail = true;
    api.state.gone = true;
    // the stream ends, is followed again after its wait and finds its position gone
    act(() => api.close());
    await vi.waitFor(() => expect(api.reads().length).toBeGreaterThan(1), { timeout: 5000 });
    expect(q("#cl [role=alert]")).toBeNull();
    expect(star("TASK-13")).not.toBeNull();

    api.state.fail = false;
    api.state.page = tasksPage(
      boardTasks().filter((t) => t.id !== "TASK-13"),
      2,
    );

    await vi.waitFor(() => expect(star("TASK-13")).toBeNull(), { timeout: 5000 });
  });
});
