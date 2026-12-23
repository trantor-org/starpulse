// @vitest-environment jsdom
// The Clusters view draws what the page derives from `GET /api/tasks` and follows the Tasks stream: a link or open-state change is derived again and
// the chart animates to it, a lane change recolours in place, and no change reads anything.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountAsync } from "../../tests/mount";
import { Clusters } from "./Clusters";
import { listed, tasksPage, waitsOn } from "./fixtures";
import { sseBody } from "../../tests/sseBody";
import type { TaskSummary, TaskSummaryPage } from "../../api";

const LIST = "/api/tasks?limit=250";
const roles = (s: string) =>
  ({ ready: "ready", working: "working", waiting: "waiting", review: "review", attention: "attention" })[s];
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

type Card = Partial<TaskSummary> | null;
const change = (position: number, id: string, over: Card, event: unknown = null) => ({
  position,
  id,
  event,
  card: over === null ? null : listed(id, over),
});

/** The server: the list read answers `page`, and each tasks stream is a body the test pushes `next` frames into. */
function server(pages: Record<string, TaskSummaryPage> = {}) {
  const calls: string[] = [];
  let send: ((change: unknown) => void) | undefined, close: (() => void) | undefined;
  const state = { page: tasksPage(), gone: false, fail: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      if (url.startsWith(LIST))
        return state.fail ? new Response("{}", { status: 503 }) : Response.json(pages[url] ?? state.page);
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
  const streams = () => calls.filter((u) => u.startsWith("/api/tasks?from="));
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
const start = async (pages?: Record<string, TaskSummaryPage>) => {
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
    expect(api.calls).toEqual([LIST, "/api/tasks?from=1"]);
  });

  it("reads every page of the list and follows the stream from the first one's position", async () => {
    const { items } = tasksPage();
    await start({
      [LIST]: { position: 7, next: "TASK-12", items: items.slice(0, 3) },
      [`${LIST}&cursor=TASK-12`]: { position: 9, next: null, items: items.slice(3) },
    });

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual([LIST, `${LIST}&cursor=TASK-12`, "/api/tasks?from=7"]);
  });

  it("takes the pages index.html's head asked for, and asks for none itself", async () => {
    const { items } = tasksPage();
    vi.stubGlobal("__earlyList", {
      [LIST]: Promise.resolve(Response.json({ position: 7, next: "TASK-12", items: items.slice(0, 3) })),
      [`${LIST}&cursor=TASK-12`]: Promise.resolve(Response.json({ position: 9, next: null, items: items.slice(3) })),
    });
    await start();

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual(["/api/tasks?from=7"]);
  });

  it("asks for the page itself when the head's read failed", async () => {
    const failed = Promise.reject(new TypeError("offline"));
    failed.catch(() => {});
    vi.stubGlobal("__earlyList", { [LIST]: failed });
    await start();

    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(api.calls).toEqual([LIST, "/api/tasks?from=1"]);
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
    expect(api.streams().at(-1)).toBe("/api/tasks?from=1");
  });

  it("follows the stream again from the last position it sent when it closes, and reads no list", async () => {
    await api.push(change(5, "TASK-12", { state: "working", milestone: "m-500", dependencies: waitsOn("TASK-11") }));
    act(() => api.close());

    await vi.waitFor(() => expect(api.streams()).toHaveLength(2));
    expect(api.streams().at(-1)).toBe("/api/tasks?from=5");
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
    api.state.page = { ...tasksPage(), position: 2, items: tasksPage().items.filter((t) => t.id !== "TASK-13") };

    await vi.waitFor(() => expect(star("TASK-13")).toBeNull(), { timeout: 5000 });
  });
});
