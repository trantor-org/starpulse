// @vitest-environment jsdom
// The Clusters view follows the Tasks stream: a link or open-state change re-reads the model and animates to it, a lane change recolours in place.
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountAsync } from "../../tests/mount";
import { Clusters } from "./Clusters";
import { clustersModel } from "./fixtures";
import { sseBody } from "../../tests/sseBody";
import type { ClustersViewModel } from "../../api";

const MODEL = "/api/views/clusters/model";
const roles = (s: string) => ({ ready: "ready", working: "working", waiting: "waiting", review: "review", attention: "attention" })[s];
const closed = ["done"];

let host: HTMLElement, slot: HTMLElement;
const q = (sel: string) => host.querySelector<SVGElement | HTMLElement>(sel);
const qa = (sel: string) => [...host.querySelectorAll<SVGElement | HTMLElement>(sel)];
const star = (id: string) => q(`#cl .star[data-id="${id}"]`);
const role = (id: string) => star(id)!.querySelector(".dot")!.getAttribute("data-role");
const corners = (id: string) => star(id)!.querySelector(".cell")!.getAttribute("d")!.match(/[ML]/g)!.length;
const click = (el: Element) => act(() => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
const rows = () => [...slot.querySelectorAll<HTMLElement>(".lb-row .id")].map((r) => r.textContent);

/** The model after a change moved TASK-13 to a five-sided cell and TASK-10's sector to hold four tasks, read at position 2. */
const reshaped = (drop?: string): ClustersViewModel => {
  const read: ClustersViewModel = { view: "clusters", template: "clusters", position: 2, model: clustersModel() };
  const [ten] = read.model.sectors;
  ten.roots[0].children[1].polygon = [[-0.5, -0.25], [-0.3, -0.25], [-0.1, -0.25], [-0.1, 0.5], [-0.5, 0.5]];
  ten.blockers = [{ id: "TASK-10", held: 4 }, { id: "TASK-11", held: 1 }];
  if (drop === "incident") read.model.sectors = [ten];
  return read;
};

const dep = (id: string) => ({ kind: "TASK", task: { id, key: id }, criterion: null });
/** A Tasks stream change of a card: `over` is what differs from a story waiting on nothing. */
const change = (position: number, id: string, over: Record<string, unknown> | null, event: unknown = null) => ({
  position, id, event, card: over === null ? null : { id, state: "waiting", type: "story", dependencies: [], finishedDependencies: [], ...over },
});

/** The server: the model read answers `next` (the first model until a test sets one), and each tasks stream is a body the test pushes `next` frames into. */
function server() {
  const models: string[] = [], streams: string[] = [];
  let send: ((change: unknown) => void) | undefined, close: (() => void) | undefined;
  const state = { next: { view: "clusters", template: "clusters", position: 1, model: clustersModel() } as ClustersViewModel, gone: false, fail: false, hold: Promise.resolve() as Promise<void> };
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === MODEL) { models.push(url); await state.hold; return state.fail ? new Response("{}", { status: 503 }) : Response.json(state.next); }
    streams.push(url);
    if (state.gone) { state.gone = false; return new Response("{}", { status: 410 }); }
    const open = sseBody();
    send = open.send;
    close = open.close;
    return open.response;
  }));
  const push = async (c: unknown) => {
    await vi.waitFor(() => expect(send).toBeDefined());
    await act(async () => { send!(c); await Promise.resolve(); });
  };
  return { models, streams, state, push, close: () => close!() };
}

/** requestAnimationFrame under the test's hand: `frame(ms)` runs what is queued with a clock that moved `ms` since the last. */
function clock() {
  let queue: FrameRequestCallback[] = [], now = 0;
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => queue.push(cb));
  vi.stubGlobal("cancelAnimationFrame", () => { queue = []; });
  return (ms: number) => act(() => { now += ms; const run = queue; queue = []; run.forEach((cb) => cb(now)); });
}

let api: ReturnType<typeof server>, frame: ReturnType<typeof clock>;
const mount = async () => {
  slot = document.body.appendChild(document.createElement("section"));
  host = (await mountAsync(<Clusters roleOf={roles} open={vi.fn()} blockersSlot={slot} closed={closed} names={{ review: "Review" }} />)).host;
};
const settle = () => { frame(0); frame(10_000); frame(10_000); };
const waitModels = (n: number) => vi.waitFor(() => expect(api.models).toHaveLength(n));

beforeEach(async () => { api = server(); frame = clock(); await mount(); });
afterEach(() => { slot.remove(); vi.unstubAllGlobals(); });

describe("the Clusters view follows the Tasks stream", () => {
  it("follows the stream from the position the model was read at", () => {
    expect(api.streams.join(" ")).toBe("/api/tasks?from=1");
  });

  it.each([
    ["a dependency add", change(2, "TASK-13", { dependencies: [dep("TASK-10"), dep("TASK-12")] })],
    ["a dependency reaching Done", change(2, "TASK-10", { state: "done" })],
    ["an archive", change(2, "TASK-13", null)],
    ["a task reopened from Done", change(2, "TASK-98", { state: "ready", previousLane: "done" })],
  ])("re-reads the model once at %s and draws its polygons as sent", async (_, c) => {
    api.state.next = reshaped();
    await api.push(c);
    await waitModels(2);
    settle();
    expect(corners("TASK-13")).toBe(5);
    expect(api.models).toHaveLength(2);
  });

  it("animates from the old cells to the new ones, then settles on the polygons as sent", async () => {
    api.state.next = reshaped();
    const was = star("TASK-13")!.querySelector(".cell")!.getAttribute("d");
    await api.push(change(2, "TASK-13", { dependencies: [dep("TASK-10"), dep("TASK-12")] }));
    await waitModels(2);
    frame(0);
    frame(200);
    const mid = star("TASK-13")!.querySelector(".cell")!.getAttribute("d");
    frame(10_000);
    const now = star("TASK-13")!.querySelector(".cell")!.getAttribute("d");
    expect(mid).not.toBe(was);
    expect(mid).not.toBe(now);
    expect(now).not.toBe(was);
  });

  it("recolours a star in place for a lane move and reads no model", async () => {
    expect(role("TASK-12")).toBe("working");
    await api.push(change(2, "TASK-12", { state: "review", dependencies: [dep("TASK-11")] }));
    await vi.waitFor(() => expect(role("TASK-12")).toBe("review"));
    expect(api.models).toHaveLength(1);
  });

  it("reads again for a lane move that landed while a read was in flight, which that read does not hold", async () => {
    let release!: () => void;
    api.state.next = reshaped();
    api.state.hold = new Promise<void>((r) => { release = r; });
    await api.push(change(2, "TASK-13", { dependencies: [dep("TASK-10"), dep("TASK-12")] }));
    await waitModels(2);
    await api.push(change(3, "TASK-12", { state: "review", dependencies: [dep("TASK-11")] }));
    release();
    await waitModels(3);
  });

  it("ignores a machine move, a change that leaves the links and the state as they were, and a task that links to nothing, then re-reads for the next link change", async () => {
    api.state.next = reshaped();
    await api.push(change(2, "TASK-13", null, { task: "TASK-13", machine: "qa", event: "RED", from: "a", to: "b", at: "2026-12-16T00:00:00Z" }));
    await api.push(change(3, "TASK-13", { dependencies: [dep("TASK-10")] }));
    await api.push(change(4, "TASK-99", { dependencies: [dep("TASK-98")], finishedDependencies: ["TASK-98"] }));
    await api.push(change(5, "TASK-98", { state: "done" }));
    await api.push(change(6, "TASK-12", { state: "review", dependencies: [dep("TASK-11")] })); // a recolour, seen only once the frames before it were handled
    await vi.waitFor(() => expect(role("TASK-12")).toBe("review"));
    expect(api.models).toHaveLength(1);
    await api.push(change(7, "TASK-12", { dependencies: [] }));
    await waitModels(2);
    expect(api.models).toHaveLength(2);
  });

  it("reads the model again on a 410 REREAD, and follows the stream from the new position", async () => {
    vi.unstubAllGlobals();
    slot.remove();
    api = server();
    frame = clock();
    api.state.gone = true;
    await mount();
    await waitModels(2);
    await vi.waitFor(() => expect(api.streams).toHaveLength(2));
    expect(api.streams.at(-1)).toBe("/api/tasks?from=1");
  });

  it("follows the stream again from the last position it sent when it closes, and reads no model", async () => {
    await api.push(change(5, "TASK-12", { dependencies: [dep("TASK-11")], state: "working" }));
    act(() => api.close());
    await vi.waitFor(() => expect(api.streams).toHaveLength(2));
    expect(api.streams.at(-1)).toBe("/api/tasks?from=5");
    expect(api.models).toHaveLength(1);
  });

  it("keeps the chart and reads again when a re-read fails, without the could-not-be-read note", async () => {
    api.state.fail = true;
    await api.push(change(2, "TASK-13", { dependencies: [dep("TASK-10"), dep("TASK-12")] }));
    await waitModels(2);
    expect(q("#cl [role=alert]")).toBeNull();
    expect(star("TASK-13")).not.toBeNull();
    api.state.fail = false;
    api.state.next = reshaped();
    await waitModels(3);
    settle();
    expect(corners("TASK-13")).toBe(5);
  });

  it("removes an incident's sector when it closes while drawn", async () => {
    expect(qa("#cl .groups .sector")).toHaveLength(2);
    api.state.next = reshaped("incident");
    await api.push(change(2, "TASK-20", { state: "done" }));
    await waitModels(2);
    settle();
    expect(star("TASK-20")).toBeNull();
    expect(qa("#cl .groups .sector")).toHaveLength(1);
  });

  it("keeps the drill and reads the narrowed Biggest blockers for a link change inside it", async () => {
    click(star("TASK-13")!);
    expect(rows()).toEqual(["TASK-10", "TASK-11"]);
    api.state.next = reshaped();
    await api.push(change(2, "TASK-13", { dependencies: [dep("TASK-10"), dep("TASK-12")] }));
    await waitModels(2);
    settle();
    expect(q("#cl-crumb")!.textContent).toBe("Clusters › m-5004 tasks · roots 10");
    expect(slot.querySelector(".lb-row .w")!.textContent).toBe("4");
  });

  it("falls back to the nearest surviving parent when the drilled task is gone", async () => {
    click(star("TASK-13")!);
    click(star("TASK-11")!);
    expect(q("#cl-crumb")!.textContent).toContain("112 tasks");
    const next = reshaped();
    const [ten] = next.model.sectors;
    ten.roots[0].children = [ten.roots[0].children[1]];
    ten.drill = ten.drill.filter((p) => p.id === "TASK-10" || p.id === "TASK-13");
    ten.roots[0].drill = ten.drill;
    api.state.next = next;
    await api.push(change(2, "TASK-11", { state: "done" }));
    await waitModels(2);
    settle();
    expect(q("#cl-crumb")!.textContent).toBe("Clusters › m-5004 tasks · roots 10");
  });
});
