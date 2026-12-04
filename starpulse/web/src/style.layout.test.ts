import { describe, expect, it } from "vitest";
import css from "./style.css?raw";

const rule = (sel: string) => css.split("\n").find((l) => l.startsWith(`${sel} {`)) ?? "";

describe("the page's fixed layout", () => {
  it("paints the Star Map canvas between the navigator and the rail before the renderer sizes it, so the first load shifts nothing", () => {
    expect(rule("#c")).toContain("left: var(--nav)");
    expect(rule("#c")).toContain("right: var(--rail)");
    expect(rule("#c")).toContain("height: 100%");
  });

  it("paints the In Progress drill-in's sky edge to edge between the navigator and the rail, with no inset band around the stage", () => {
    expect(rule("#sd")).toContain("left: var(--nav)");
    expect(rule("#sd")).toContain("right: var(--rail)");
    expect(rule("#sd")).toMatch(/padding: 0;/);
    expect(rule("#sd")).toContain("radial-gradient(");
    expect(rule("#sd header")).toContain("padding-inline: 20px");
  });

  it("collapses the navigator and rail under a phone-width viewport, so the canvas keeps a positive width", () => {
    const at = css.indexOf("@media (max-width: 900px) {");
    expect(at).toBeGreaterThan(-1);
    const phone = css.slice(at, css.indexOf("\n}", at));
    expect(phone).toContain("--nav: 0px");
    expect(phone).toContain("--rail: 0px");
    expect(phone).toMatch(/#nav, #rail \{ display: none/);
  });

  it("never scrolls the navigator: its cards give up height first and each scrolls its body in the page's scrollbar style", () => {
    const scrollBox = css.split("\n").find((l) => l.includes("#nav .card .body") && l.endsWith("{")) ?? "";

    expect(css).toMatch(/aside \{[^}]*overflow: hidden/);
    expect(rule("#nav .card")).toMatch(/flex: 0 1 auto; min-height: 0/);
    expect(scrollBox).toContain("#nav .matches");
    expect(css).toMatch(/#nav \.card \.body[^{]*\{\s*overflow-x: hidden; overflow-y: auto; scrollbar-width: thin/);
  });

  it("peeks a stack's edges uniformly: each the same step narrower and lower, each under the one above it", () => {
    const edge = css.slice(css.indexOf("#kb .stack > .edge {"), css.indexOf("}", css.indexOf("#kb .stack > .edge {")));
    expect(edge).toContain("left: calc((var(--i) + 1) * 6px)");
    expect(edge).toContain("right: calc((var(--i) + 1) * 6px)");
    expect(edge).toContain("bottom: calc(var(--peek) - (var(--i) + 1) * 5px)");
    expect(edge).toContain("z-index: calc(-1 - var(--i))");
  });
});

describe("switching views under load", () => {
  const block = (sel: string) => css.slice(css.indexOf(`${sel} {`), css.indexOf("}", css.indexOf(`${sel} {`)));

  it("draws the navigator and rail as flat glass: a backdrop blur recomposites both on every frame of a switch", () => {
    expect(block("aside")).toContain("background:");
    expect(block("aside")).not.toContain("backdrop-filter");
  });

  it("skips the Kanban cards scrolled out of sight, so showing the view styles and paints only what is on screen", () => {
    expect(css).toMatch(/#kb \.card \{[^}]*content-visibility: auto; contain-intrinsic-size: auto \d+px/);
  });

  it("keeps a Kanban column's width when its scrollbar comes and goes, as an unstacked stack overflows it", () => {
    expect(block("#kb .col .body")).toContain("scrollbar-gutter: stable");
  });

  it("takes a scrolling column's cards out of hit-testing, so cards passing under a still pointer do not hover", () => {
    expect(block("#kb .col .body.scrolling .card")).toContain("pointer-events: none");
  });

  it("keeps a column's header its height when a chain lights its badge, whatever font draws the chain glyph", () => {
    expect(block("#kb .col h2 .cc")).toContain("line-height: 0");
  });

  it("keeps the navigator search's Matches as wide when they overflow as when they fit, and takes a scrolling list's rows out of hit-testing", () => {
    expect(block("#nav .matches")).toContain("scrollbar-gutter: stable");
    expect(block("#nav .matches.scrolling .hit")).toContain("pointer-events: none");
  });
});

describe("the start question", () => {
  it("reuses the task modal's section heading and buttons rather than drawing its own", () => {
    expect(css).toMatch(/#kbm \.ask \.sh, #kbm \.tv \.sh \{/);
    expect(css).toMatch(/#kbm \.tvhead \.startbtn, #kbm \.ask \.startbtn \{/);
    expect(css).toMatch(/#kbm \.tv \.cancelbtn, #kbm \.tv \.savebtn, #kbm \.ask \.afoot \.manual, #kbm \.ask \.afoot \.cancel \{/);
    expect(css).not.toContain("#kbm .ask .afoot .startbtn {");
  });
});

describe("the Jobs view at a larger text size", () => {
  it("grows a row's step strip and its status star with the text", () => {
    expect(css).toContain("svg.dstrip:not(.big) { height: calc(20px * var(--fs)); }");
    expect(css).toMatch(/\.orb \{[^}]*width: calc\(20px \* var\(--fs\)\); height: calc\(20px \* var\(--fs\)\)/);
  });

  it("caps the runner link at a third of the row and lets its label wrap, so a name keeps its room on a phone at 150%", () => {
    expect(css).toContain("--lw: min(calc(132px * var(--fs)), 34%)");
    expect(/#dg a\.runin\.edge \{[^}]*white-space: nowrap/.test(css)).toBe(false);
  });
});

describe("the Jobs view at rest", () => {
  it("streams links only in a Processing row, the row the keyboard rests on and in the open DAG's chart: stroke-dashoffset repaints every frame", () => {
    const streams = css.split("\n").filter((l) => l.includes("animation: dag-stream"));
    expect(streams).toEqual([
      "@media (prefers-reduced-motion: no-preference) { #dg :is(.drow:is([data-pane=processing], :focus-visible), .dgm) svg.dstrip path.link { animation: dag-stream .42s linear infinite; } }",
    ]);
  });
});

describe("the Admin view's Autopilot card", () => {
  it("wraps the next pick's reason under a long title, so a larger text size grows the card instead of clipping it", () => {
    expect(rule("#admin .ap .nx")).toContain("flex-wrap: wrap");
    expect(css).not.toContain("#kb .ap");
  });

  it("sets its meters at most two to a row and one to a row once a meter's text outgrows half the column, so no phone, tablet or text size scrolls the card sideways", () => {
    expect(rule("#admin .ap .dims")).toContain("repeat(auto-fit, minmax(min(100%, max(calc(100px * var(--fs)), calc(50% - 9px))), 1fr))");
    expect(rule("#admin .ap .dm .r")).toContain("flex-wrap: wrap");
  });

  it("lines its meters up whatever their level: the Admin saved message's .ok margin does not push a meter under its level 'ok' down", () => {
    expect(rule("#admin .ok")).toContain("margin-top: 8px");
    expect(rule("#admin .ap .dm")).toContain("margin-top: 0");
  });

  it("stacks a setting's name over its control once the card is too narrow for both at the current text size, so its buttons never squeeze their labels onto two lines", () => {
    expect(rule("#admin .ap .row")).toContain("display: flex; flex-wrap: wrap");
    expect(rule("#admin .ap .row > :first-child")).toContain("flex: 2 1 calc(150px * var(--fs))");
    expect(rule("#admin .ap .row > :last-child")).toContain("flex: 3 1 calc(220px * var(--fs))");
  });

  it("dims the meters and the count in flight while paused", () => {
    expect(rule("#admin .ap.off :is(.dims, .inflight)")).toContain("opacity: .45");
  });
});

describe("the status dot", () => {
  it("pulses while the stream is down and coming back, and holds still under reduced motion", () => {
    expect(rule("#nav .dot.wait")).toContain("animation: ap-go");
    expect(css).toMatch(/@media \(prefers-reduced-motion: reduce\) \{ #nav \.dot\.wait \{ animation: none; \} \}/);
  });

  it("glows red once the stream is lost, as it glows green when live", () => {
    expect(css).toMatch(/#nav \.dot\.off \{[^}]*box-shadow: 0 0 8px var\(--fail\)/);
  });
});

describe("the Admin page at phone width", () => {
  it("lets a long Next batch value break and the grid cell shrink, so the row holds it", () => {
    const phone = css.slice(css.lastIndexOf("@media (max-width: 900px)"));
    expect(phone).toMatch(/#admin \.row\.fw-block > \* \{[^}]*min-width: 0/);
    expect(phone).toMatch(/#admin \.fw-next li \{[^}]*overflow-wrap: anywhere/);
  });
});

describe("the Kanban Start session dialog at phone width", () => {
  const phone = css.slice(css.lastIndexOf("@media (max-width: 900px)"));

  it("takes the page's side margins and lets its answers wrap onto a second row, so none ends past the screen", () => {
    expect(phone).toMatch(/#kbm \.modal\.ask \{[^}]*width: calc\(100vw - 2 \* var\(--pm\)\)/);
    expect(phone).toMatch(/#kbm \.ask \.afoot \{[^}]*flex-wrap: wrap/);
  });

  it("tightens its padding, grid gap and choice buttons and lifts the 80vh cap, so the label/value grid and every answer fit the screen at the largest text size", () => {
    expect(phone).toMatch(/#kbm \.modal\.ask \{[^}]*max-height: calc\(100dvh - 2 \* var\(--pm\)\)/);
    expect(phone).toMatch(/#kbm \.ask \.opt \{[^}]*column-gap: 10px/);
    expect(phone).toMatch(/#kbm \.ask \.seg button \{[^}]*padding: 2px 9px/);
    expect(rule("#kbm .ask .opt")).toContain("grid-template-columns: max-content minmax(0, 1fr)");
  });

  it("keeps the desktop dialog as it was: 560px, its answers on one row", () => {
    expect(rule("#kbm .modal.ask")).toContain("width: min(560px, calc(100vw - 40px))");
    expect(rule("#kbm .ask .afoot")).not.toContain("flex-wrap");
  });

  it("never breaks an answer's label", () => {
    expect(rule("#kbm .ask .afoot :is(.cancel, .manual, .startbtn)")).toContain("white-space: nowrap");
  });
});

describe("the Kanban board's lane width", () => {
  const px = (value: string | undefined) => Number(value?.replace("px", ""));
  const min = px(/#kb #cols \{[^}]*--lane-min: calc\((\d+px) \* var\(--fs\)\)/.exec(css)?.[1]);
  const gap = px(/#kb #cols \{[^}]*--lane-gap: (\d+px)/.exec(css)?.[1]);
  const need = (lanes: number) => lanes * min + (lanes - 1) * gap;

  it("sizes each lane as a minmax of its minimum and an even share, scrolling sideways, with no four-up clamp", () => {
    const cols = rule("#kb #cols");
    expect(cols).toContain("grid-template-columns: repeat(var(--cols, 6), minmax(var(--lane-min), 1fr))");
    expect(cols).toContain("overflow-x: auto");
    expect(cols).not.toMatch(/lane-four|lanes-in-view|clamp\(/);
    expect(cols).not.toContain("scrollbar-gutter");
  });

  it("fits all seven lanes (six open lanes and Archived) in a 2900px board with slack for a scrollbar and gap rounding", () => {
    expect(need(7)).toBeLessThanOrEqual(2900 - 100);
  });

  it("scrolls a 1700px board: four lanes fit at the minimum, seven do not", () => {
    expect(need(4)).toBeLessThanOrEqual(1700);
    expect(need(5)).toBeGreaterThan(1700);
    expect(need(6)).toBeGreaterThan(1700);
  });
});

describe("the sidebars at large text (TASK-15344)", () => {
  it("wraps the navigator's clock line instead of cutting it with an ellipsis", () => {
    expect(rule("#nav .sub")).not.toContain("text-overflow");
    expect(rule("#nav .sub")).not.toContain("nowrap");
  });

  it("lets Recent take the whole right rail", () => {
    expect(rule("#rail .recent")).toContain("flex: 1 1 auto");
    expect(rule("#rail .recent")).not.toMatch(/(^|[\s{;])height:/);
  });
});

describe("the archive confirm on a narrow screen at large text (TASK-18868)", () => {
  it("keeps the task id whole by moving both buttons to their own line together", () => {
    expect(rule("#efa .acts button")).toContain("white-space: nowrap");
    expect(rule("#efa .row:has(.acts)")).toContain("flex-wrap: wrap");
    expect(rule("#efa .acts")).toContain("justify-content: flex-end");
  });

  it("breaks a long unbroken title instead of cutting it", () => {
    expect(rule("#efa .box:not(:has(.rules)) .k")).toContain("overflow-wrap: anywhere");
  });

  it("stays within the viewport and scrolls, with a reason field that grows with the text", () => {
    expect(rule("#efa .box")).toContain("max-height: calc(100dvh - 40px)");
    expect(css).toMatch(/, #efa \.box:not\(:has\(\.rules\)\) \{[^}]*overflow-y: auto/);
    expect(rule("#efa textarea")).toContain("min-height: calc(66px * var(--fs))");
  });
});
