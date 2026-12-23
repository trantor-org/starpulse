import { describe, expect, it } from "vitest";
import {
  glideStarts,
  hits,
  ledgerTop,
  reach,
  type LedgerFrame,
  type LedgerLabel,
  type LedgerMachine,
  type LedgerTop,
} from "./machineLedger";
import { held } from "../../tests/ledgerOf";

// The live In Progress machine: one spine, Checkpointed reachable straight from Worktree ready or through Red proven.
const ids = [
  "start",
  "worktree_ready",
  "red_proven",
  "green",
  "checkpointed",
  "docs_reconciled",
  "lint_green",
  "committed",
  "pushed",
  "pr_opened",
  "pr_ready",
  "review_recorded",
  "needs_attention",
];
const name = (id: string) => id.replace(/^./, (c) => c.toUpperCase()).replace(/_/g, " ");
const edges = [
  "start>worktree_ready",
  "worktree_ready>red_proven",
  "worktree_ready>checkpointed",
  "red_proven>green",
  "green>checkpointed",
  "checkpointed>docs_reconciled",
  "docs_reconciled>lint_green",
  "lint_green>committed",
  "committed>pushed",
  "pushed>pr_opened",
  "pr_opened>needs_attention",
  "pr_opened>pr_ready",
  "pr_ready>review_recorded",
];
const TASKS = { worktree_ready: 9, checkpointed: 27, docs_reconciled: 9, lint_green: 2, pushed: 6, pr_opened: 29 };

/** The machine, with `fan` states on one level after Worktree ready (the live shape at 2, a wider branch beyond it), each rejoining at Checkpointed. */
function machine(fan = 2): LedgerMachine {
  const extra = ["spike_run", "repro_written", "design_asked", "deps_pinned", "spec_drafted", "data_migrated"].slice(
    0,
    Math.max(0, fan - 2),
  );
  const all = [...ids.slice(0, 4), ...extra, ...ids.slice(4)];
  return held({
    states: all.map((id) => ({
      id,
      name: name(id),
      initial: id === "start",
      final: id === "review_recorded" || id === "needs_attention",
    })),
    transitions: [...edges, ...extra.flatMap((x) => [`worktree_ready>${x}`, `${x}>checkpointed`])].map((e) => {
      const [source, target] = e.split(">");
      return { source, target, event: target.toUpperCase() };
    }),
    tasks: TASKS,
    entered: ["pr_opened", "worktree_ready"],
  });
}
const frame = (scale: number, W = 1350, H = 900): LedgerFrame => ({
  W,
  H,
  scale,
  measure: (s, px) => s.length * (px * 0.56 + 0.6),
});

describe("the machine ledger's top", () => {
  it.each([100, 125])("takes half again its natural height at %i% text, short of 60% of the view", (scale) => {
    const f = frame(scale),
      top = ledgerTop(machine(), f);
    expect(top.natural).toBeGreaterThan(0);
    expect(top.hdrB).toBeCloseTo(top.natural * 1.5, 5);
    expect(top.hdrB).toBeLessThan(f.H * 0.6);
  });

  it("stops at 60% of the view when half again its height would pass it", () => {
    const natural = ledgerTop(machine(), frame(100)).natural,
      H = Math.round(natural / 0.48),
      top = ledgerTop(machine(), frame(100, 1350, H));
    expect(top.hdrB).toBeGreaterThan(top.natural);
    expect(top.hdrB).toBeLessThan(top.natural * 1.5);
    expect(top.hdrB).toBeCloseTo(H * 0.6, 5);
  });

  it.each([100, 125, 150])(
    "keeps the height of a two-way branch at %i% text when the branch fans six ways, its states packed apart",
    (scale) => {
      const f = frame(scale, 1600),
        two = ledgerTop(machine(2), f),
        six = ledgerTop(machine(6), f);
      expect(six.hdrB).toBeCloseTo(two.hdrB, 5);
      for (const a of six.nodes)
        for (const b of six.nodes)
          if (a !== b && a.x === b.x) expect(Math.abs(a.y - b.y)).toBeGreaterThanOrEqual(a.r + b.r + 4);
      named(six, f);
    },
  );

  it.each([100, 125, 150])(
    "spreads a six-way fan at %i% text over the top's whole height, its states three radii apart, beside the names",
    (scale) => {
      for (const W of [1100, 1600]) {
        const f = { ...frame(scale, W), inset: 40 * (scale / 100) },
          two = ledgerTop(machine(2), f),
          six = ledgerTop(machine(6), f);
        const col = six.nodes.filter((n) => six.nodes.filter((o) => o.x === n.x).length >= 3).sort((a, b) => a.y - b.y);
        expect(six.hdrB).toBeCloseTo(two.hdrB, 5);
        for (let i = 1; i < col.length; i++) expect(col[i].y - col[i - 1].y).toBeGreaterThanOrEqual(3 * col[i].r);
        expect(col[0].y - col[0].orbit).toBeGreaterThanOrEqual(f.inset);
        expect(col[col.length - 1].y + col[col.length - 1].orbit).toBeLessThanOrEqual(six.hdrB);
        named(six, f);
      }
    },
  );

  it("lays every state in the same place whatever tasks sit on it, and every name too while the orbits keep to their room", () => {
    const f = frame(125, 1600),
      still = ledgerTop({ ...machine(6), tasks: {} }, f);
    const moves: Record<string, number>[] = [
      { start: 29 },
      { start: 1 },
      { ...TASKS, pr_opened: 28, pr_ready: 1 },
      { spike_run: 4, checkpointed: 40 },
    ];
    for (const tasks of moves) {
      const moved = ledgerTop({ ...machine(6), tasks }, f);
      expect(moved.hdrB).toBe(still.hdrB);
      expect(moved.nodes.map(({ id, x, y, r }) => ({ id, x, y, r }))).toEqual(
        still.nodes.map(({ id, x, y, r }) => ({ id, x, y, r })),
      );
      if (Object.values(tasks).every((n) => n <= 29)) expect(moved.labels).toEqual(still.labels);
    }
  });

  it.each([100, 125, 150])(
    "draws every state large enough to click at %i% text, with less sky between neighbours than a state is wide twice over",
    (scale) => {
      const f = frame(scale, 1100),
        top = ledgerTop(machine(2), f),
        gs = Math.sqrt(scale / 100),
        spine = top.nodes.filter((n) => n.y === top.nodes[0].y).sort((a, b) => a.x - b.x);
      for (const n of top.nodes) expect(n.r).toBeGreaterThanOrEqual(15 * gs);
      for (let i = 1; i < spine.length; i++)
        expect(spine[i].x - spine[i - 1].x - spine[i].r - spine[i - 1].r).toBeLessThan(4 * spine[i].r);
    },
  );

  it("is never shorter than its natural height, even where that passes 60% of the view", () => {
    const top = ledgerTop(machine(6), frame(150, 1350, 640));
    expect(top.natural).toBeGreaterThan(640 * 0.6);
    expect(top.hdrB).toBe(top.natural);
  });
});

const box = (l: LedgerLabel) => ({ x0: l.x, x1: l.x + l.w, y0: l.y, y1: l.y + l.h });
const apart = (a: ReturnType<typeof box>, b: ReturnType<typeof box>) =>
  a.x1 <= b.x0 || b.x1 <= a.x0 || a.y1 <= b.y0 || b.y1 <= a.y0;
/** What the placer promises at any text size: every state named once, inside the top and the lane, over no other name and no state's tasks. */
function named(top: LedgerTop, f: LedgerFrame, every = true) {
  if (every) expect(top.labels.map((l) => l.id).sort()).toEqual(top.nodes.map((n) => n.id).sort());
  for (const l of top.labels) {
    expect(l.x).toBeGreaterThanOrEqual(0);
    expect(l.x + l.w).toBeLessThanOrEqual(f.W);
    expect(l.y).toBeGreaterThanOrEqual(0);
    expect(l.y + l.h).toBeLessThanOrEqual(top.hdrB);
    expect(l.x).toBeGreaterThanOrEqual(top.metaX + top.metaW);
    for (const o of top.labels) if (o !== l) expect(apart(box(l), box(o))).toBe(true);
    for (const n of top.nodes) {
      const dx = Math.max(box(l).x0 - n.x, 0, n.x - box(l).x1),
        dy = Math.max(box(l).y0 - n.y, 0, n.y - box(l).y1);
      expect(Math.hypot(dx, dy)).toBeGreaterThanOrEqual(n.orbit);
    }
  }
}

describe("the machine ledger's state names", () => {
  it.each([100, 125, 150])(
    "names every state at %i% text on the 1100 px canvas a 1600 px window leaves, and wider, with and without a six-way branch",
    (scale) => {
      for (const W of [1100, 1350, 1600]) {
        for (const fan of [2, 6]) {
          const f = frame(scale, W),
            top = ledgerTop(machine(fan), f);
          named(top, f);
        }
      }
    },
  );

  it("never overprints on a narrow view: the names it cannot place wait for the hover", () => {
    const f = frame(150, 1000),
      top = ledgerTop(machine(6), f);
    expect(top.labels.length).toBeGreaterThan(top.nodes.length / 2);
    named(top, f, false);
  });

  it("leaves a name with no spot clear of a large orbit to the hover, rather than print it over dots", () => {
    const f = frame(100, 1100, 1000),
      top = ledgerTop({ ...machine(), tasks: { ...TASKS, checkpointed: 247 } }, f);
    expect(top.labels.map((l) => l.id)).not.toContain("docs_reconciled");
    named(top, f, false);
  });

  it("names a column of three or more states beside it, each on its own side of its state", () => {
    const f = frame(100),
      top = ledgerTop(machine(6), f),
      col = top.nodes.filter((n) => top.nodes.filter((o) => o.x === n.x).length >= 3);
    expect(col.length).toBeGreaterThanOrEqual(3);
    for (const n of col) {
      const l = top.labels.find((q) => q.id === n.id)!;
      expect(l.tier).toBe(0);
      expect(Math.abs(l.y + l.h / 2 - n.y)).toBeLessThan(l.h / 2);
      expect(l.x >= n.x + n.orbit || l.x + l.w <= n.x - n.orbit).toBe(true);
    }
  });

  it("gives a crowded name a second or third tier on a hairline from its state", () => {
    const f = frame(150),
      top = ledgerTop(machine(2), f),
      tiered = top.labels.filter((l) => l.tier > 0);
    expect(tiered.length).toBeGreaterThan(0);
    for (const l of tiered) expect(l.lead).not.toBeNull();
  });
});

describe("the machine ledger's state names beside a large orbit", () => {
  it.each(ids.flatMap((busy) => [100, 247].map((n) => [busy, n] as const)))(
    "keeps the name of %s holding %i tasks, and its neighbors', off every task dot",
    (busy, count) => {
      const f = frame(100, 1600, 1000),
        m = { ...machine(), tasks: { ...TASKS, [busy]: count } },
        top = ledgerTop(m, f);
      const near = edges
        .map((e) => e.split(">"))
        .filter((e) => e.includes(busy))
        .flat();
      for (const id of new Set([busy, ...near])) {
        const l = top.labels.find((q) => q.id === id)!;
        expect(l, `${id} has a name`).toBeDefined();
        for (const n of top.nodes) {
          const dots = { x: n.x, y: n.y, r: reach(n.r, m.tasks[n.id as keyof typeof m.tasks] ?? 0, f.scale) };
          expect(hits(box(l), dots), `${id} over the dots of ${n.id}`).toBe(false);
        }
      }
    },
  );
});

describe("the machine ledger under the page's own chrome", () => {
  it("names every state clear of the boxes the page draws over the canvas, and starts its header below them", () => {
    const free = ledgerTop(machine(6), frame(125, 1600)),
      at = [...free.labels].sort((a, b) => a.y - b.y)[0];
    const chrome = { x0: at.x - 4, y0: at.y - 2, x1: at.x + at.w + 4, y1: at.y + at.h + 2 };
    const top = ledgerTop(machine(6), { ...frame(125, 1600), avoid: [chrome], inset: 56 });
    expect(top.labels).toHaveLength(top.nodes.length);
    for (const l of top.labels) expect(apart(box(l), chrome)).toBe(true);
    expect(top.metaT).toBe(56);
  });
});

describe("a machine opened from a row", () => {
  const small = (): LedgerMachine =>
    held({
      states: ["a", "b"].map((id, i) => ({ id, name: id, initial: !i, final: !!i })),
      transitions: [{ source: "a", target: "b", event: "B" }],
      tasks: {},
      entered: [],
    });

  it.each([100, 125, 150])(
    "takes the height it is told to match at %i% text, however short its own flow is, its states kept inside",
    (scale) => {
      const f = frame(scale),
        tall = ledgerTop(machine(), f).hdrB,
        own = ledgerTop(small(), f);
      const top = ledgerTop(small(), { ...f, height: tall });

      expect(own.hdrB).toBeLessThan(tall);
      expect(top.hdrB).toBe(tall);
      for (const n of top.nodes) expect([n.y > 0, n.y < tall]).toEqual([true, true]);
    },
  );

  it("keeps its own height when its flow is taller than the one it matches", () => {
    const f = frame(100),
      own = ledgerTop(machine(6), f).hdrB;
    expect(ledgerTop(machine(6), { ...f, height: own - 40 }).hdrB).toBe(own);
  });
});

const columns = (top: LedgerTop) => [...new Set(top.nodes.map((n) => n.x))].sort((a, b) => a - b);

describe("the machine ledger's filled columns", () => {
  it.each([100, 125, 150])(
    "stands its last column at xEnd, a name's width short of the right edge, at %i% text",
    (scale) => {
      const top = ledgerTop(machine(), frame(scale)),
        cols = columns(top);

      expect(top.xEnd).toBeLessThan(top.x1);
      expect(cols[cols.length - 1]).toBeCloseTo(top.xEnd, 5);
      expect(top.x1 - top.xEnd).toBeGreaterThan(110);
    },
  );

  it("spreads the columns across x0 to xEnd, the unnamed gaps all as wide as each other", () => {
    const top = ledgerTop(machine(), frame(100)),
      cols = columns(top),
      gaps = cols.slice(1).map((x, i) => x - cols[i]);

    expect(cols[0]).toBeCloseTo(top.x0, 5);
    for (const g of gaps) expect(g).toBeCloseTo(gaps[0], 5);
  });

  it("holds the gaps beside a wide column at what its names need and lifts every other gap to one level", () => {
    const top = ledgerTop(machine(4), frame(100)),
      cols = columns(top),
      gaps = cols.slice(1).map((x, i) => x - cols[i]);
    const wide = cols.findIndex((x) => top.nodes.filter((n) => n.x === x).length >= 3),
      level = Math.min(...gaps);

    expect(cols[cols.length - 1]).toBeCloseTo(top.xEnd, 5);
    gaps.forEach((g, i) => {
      if (i === wide - 1 || i === wide) expect(g).toBeGreaterThan(level + 1);
      else expect(g).toBeCloseTo(level, 5);
    });
  });

  it("ends a state-free machine at xEnd 0", () => {
    expect(ledgerTop({ states: [], ledger: {}, tasks: {}, entered: [] }, frame(100)).xEnd).toBe(0);
  });
});

describe("a dot's glide between columns", () => {
  it("starts each move when it lands, or when the glide before it ends", () => {
    const starts = glideStarts([
      { at: 10, dur: 4 },
      { at: 11, dur: 2 },
      { at: 30, dur: 3 },
      { at: 30.5, dur: 1 },
    ]);

    expect(starts).toEqual([10, 14, 30, 33]);
  });

  it("starts no move before it landed", () => {
    expect(
      glideStarts([
        { at: 5, dur: 1 },
        { at: 9, dur: 1 },
      ]),
    ).toEqual([5, 9]);
  });

  it("has nothing to start for no moves", () => {
    expect(glideStarts([])).toEqual([]);
  });
});
