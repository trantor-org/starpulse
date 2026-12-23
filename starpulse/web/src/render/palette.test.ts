// @vitest-environment jsdom
// The Star Map's colors are the chosen theme's tokens, and follow a change of theme without a reload.
import { describe, expect, it } from "vitest";
import { applyTheme } from "../features/admin/theme/apply";
import { BUILTIN, SLATE, build } from "../features/admin/theme/scheme";
import { ACT, DAG_COLOR, MACHINE, MUTED, drawing, rgba } from "./draw";
import { BOARD_COLOR, RAMP, REVIEW, boardRoles, tierColor, token } from "./palette";
import { RENAMED_ROLES } from "../features/kanban/rolesFixtures";
import { LIFECYCLE_ROLES } from "../tests/lifecycleRoles";
import type { Roles } from "../api";

/** The States a board draws for `roles`, each with the type it declares; done rests there, so it is served as final. */
const typed = (roles: Roles) =>
  (["initial", "ready", "waiting", "working", "review", "attention", "final"] as const).map((role) => ({
    id: roles[role]!,
    role,
  }));

/** Every fill a canvas call sets, in order, for the drawing primitives under test. */
function fills(draw: (d: ReturnType<typeof drawing>) => void) {
  const seen: string[] = [];
  const state: Record<string, unknown> = {};
  const cx = new Proxy(state, {
    get: (t, p: string) => (p in t ? t[p] : () => ({ width: 40 })),
    set: (t, p: string, v) => {
      if (p === "fillStyle") seen.push(String(v));
      t[p] = v;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
  draw(drawing({ cx, K: 1, ZS: 1, clock: 0, scale: 100, hover: null }));
  return seen;
}

describe("the Star Map palette", () => {
  it("starts on the StarPulse pack and Slate, before any theme is applied", () => {
    const { t } = build(BUILTIN.starpulse, SLATE);
    boardRoles(LIFECYCLE_ROLES, typed(LIFECYCLE_ROLES));
    expect([ACT, MUTED, DAG_COLOR.succeeded, BOARD_COLOR.done]).toEqual([t.run, t.slate, t.ok, t.ok]);
  });

  it("follows a theme applied later, in every export", () => {
    const { t } = build(BUILTIN.nord, SLATE);
    boardRoles(LIFECYCLE_ROLES, typed(LIFECYCLE_ROLES));
    applyTheme(t);
    expect([ACT, MUTED, MACHINE]).toEqual([t.run, t.slate, t.agent]);
    expect([DAG_COLOR.failed, DAG_COLOR.not_started]).toEqual([t.fail, t.track]);
    expect([BOARD_COLOR.ready, BOARD_COLOR.completed, RAMP[0], RAMP[RAMP.length - 1]]).toEqual([
      t.ready,
      t.faint,
      t.slate,
      t.ok,
    ]);
    expect(BOARD_COLOR.in_progress).toBe(MACHINE);
    expect([tierColor("deep"), tierColor("standard"), tierColor("")]).toEqual([
      t["agent-text"],
      t.waits,
      t["run-text"],
    ]);
  });

  it("colours a Board state by the point the snapshot says it holds, and forgets the last board's ids", () => {
    const { t } = build(BUILTIN.nord, SLATE);
    applyTheme(t);
    boardRoles(LIFECYCLE_ROLES, typed(LIFECYCLE_ROLES));
    boardRoles(RENAMED_ROLES, typed(RENAMED_ROLES));

    const { inbox, todo, parked, doing, checking, on_me, shipped, gone } = BOARD_COLOR;
    expect([inbox, todo, parked, doing, on_me, shipped, gone]).toEqual([
      t.slate,
      t.ready,
      t.run,
      t.agent,
      t.muted,
      t.ok,
      t.faint,
    ]);
    expect(checking).toBe(REVIEW);
    expect(BOARD_COLOR.ready).toBeUndefined();
  });

  it("leaves a waiting state slate when no type is declared for it, whatever the board waits on", () => {
    boardRoles(RENAMED_ROLES, [{ id: "parked", role: null }]);

    expect(BOARD_COLOR.parked).toBeUndefined();
  });

  it("colours two states of one declared type alike", () => {
    boardRoles(RENAMED_ROLES, [...typed(RENAMED_ROLES), { id: "queued", role: "ready" }, { id: "limbo", role: null }]);

    expect(BOARD_COLOR.queued).toBe(BOARD_COLOR.todo);
    expect(BOARD_COLOR.limbo).toBeUndefined();
  });

  it("draws a badge's backdrop and number from the theme's neutrals", () => {
    const { t } = build(BUILTIN.dracula ?? BUILTIN.nord, SLATE);
    applyTheme(t);
    const seen = fills((d) => d.badge({ x: 0, y: 0 }, [3], t.run));
    expect(seen).toContain(rgba(t.bg0, 0.96));
    expect(seen).toContain(t.ink);
    expect(token("ink")).toBe(t.ink);
  });
});
