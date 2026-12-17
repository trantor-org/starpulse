// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mountAsync } from "../../tests/mount";
import { Clusters } from "./Clusters";
import { clustersModel, clustersRead } from "./fixtures";
import pkg from "../../../package.json?raw";

const sources = import.meta.glob<string>("./*.{ts,tsx}", { query: "?raw", import: "default", eager: true });

let host: HTMLElement;
const open = vi.fn();
const q = (sel: string) => host.querySelector<SVGElement | HTMLElement>(sel);
const qa = (sel: string) => [...host.querySelectorAll<SVGElement | HTMLElement>(sel)];
const star = (id: string) => q(`#cl .star[data-id="${id}"]`)!;
const crumb = () => q("#cl-crumb")!.textContent;
const corners = (id: string) => star(id).querySelector(".cell")!.getAttribute("d")!.match(/[ML]/g)!.length;

/** Real pointer input: the pointer arrives over `el` at (x, y), moves there, or leaves it. */
const over = (el: Element, x = 120, y = 90) => act(() => void el.dispatchEvent(new PointerEvent("pointerover", { bubbles: true, clientX: x, clientY: y })));
const moveTo = (el: Element, x: number, y: number) => act(() => void el.dispatchEvent(new PointerEvent("pointermove", { bubbles: true, clientX: x, clientY: y })));
const out = (el: Element) => act(() => void el.dispatchEvent(new PointerEvent("pointerout", { bubbles: true })));
const click = (el: Element) => act(() => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
const rightClick = (el: Element) => {
  const ev = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
  act(() => void el.dispatchEvent(ev));
  return ev.defaultPrevented;
};

beforeEach(async () => {
  open.mockClear();
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(clustersRead()), { status: 200 })));
  host = (await mountAsync(<Clusters roleOf={(s) => ({ ready: "ready", working: "working", waiting: "waiting", review: "review", attention: "attention" })[s]} open={open} />)).host;
});
afterEach(() => void vi.unstubAllGlobals());

describe("the Clusters view at rest", () => {
  it("reads the model once and draws one outline per cell, a firmer one per sector, and the sector names on the rim", () => {
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/views/clusters/model");
    expect(qa("#cl .cell")).toHaveLength(6);
    expect(qa("#cl .groups .sector")).toHaveLength(2);
    expect(qa("#cl .sec-l").map((t) => t.textContent)).toEqual(["m-500 · 4"]); // a sector of fewer than 3 is not named
    expect(q("#cl .sky")!.children).toHaveLength(260);
  });

  it("draws every cell in its sector's hue and an incident's sector in --fail", () => {
    expect(star("TASK-12").getAttribute("style")).toContain("--hue: var(--waits)");
    expect(star("TASK-21").getAttribute("style")).toContain("--hue: var(--fail)");
    expect(qa("#cl .groups .sector").map((p) => p.getAttribute("style"))).toEqual(["--hue: var(--waits);", "--hue: var(--fail);"]);
  });

  it("draws the polygons it was sent, only moved and scaled, and the counts it was sent", () => {
    // a task holding others is drawn as its own cell, the piece of its group the model sent as `own`, its group outlined around it
    expect(corners("TASK-10")).toBe(4);
    expect(qa("#cl .groups path:not(.sector)")).toHaveLength(2);
    // the model's open and linked are not the sum of its cells, and the page shows the model's
    expect(crumb()).toBe("Clusters9 open · 6 linked");
  });

  it("colours a star by the role of its state and writes only the task number", () => {
    expect(star("TASK-12").querySelector(".dot")!.getAttribute("data-role")).toBe("working");
    expect(star("TASK-12").querySelector(".cell-n")!.textContent).toBe("12");
  });

  it("bundles no Voronoi library and imports none", () => {
    expect(pkg).not.toMatch(/voronoi|d3-/);
    expect(Object.values(sources).filter((s) => /voronoi|d3-/i.test(s.replace(/Voronoi treemap/g, "")))).toEqual([]);
  });

  it("holds no hex colour in the view's sources", () => {
    expect(Object.entries(sources).filter(([, s]) => /#[0-9a-fA-F]{3,8}\b/.test(s)).map(([f]) => f)).toEqual([]);
  });
});

describe("hovering a cell", () => {
  it("shows the tooltip with the model's fields beside the pointer, and says a click opens the sector", () => {
    over(star("TASK-11"), 200, 150);
    const tip = q("#cl-tip")!;
    expect(tip.querySelector(".tip-h")!.textContent).toBe("TASK-11● Waiting");
    expect(tip.querySelector(".tip-t")!.textContent).toBe("title TASK-11");
    expect(tip.querySelector(".tip-g")!.textContent).toBe("typestorywaits on10, 20holds1 directly, 1 in alldrawn under10, the one holding most");
    expect(tip.textContent).toContain("click to open this sector");
    expect(tip.style.left).toBe("214px");
    moveTo(star("TASK-11"), 260, 170);
    expect(q("#cl-tip")!.style.left).toBe("274px");
  });

  it("names the milestone of a task that has one and says nothing is held by a leaf", () => {
    over(star("TASK-12"));
    expect(q("#cl-tip .tip-g")!.textContent).toBe("typestorymilestonem-500waits on11holdsnothing");
  });

  it("lights the cell, tints what it waits on with a solid edge and what it holds with a dashed one, and steps the rest back", () => {
    over(star("TASK-11"));
    const lit = (cls: string) => qa(`#cl .star.${cls}`).length;
    expect(q("#cl-svg")!.classList.contains("hovering")).toBe(true);
    expect(lit("hot")).toBe(1); // the hovered cell's own outline
    expect(lit("up")).toBe(2); // TASK-10 and TASK-20: the cells it waits on, all the way up
    expect(lit("dn")).toBe(1); // TASK-12: the cell it holds
    expect(star("TASK-12").classList.contains("dn")).toBe(true);
    out(star("TASK-11"));
    expect(q("#cl-tip")).toBeNull();
    expect(q("#cl-svg")!.classList.contains("hovering")).toBe(false);
  });
});

describe("drilling", () => {
  it("opens a sector at a click on any of its cells, with the breadcrumb and hint following", () => {
    click(star("TASK-13"));
    expect(crumb()).toBe("Clusters › m-5004 tasks · roots 10");
    expect(qa("#cl .sec-l")).toHaveLength(0);
    expect(q("#cl-hint")!.textContent).toContain("right click to drill out");
    expect(qa("#cl .cell")).toHaveLength(4);
    expect(q("#cl-tip")).toBeNull();
  });

  it("redraws a sector as a new circle from the layout the server sent for it, the rim kept and the board's sector outlines gone", () => {
    expect(corners("TASK-13")).toBe(4);
    click(star("TASK-13"));
    expect(corners("TASK-13")).toBe(5);
    expect(qa("#cl .rim circle")).toHaveLength(2);
    expect(qa("#cl .groups .sector")).toHaveLength(0);
    expect(qa("#cl .groups path")).toHaveLength(1); // TASK-10, the root holding others
    click(star("TASK-11"));
    expect(corners("TASK-12")).toBe(6);
    expect(qa("#cl .groups path")).toHaveLength(0); // TASK-12 holds nothing
  });

  it("drills into a task that holds others, then opens a task that holds nothing", () => {
    click(star("TASK-13"));
    click(star("TASK-11"));
    expect(crumb()).toBe("Clusters › m-500 › 112 tasks");
    expect(qa("#cl .cell")).toHaveLength(2);
    expect(open).not.toHaveBeenCalled();
    click(star("TASK-12"));
    expect(open).toHaveBeenCalledWith("TASK-12");
    expect(crumb()).toBe("Clusters › m-500 › 112 tasks");
  });

  it("goes back a step at a breadcrumb link, and to the board at Clusters", () => {
    click(star("TASK-13"));
    click(star("TASK-11"));
    click(qa("#cl-crumb .up")[1]);
    expect(crumb()).toContain("Clusters › m-500");
    click(qa("#cl-crumb .up")[0]);
    expect(crumb()).toBe("Clusters9 open · 6 linked");
  });

  it("drills out one level at a right click, with the browser's menu prevented at every level, the board's too", () => {
    click(star("TASK-13"));
    click(star("TASK-11"));
    expect(rightClick(q("#cl")!)).toBe(true);
    expect(crumb()).toBe("Clusters › m-5004 tasks · roots 10");
    expect(rightClick(star("TASK-13"))).toBe(true);
    expect(crumb()).toBe("Clusters9 open · 6 linked");
    expect(rightClick(q("#cl-svg")!)).toBe(true);
    expect(crumb()).toBe("Clusters9 open · 6 linked");
  });

  it("opens a sector's only root at one click, since drilling into it would draw the same circle again", () => {
    click(star("TASK-13"));
    over(star("TASK-10"));
    expect(q("#cl-tip .tip-act")!.textContent).toBe("click to open the task");
    click(star("TASK-10"));
    expect(open).toHaveBeenCalledWith("TASK-10");
    expect(crumb()).toBe("Clusters › m-5004 tasks · roots 10");
  });

  it("says what a click on the hovered task does in each scope", () => {
    click(star("TASK-13"));
    over(star("TASK-11"));
    expect(q("#cl-tip .tip-act")!.textContent).toBe("click to drill into the 1 tasks it holds");
    over(star("TASK-13"));
    expect(q("#cl-tip .tip-act")!.textContent).toBe("click to open the task");
  });
});

describe("a model that cannot be read", () => {
  it("says so and reads again at Retry", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 503 })));
    await act(async () => click(q("#cl")!));
    const fresh = (await mountAsync(<Clusters roleOf={() => undefined} open={open} />)).host;
    expect(fresh.querySelector("#cl [role=alert]")!.textContent).toContain("could not be read");
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ view: "clusters", template: "clusters", position: 1, model: { ...clustersModel(), sectors: [] } }), { status: 200 })));
    await act(async () => fresh.querySelector<HTMLElement>("#cl [role=alert] button")!.click());
    expect(fresh.querySelector("#cl .cl-note")!.textContent).toContain("No open task links");
  });
});
