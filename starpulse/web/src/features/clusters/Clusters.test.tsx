// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, mountAsync } from "../../tests/mount";
import { Clusters } from "./Clusters";
import { ClustersChart } from "./ClustersChart";
import { circleOf, scopeOf } from "./clustersModel";
import { innerName, rimNames } from "./sectorNames";
import { clustersModel, innerSectorTasks, listed, relationsPage, tasksPage } from "./fixtures";
import { frameOf } from "./morph";
import type { ClustersModel } from "../../api";
import pkg from "../../../package.json?raw";
import css from "../../style.css?raw";
import { spelled } from "../../tests/spelled";

// the drawing is held to a fixed model: `foldClusters.test.ts` and `treemap.test.ts` hold what the page derives
const drawn = vi.hoisted(() => ({ model: null as ClustersModel | null }));
vi.mock("./pageModel", async () => {
  const { clustersModel } = await import("./fixtures");
  return {
    pageModels: () => (tasks: readonly unknown[]) =>
      drawn.model ?? (tasks.length ? clustersModel() : { ...clustersModel(), sectors: [] }),
  };
});

const LIST = "/api/v1/tasks?pageSize=250&filter=ended%3Dfalse";
const answering =
  (...ids: string[]) =>
  async (url: string) =>
    url.startsWith("/api/v1/milestones")
      ? Response.json(spelled({ milestones: [], nextPageToken: "" }))
      : Response.json(
          url.startsWith("/api/v1/taskRelations") ? relationsPage([]) : tasksPage(ids.map((id) => listed(id))),
        );
const sources = import.meta.glob<string>("./*.{ts,tsx}", { query: "?raw", import: "default", eager: true });

let host: HTMLElement, slot: HTMLElement;
const open = vi.fn();
const q = (sel: string) => host.querySelector<SVGElement | HTMLElement>(sel);
const qa = (sel: string) => [...host.querySelectorAll<SVGElement | HTMLElement>(sel)];
const star = (id: string) => q(`#cl .star[data-id="${id}"]`)!;
const crumb = () => q("#cl-crumb")!.textContent;
const corners = (id: string) => star(id).querySelector(".cell")!.getAttribute("d")!.match(/[ML]/g)!.length;

/** How far a rim name is moved off its arc, in pixels at 100% text, where its letters are 12.5px. */
const shiftOf = (name: Element) => {
  const dy = name.getAttribute("dy")!;
  return parseFloat(dy) * (dy.endsWith("em") ? 12.5 : 1);
};

/** Real pointer input: the pointer arrives over `el` at (x, y), moves there, or leaves it. */
const over = (el: Element, x = 120, y = 90) =>
  act(() => void el.dispatchEvent(new PointerEvent("pointerover", { bubbles: true, clientX: x, clientY: y })));
const moveTo = (el: Element, x: number, y: number) =>
  act(() => void el.dispatchEvent(new PointerEvent("pointermove", { bubbles: true, clientX: x, clientY: y })));
const out = (el: Element) => act(() => void el.dispatchEvent(new PointerEvent("pointerout", { bubbles: true })));
const click = (el: Element) => act(() => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })));
const rightClick = (el: Element) => {
  const ev = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
  act(() => void el.dispatchEvent(ev));
  return ev.defaultPrevented;
};

beforeEach(async () => {
  open.mockClear();
  vi.stubGlobal("fetch", vi.fn(answering("TASK-10")));
  slot = document.body.appendChild(document.createElement("section"));
  host = (
    await mountAsync(
      <Clusters
        roleOf={(s) =>
          ({ ready: "ready", working: "working", waiting: "waiting", review: "review", attention: "attention" })[s]
        }
        open={open}
        blockersSlot={slot}
      />,
    )
  ).host;
});
afterEach(() => {
  slot.remove();
  vi.unstubAllGlobals();
});
const rows = () => [...slot.querySelectorAll<HTMLElement>(".lb-row")];
const read = () =>
  rows().map((r) => [
    r.querySelector(".id")!.textContent,
    r.querySelector(".w")!.textContent,
    Math.round(parseFloat(r.querySelector<HTMLElement>(".bar > i")!.style.width)),
  ]);

describe("the Clusters view at rest", () => {
  it("reads the list once and draws one outline per cell, a firmer one per sector, and the sector names on the rim", () => {
    const urls = vi.mocked(fetch).mock.calls.map(([url]) => url);
    expect(urls.filter((u) => u === LIST)).toHaveLength(1); // the list once
    // then the Tasks stream from its position; a slow run may see its retry after
    expect(urls.slice(0, 4)).toEqual([
      "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse",
      "/api/v1/taskRelations?pageSize=1000&filter=done%3Dfalse",
      LIST,
      "/api/v1/tasks?from=1&filter=ended%3Dfalse",
    ]);
    expect(qa("#cl .cell")).toHaveLength(6);
    expect(qa("#cl .groups .sector")).toHaveLength(2);
    expect(qa("#cl .sec-l").map((t) => t.textContent)).toEqual(["m-500 · 4"]); // a sector of fewer than 3 is not named
    expect(q("#cl .sky")!.children).toHaveLength(260);
  });

  it.each([
    ["upper", -1],
    ["lower", 1],
  ])("draws the rim name of a sector in the %s half outside the circle", (_, side) => {
    const model = clustersModel();
    const y = side * 0.7;
    model.sectors[0].polygon = [
      [-0.2, y],
      [0.2, y],
      [0, side], // on the rim, so its name is written there
    ];
    const stage = { w: 1000, h: 700, fs: 1, hint: 13 };
    const scope = scopeOf(model, []);
    const { host: chart } = mount(
      <ClustersChart
        model={model}
        scope={scope}
        frame={frameOf(model, scope)}
        stage={stage}
        roleOf={() => undefined}
        hover={{ id: null, up: new Set(), down: new Set() }}
        on={{ enter: vi.fn(), move: vi.fn(), leave: vi.fn(), click: vi.fn() }}
      />,
    );
    const name = chart.querySelector(".sec-l")!;
    const [, radius, sweep] = chart
      .querySelector("defs path")!
      .getAttribute("d")!
      .match(/A(\S+) \S+ 0 0 ([01])/)!;
    const shift = shiftOf(name);
    // letters stand away from the centre on a clockwise arc and toward it on the reversed one, where their tops are nearest the circle
    const nearest = sweep === "1" ? Number(radius) - shift : Number(radius) + shift - 0.73 * 12.5;
    expect(sweep).toBe(side < 0 ? "1" : "0");
    expect(nearest).toBeGreaterThan(circleOf(stage).r + 26); // past the outer rim
  });

  it.each([
    ["one hint line", 1116, 19],
    ["a hint wrapped onto two lines", 774, 38],
  ])("leaves room under the circle for a name at its very bottom and %s, at 150%% text", (_, w, hint) => {
    const stage = { w, h: 768, hint };
    const { cy, r } = circleOf(stage);
    const name = cy + r + 28 + 0.73 * 12.5 * 1.5;
    expect(name).toBeLessThan(stage.h - 16 - hint - 4); // the hint stands 16 px off the foot of the stage
  });

  it("draws every cell in its sector's hue and an incident's sector in --fail", () => {
    expect(star("TASK-12").getAttribute("style")).toContain("--hue: var(--waits)");
    expect(star("TASK-21").getAttribute("style")).toContain("--hue: var(--fail)");
    expect(qa("#cl .groups .sector").map((p) => p.getAttribute("style"))).toEqual([
      "--hue: var(--waits);",
      "--hue: var(--fail);",
    ]);
  });

  it("draws the model's polygons, only moved and scaled, and the model's counts", () => {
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

  it("lets the pointer through a sector's name to the cells under it", () => {
    expect(css).toMatch(/#cl \.sec-l \{[^}]*pointer-events: none;/);
  });

  it("leaves out a number that does not fit its cell at the text size in use, and draws it again when it does", async () => {
    const model = clustersModel();
    // 22 px wide on the default stage: room for two digits at 100% and 125% text, not at 150%
    model.sectors[0].roots[0].children[1].polygon = [
      [-0.5, 0.1],
      [-0.417, 0.1],
      [-0.417, 0.4],
      [-0.5, 0.4],
    ];
    drawn.model = model;
    const root = document.documentElement;
    try {
      host = (await mountAsync(<Clusters roleOf={() => undefined} open={open} />)).host;
      const number = (id: string) => star(id).querySelector(".cell-n")?.textContent;
      const shown: unknown[] = [];
      for (const size of ["1", "1.25", "1.5", "1"]) {
        await act(async () => root.style.setProperty("--fs", size));
        shown.push([number("TASK-13"), number("TASK-21")]);
      }
      expect(shown).toEqual([
        ["13", "21"],
        ["13", "21"],
        [undefined, "21"],
        ["13", "21"],
      ]);
      expect(star("TASK-13").querySelector(".dot")).not.toBeNull();
    } finally {
      drawn.model = null;
      root.style.removeProperty("--fs");
    }
  });

  it("bundles no Voronoi library and imports none", () => {
    expect(pkg).not.toMatch(/voronoi|d3-/);
    expect(Object.values(sources).filter((s) => /voronoi|d3-/i.test(s.replace(/Voronoi treemap/g, "")))).toEqual([]);
  });

  it("holds no hex colour in the view's sources", () => {
    expect(
      Object.entries(sources)
        .filter(([, s]) => /#[0-9a-fA-F]{3,8}\b/.test(s))
        .map(([f]) => f),
    ).toEqual([]);
  });
});

describe("the names of the sectors", () => {
  type P = readonly [number, number];
  // what Inter 300 at 12.5px measures: a cell's five digits, a name with its tracking, and the height of its capitals
  const DIGITS = 42,
    NAME = 86,
    CAPS = 9.1;
  const numbers = (d: string) => [...d.matchAll(/-?[\d.]+(?:e-?\d+)?/g)].map((m) => Number(m[0]));
  const points = (d: string) => numbers(d).flatMap((x, i, all) => (i % 2 ? [] : [[x, all[i + 1]] as P]));
  const box = (x: number, y: number, w: number, h: number): P[] => [
    [x - w / 2, y - h],
    [x + w / 2, y - h],
    [x + w / 2, y],
    [x - w / 2, y],
  ];
  const side = (p: P, a: P, b: P) => (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
  const inside = (p: P, shape: readonly P[]) => {
    const sides = shape.map((a, i) => side(p, a, shape[(i + 1) % shape.length]));
    return sides.every((v) => v > 0) || sides.every((v) => v < 0);
  };
  const meet = (one: readonly P[], other: readonly P[]) =>
    ![one, other].some((shape) =>
      shape.some((a, i) => {
        const b = shape[(i + 1) % shape.length],
          along = (q: readonly P[]) => q.map((p) => side(p, a, b));
        const [m, n] = [along(one), along(other)];
        return Math.max(...m) <= Math.min(...n) || Math.max(...n) <= Math.min(...m);
      }),
    );
  const sizeOf = (text: SVGElement | HTMLElement) => parseFloat(text.style.fontSize) / 12.5;
  const innerBox = (text: Element) => {
    const [x, y, turn] = numbers(text.getAttribute("transform")!),
      a = (turn * Math.PI) / 180;
    const scale = sizeOf(text as SVGElement);
    return box(0, 0, NAME * scale, CAPS * scale).map(([u, v]): P => [
      x + u * Math.cos(a) - v * Math.sin(a),
      y + u * Math.sin(a) + v * Math.cos(a),
    ]);
  };
  /** The boxes a name covers: one along an edge, or slices of the arc it is written on. */
  const boxes = (text: Element): P[][] => {
    const on = text.querySelector("textPath");
    if (!on) return [innerBox(text)];
    const d = q(`#cl ${on.getAttribute("href")}`)!.getAttribute("d")!;
    const [x0, y0, r, , , , sweep, x1, y1] = numbers(d);
    const { cx, cy } = circleOf({ w: 1350, h: 950, hint: 13 });
    const mid = Math.atan2((y0 + y1) / 2 - cy, (x0 + x1) / 2 - cx),
      up = sweep ? 1 : -1,
      base = r - up * shiftOf(text);
    const at = (a: number, by: number): P => [cx + by * Math.cos(a), cy + by * Math.sin(a)];
    const step = NAME / base / 8;
    return Array.from({ length: 8 }, (_, k) => {
      const a = mid + (k - 4) * step;
      return [at(a, base), at(a + step, base), at(a + step, base + up * CAPS), at(a, base + up * CAPS)];
    });
  };
  const nameOf = (label: string) => qa("#cl .sec-l").filter((t) => t.textContent === label);

  beforeEach(async () => {
    drawn.model = (await vi.importActual<typeof import("./pageModel")>("./pageModel")).pageModels()(
      innerSectorTasks(),
      {},
      [],
    );
  });
  afterEach(() => {
    drawn.model = null;
    document.documentElement.style.removeProperty("--fs");
    vi.restoreAllMocks();
  });

  const drawAt = async (w: number, h: number, scale: number) => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      return new DOMRect(0, 0, w, this.id === "cl-hint" ? 13 * scale : h);
    });
    document.documentElement.style.setProperty("--fs", String(scale));
    host = (await mountAsync(<Clusters roleOf={() => undefined} open={open} />)).host;
  };

  it.each([
    [1350, 950, 1, 1],
    [1670, 1080, 1.5, 1.5],
    [1116, 768, 1.5, 0.94], // no edge has room at 150%, so the name shrinks to fit
  ])(
    "writes the name of a sector that does not reach the rim inside its outline, clear of its cells' numbers, at %ix%i and text size %d",
    async (w, h, scale, least) => {
      await drawAt(w, h, scale);
      const names = nameOf("m-509 · 3");
      expect(names).toHaveLength(1);
      expect(names[0].querySelector("textPath")).toBeNull(); // no rim name
      expect(sizeOf(names[0])).toBeGreaterThanOrEqual(least);
      const name = innerBox(names[0]),
        sector = drawn.model!.sectors.findIndex((s) => s.name === "m-509"),
        outline = points(qa("#cl .groups .sector")[sector].getAttribute("d")!);
      expect(name.filter((p) => !inside(p, outline))).toEqual([]);
      const cells = qa("#cl .cell-n").map((t) =>
        box(Number(t.getAttribute("x")), Number(t.getAttribute("y")), DIGITS * scale, CAPS * scale),
      );
      expect(cells.filter((c) => meet(c, name))).toEqual([]);
      // along an edge: beside it, one side of the name runs at the same small distance end to end
      const gaps = outline.map((a, i) => {
        const b = outline[(i + 1) % outline.length],
          far = name.map((p) => Math.abs(side(p, a, b)) / Math.hypot(b[0] - a[0], b[1] - a[1])).sort((m, n) => m - n);
        return far[1];
      });
      expect(Math.min(...gaps)).toBeLessThan(5);
    },
  );

  it("writes every rim name whole, and follows a change of the text size", async () => {
    await drawAt(1116, 768, 1.5);
    const arcs = qa("#cl .sec-l textPath").map((t) => {
      const [x0, y0, r, , , , , x1, y1] = numbers(q(`#cl ${t.getAttribute("href")}`)!.getAttribute("d")!);
      return 2 * r * Math.asin(Math.hypot(x1 - x0, y1 - y0) / (2 * r));
    });
    expect(arcs).toHaveLength(7);
    expect(arcs.filter((a) => a < NAME * 1.5)).toEqual([]); // no letter past the end of its arc
    const before = q("#cl .sec-l textPath")!.getAttribute("href")!,
      was = q(`#cl ${before}`)!.getAttribute("d");
    await act(async () => document.documentElement.style.setProperty("--fs", "1"));
    expect(q(`#cl ${before}`)!.getAttribute("d")).not.toBe(was);
  });

  it("leaves out an inner name whose outline has no room for its smallest size", () => {
    const square = (side: number) => box(side / 2, side, side, side);
    expect(innerName(square(120), [], "m-509 · 3", 1)?.size).toBe(12.5);
    expect(innerName(square(75), [], "m-509 · 3", 1)?.size).toBeLessThan(12.5);
    expect(innerName(square(40), [], "m-509 · 3", 1)).toBeNull();
  });

  it("leaves out a rim name that would touch a larger sector's", () => {
    const at = (name: string, angle: number) => ({ name, angle });
    const names = [at("m-501 · 9", 3.1), at("m-502 · 4", -3.1), at("m-503 · 3", 0)];
    expect(rimNames(names, 319, 1).map((n) => n.name)).toEqual(["m-501 · 9", "m-503 · 3"]);
  });

  it("draws no two sector names over each other", async () => {
    await drawAt(1350, 950, 1);
    expect(drawn.model!.sectors.map((s) => s.count)).toEqual([48, 12, 11, 6, 3, 3, 3, 3, 2, 2, 2]);
    const names = qa("#cl .sec-l").map((t) => ({ label: t.textContent, at: boxes(t) }));
    expect(names).toHaveLength(8);
    const over = names.flatMap((a, i) =>
      names
        .slice(i + 1)
        .filter((b) => a.at.some((x) => b.at.some((y) => meet(x, y))))
        .map((b) => `${a.label} over ${b.label}`),
    );
    expect(over).toEqual([]);
  });
});

describe("hovering a cell", () => {
  it("shows the tooltip with the model's fields beside the pointer, and says a click opens the sector", () => {
    over(star("TASK-11"), 200, 150);
    const tip = q("#cl-tip")!;
    expect(tip.querySelector(".tip-h")!.textContent).toBe("TASK-11● Waiting");
    expect(tip.querySelector(".tip-t")!.textContent).toBe("title TASK-11");
    expect(tip.querySelector(".tip-g")!.textContent).toBe(
      "typestorywaits on10, 20holds1 directly, 1 in alldrawn under10, the one holding most",
    );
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

describe("Biggest blockers in the navigator", () => {
  it("reads the model's board ranking as rows of id, count and a bar scaled to the top row, with no title text", () => {
    expect(slot.querySelector("h3")!.textContent).toBe("Biggest blockerstasks held");
    expect(read()).toEqual([
      ["TASK-10", "3", 100],
      ["TASK-11", "1", 33],
      ["TASK-20", "1", 33],
    ]);
    expect(rows().every((r) => !r.hasAttribute("title") && r.textContent!.length < 20)).toBe(true);
  });

  it("narrows to the drilled sector, then the subtree, and drilling out restores the wider list", () => {
    click(star("TASK-13"));
    expect(read().map(([id]) => id)).toEqual(["TASK-10", "TASK-11"]);
    click(star("TASK-11"));
    expect(read()).toEqual([["TASK-11", "1", 100]]);
    rightClick(q("#cl")!);
    expect(read().map(([id]) => id)).toEqual(["TASK-10", "TASK-11"]);
    click(qa("#cl-crumb .up")[0]);
    expect(read().map(([id]) => id)).toEqual(["TASK-10", "TASK-11", "TASK-20"]);
  });

  it("lights the row's chain in the chart as a cell hover does, without a tooltip, and clears it as the pointer leaves", () => {
    const row = rows()[1];
    act(() => void row.dispatchEvent(new PointerEvent("pointerover", { bubbles: true })));
    expect(qa("#cl .star.hot").map((s) => s.getAttribute("data-id"))).toEqual(["TASK-11"]);
    expect(qa("#cl .star.up")).toHaveLength(2);
    expect(qa("#cl .star.dn").map((s) => s.getAttribute("data-id"))).toEqual(["TASK-12"]);
    expect(q("#cl-tip")).toBeNull();
    act(() => void row.dispatchEvent(new PointerEvent("pointerout", { bubbles: true })));
    expect(q("#cl-svg")!.classList.contains("hovering")).toBe(false);
  });

  it("opens the task at a click on its row, and leaves the chart where it was", () => {
    click(rows()[1]);
    expect(open).toHaveBeenCalledWith("TASK-11");
    expect(crumb()).toBe("Clusters9 open · 6 linked");
  });
});

describe("a model that cannot be read", () => {
  it("says so and reads again at Retry", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 503 })),
    );
    await act(async () => click(q("#cl")!));
    const fresh = (await mountAsync(<Clusters roleOf={() => undefined} open={open} />)).host;
    expect(fresh.querySelector("#cl [role=alert]")!.textContent).toContain("could not be read");
    vi.stubGlobal("fetch", vi.fn(answering()));
    await act(async () => fresh.querySelector<HTMLElement>("#cl [role=alert] button")!.click());
    expect(fresh.querySelector("#cl .cl-note")!.textContent).toContain("No open task links");
  });
});
