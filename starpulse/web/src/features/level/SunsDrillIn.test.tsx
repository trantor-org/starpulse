// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Roles } from "../../api/types.gen";
import { applyPack, packTokens } from "../../tests/themeFixtures";
import sheet from "../../style.css?raw";
import { SunsDrillIn, type DrillTask } from "./SunsDrillIn";
import { mount } from "../../tests/mount";

const roles = { working: "In Progress" } as Roles;
const task = (id: string, lane: string) => ({ id, title: `Title ${id}`, lane, model: "standard" }) as DrillTask;
let host: HTMLDivElement, root: Root;

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
  ({ host, root } = mount(null));
});
afterEach(() => {
  vi.unstubAllGlobals();
  applyPack("starpulse");
});
const drawDrill = (onClose = () => undefined) =>
  act(() => root.render(<SunsDrillIn tasks={[task("TASK-1", "In Progress"), task("TASK-2", "In Progress"), task("TASK-3", "Ready")]} roles={roles} task="TASK-1" onClose={onClose} />));
const button = (label: string) => host.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`)!;
const fleet = () => [...host.querySelectorAll('nav[aria-label="In Progress tasks"] button')].map((b) => b.getAttribute("aria-label"));

describe("SunsDrillIn", () => {
  it("repaints the scene in a new theme's colours when the theme changes, with no remount", () => {
    drawDrill();
    const dots = () => [...host.querySelectorAll<HTMLElement>("span")].map((e) => e.getAttribute("style") ?? "").join(" ");
    const serialized = (hex: string) => Object.assign(document.createElement("i").style, { color: hex }).color;
    expect(dots()).toContain(serialized(packTokens("starpulse").waits));

    act(() => void applyPack("nord"));

    expect(dots()).toContain(serialized(packTokens("nord").waits));
    expect(dots()).not.toContain(serialized(packTokens("starpulse").waits));
  });

  it("reads no history: it draws each task from the trails the sky holds, and a trail that grows moves its phase on", async () => {
    const withTrail = (trail: { state: string; event: string; at: number }[]) => ({ ...task("TASK-1", "In Progress"), machines: [{ machine: "in-progress", trail }] });
    const draw = (trail: { state: string; event: string; at: number }[]) => act(() => root.render(<SunsDrillIn tasks={[withTrail(trail)]} roles={roles} task="TASK-1" onClose={() => undefined} />));
    const claimed = { state: "build", event: "CLAIM", at: Date.now() / 1000 - 600 };
    draw([claimed]);
    const before = host.textContent;

    draw([claimed, { state: "deliver", event: "DELIVER", at: Date.now() / 1000 - 60 }]);

    expect(vi.mocked(fetch)).not.toHaveBeenCalled();
    expect(host.textContent).not.toBe(before);
  });

  it("keeps its clock running while the shell re-renders it, so a task's time and bar stay current", async () => {
    vi.useFakeTimers();
    try {
      // entered ten minutes ago, so no comet is in flight to redraw the scene at 20 fps
      let now = Date.now() / 1000;
      const entered = now - 600, clock = () => now;
      const slot = document.createElement("div");
      // the shell passes a new onClose on every render, and a new hud arrives more often than the 5 s clock (here every 4 s)
      const draw = () => root.render(<SunsDrillIn tasks={[{ ...task("TASK-1", "In Progress"), machines: [{ machine: "in-progress", trail: [{ state: "build", event: "CLAIM", at: entered }] }] }]} roles={roles} task="TASK-1" onClose={() => undefined} clock={clock} navSlot={slot} />);
      act(draw);
      const bar = () => slot.querySelector<HTMLElement>("nav button i")!.getAttribute("style");
      await act(async () => void (await vi.advanceTimersByTimeAsync(0)));
      const start = bar();
      now += 60;

      // the 5 s tick falls between the second and third render; a clock each render restarted would never fire
      for (let s = 0; s < 2; s++) await act(async () => { draw(); await vi.advanceTimersByTimeAsync(4_000); });

      // a minute more in the phase moves the bar on 7 points, by the mock's formula
      expect(start).toContain(" 40%");
      expect(bar()).toContain(" 47%");
    } finally {
      vi.useRealTimers();
    }
  });

  it("lists the In Progress tasks in its Tasks strip and shows the drilled one", () => {
    drawDrill();
    expect(fleet().map((a) => a?.split(" ")[0])).toEqual(["TASK-1", "TASK-2"]);
    expect(host.textContent).toContain("Board › In Progress");
    expect(host.textContent).toContain("2 tasks · showing TASK-1");
  });

  it("lists the In Progress tasks in the Navigator's slot when the shell gives it one, each with its id and progress bar and no status, and none in its header", () => {
    const slot = document.body.appendChild(document.createElement("section"));
    act(() => root.render(<SunsDrillIn tasks={[task("TASK-1", "In Progress"), task("TASK-2", "In Progress")]} roles={roles} task="TASK-2" onClose={() => undefined} navSlot={slot} />));

    const rows = [...slot.querySelectorAll<HTMLButtonElement>('nav[aria-label="In Progress tasks"] button')];
    expect(rows.map((b) => b.getAttribute("aria-label")?.split(" ")[0])).toEqual(["TASK-1", "TASK-2"]);
    expect(slot.textContent).toMatch(/Tasks.*In Progress\s*2/);
    expect(rows[1].getAttribute("aria-current")).toBe("true");
    expect(rows.every((b) => b.querySelector("i[style*='linear-gradient']"))).toBe(true);
    expect(rows.map((b) => b.textContent)).toEqual(["TASK-1", "TASK-2"]);
    expect(host.querySelector("#sd header nav")).toBeNull();

    act(() => rows[0].click());
    expect(host.textContent).toContain("showing TASK-1");
    slot.remove();
  });

  it("draws inside the app shell: no copy of the Navigator, search or Recent, no fixed overlay and no scaled stage", () => {
    drawDrill();
    const region = host.querySelector<HTMLElement>("#sd")!;

    expect(region).not.toBeNull();
    expect(region.style.position).not.toBe("fixed");
    expect(host.innerHTML).not.toMatch(/scale\(/);
    for (const copy of ["STARPULSE", "search…", "VIEWS", "RECENT"]) expect(host.textContent).not.toContain(copy);
    expect(host.querySelector('nav[aria-label="Tasks"], section[aria-label="Recent"]')).toBeNull();
  });

  it("draws the drilled task before the board's tasks have arrived", () => {
    act(() => root.render(<SunsDrillIn tasks={[]} roles={roles} task="TASK-1" onClose={() => undefined} />));
    expect(fleet().map((a) => a?.split(" ")[0])).toEqual(["TASK-1"]);
    expect(host.textContent).toContain("1 tasks · showing TASK-1");
  });

  it("draws the approved board: its phases and the Board's entries and exits", () => {
    drawDrill();
    for (const t of ["Build", "Deliver", "Review fix"]) expect(host.textContent).toContain(t);
    expect(button("From Ready")).not.toBeNull();
  });

  it("shows a tooltip on hover and pins its details on click, closed by ×", () => {
    drawDrill();
    act(() => void button("From Ready").dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
    expect(host.querySelector('[role="tooltip"]')?.textContent).toContain("From Ready");
    act(() => button("From Ready").click());
    expect(host.querySelector('[aria-label="Details"]')?.textContent).toContain("lands on");
    act(() => button("Close details").click());
    expect(host.querySelector('[aria-label="Details"]')).toBeNull();
  });

  it("picks another task from the Tasks strip", () => {
    drawDrill();
    act(() => host.querySelector<HTMLButtonElement>('nav[aria-label="In Progress tasks"] button[aria-label^="TASK-2"]')!.click());
    expect(host.textContent).toContain("showing TASK-2");
  });

  it("plays the replay and pauses it", () => {
    drawDrill();
    act(() => button("Play replay").click());
    expect(button("Pause replay")).not.toBeNull();
  });

  it("paints its surfaces and text from the theme's tokens, so a theme change repaints it with no reload", () => {
    drawDrill();
    const stage = host.querySelector<HTMLElement>(".sd-stage")!.firstElementChild as HTMLElement;

    // the sky is the section's own, from the stylesheet's theme tokens, so the stage paints none over it
    expect(stage.style.background).toBe("");
    expect(stage.style.color).toBe("var(--ink)");
  });

  it("draws nothing yellow", () => {
    drawDrill();
    expect(host.innerHTML).not.toMatch(/#fbbf24|#fcd34d|#fde68a|251,\s*191,\s*36/i);
  });

  it("marks the page while open so the Star Map crumb hides without a page-wide :has() rule", () => {
    drawDrill();
    expect(document.body.classList.contains("drilling")).toBe(true);
    act(() => root.render(null));
    expect(document.body.classList.contains("drilling")).toBe(false);
  });

  it("closes from the Board crumb and on Escape", () => {
    const close = vi.fn();
    drawDrill(close);
    act(() => button("Back to the Board").click());
    act(() => void window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
    expect(close).toHaveBeenCalledTimes(2);
  });

  it("steps out one level per right-click, Escape or Backspace, as the Star Map does, and closes to the Board from the top", () => {
    const close = vi.fn();
    drawDrill(close);
    const sd = host.querySelector<HTMLElement>("#sd")!;
    const rightClick = () => {
      const e = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
      act(() => void sd.dispatchEvent(e));
      return e;
    };

    act(() => button("Play replay").click());
    expect(rightClick().defaultPrevented).toBe(true);
    expect(button("Play replay")).not.toBeNull();
    expect(host.querySelector('[aria-label="Back to live"]')).toBeNull();
    expect(close).not.toHaveBeenCalled();

    rightClick();
    expect(close).toHaveBeenCalledTimes(1);

    // the Star Map under the drill-in keeps its own Escape and Backspace, so the key it takes reaches no one else
    const starMap = vi.fn();
    addEventListener("keydown", starMap);
    const press = (key: string) => act(() => void document.body.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true })));
    act(() => button("Play replay").click());
    press("Backspace");
    expect(host.querySelector('[aria-label="Back to live"]')).toBeNull();
    expect(close).toHaveBeenCalledTimes(1);
    press("Escape");
    expect(close).toHaveBeenCalledTimes(2);
    removeEventListener("keydown", starMap);
    expect(starMap).not.toHaveBeenCalled();
  });

  it("leaves Backspace to a text field that has focus", () => {
    const close = vi.fn();
    drawDrill(close);
    const field = document.body.appendChild(document.createElement("input"));
    act(() => void field.dispatchEvent(new KeyboardEvent("keydown", { key: "Backspace", bubbles: true })));
    field.remove();
    expect(close).not.toHaveBeenCalled();
  });

  it("holds the stage's size once its scrollbar comes and goes, so the page stops resizing", () => {
    // a 900.6 × 700.6 body: clientWidth/Height round up where the content box does not, and the stage fits its scrollport only when it is no bigger than that box
    const BAR = 15, OUTER = { w: 900.6, h: 700.6 };
    const reserved = /#sd \.sd-body \{[^}]*scrollbar-gutter:\s*stable/.test(sheet);
    const stageOf = (body: Element) => {
      const { style } = body.querySelector<HTMLElement>(".sd-stage")!;
      return { w: parseFloat(style.width), h: parseFloat(style.height) };
    };
    const box = (body: Element) => {
      const stage = stageOf(body);
      const tall = reserved || stage.h > OUTER.h, wide = stage.w > OUTER.w - (tall ? BAR : 0);
      return { w: OUTER.w - (tall ? BAR : 0), h: OUTER.h - (wide ? BAR : 0) };
    };
    const isBody = (el: Element) => el.classList.contains("sd-body");
    vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(function (this: Element) { return isBody(this) ? Math.round(box(this).w) : 0; });
    vi.spyOn(Element.prototype, "clientHeight", "get").mockImplementation(function (this: Element) { return isBody(this) ? Math.round(box(this).h) : 0; });
    const observers: ResizeObserverCallback[] = [];
    vi.stubGlobal("ResizeObserver", class { constructor(cb: ResizeObserverCallback) { observers.push(cb); } observe() {} disconnect() {} });
    drawDrill();
    const body = document.querySelector(".sd-body")!;
    const frame = () => {
      const { w, h } = box(body);
      act(() => observers.forEach((cb) => cb([{ contentBoxSize: [{ inlineSize: w, blockSize: h }] }] as unknown as ResizeObserverEntry[], {} as ResizeObserver)));
      return stageOf(body);
    };

    const sizes = Array.from({ length: 12 }, frame);

    expect(sizes.slice(-4)).toEqual(Array(4).fill(sizes.at(-1)));
    const { w, h } = box(body), stage = sizes.at(-1)!;
    expect([stage.w <= w, stage.h <= h]).toEqual([true, true]);
  });
});
