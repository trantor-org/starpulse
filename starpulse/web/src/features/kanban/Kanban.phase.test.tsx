// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { beforeEach, describe, expect, it } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask, PhaseAt } from "./kanbanModel";
import { ago } from "../../shared/clock";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { card } from "../../tests/cards";
import { mount } from "../../tests/mount";

const NOW = Date.now() / 1000;
const track = ["build", "qa", "deliver", "review_fix"].map((id) => ({
  id,
  name: id,
  initial: id === "build",
  final: false,
}));
const BUILD: PhaseAt = { phase: "build", entered: NOW - 90, at: NOW - 30, track, skill: "tdd" };

const building = (id: string, extra: Partial<KanbanTask> = {}) =>
  card(id, "in_progress", { live: { machine: "harness", state: "active", at: NOW - 30 }, phase: BUILD, ...extra });

let host: HTMLDivElement, root: Root;
const draw = (cards: KanbanTask[]) => {
  const hud = {
    cards,
    names: { in_progress: "In progress", review: "Review" },
    roles: LIFECYCLE_ROLES,
  } as unknown as HudState;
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
        onQuery={() => {}}
      />,
    ),
  );
};
const on = (id: string) => host.querySelector<HTMLElement>(`.card[data-id=${id}]`)!;

beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, "", "/");
  ({ host, root } = mount(null));
});

describe("a working card's phase track", () => {
  it("names its phase and the skill it runs, and no step, over one station a phase with the marker at its own", () => {
    draw([building("TASK-1", { phase: { ...BUILD, phase: "deliver", skill: "deliver" } }), building("TASK-2")]);

    const ph = on("TASK-1").querySelector(".ph")!;
    expect([...ph.querySelectorAll(".st")].map((s) => [s.getAttribute("title"), s.className])).toEqual([
      ["build", "st past"],
      ["qa", "st past"],
      ["deliver", "st"],
      ["review_fix", "st"],
    ]);
    expect(ph.querySelector<HTMLElement>(".mk")!.style.left).toMatch(/^66\.6/);
    expect(on("TASK-2").querySelector(".ph .chain")!.textContent).toBe("build· tdd");
    expect(on("TASK-1").querySelector(".mach")).toBeNull();
  });

  it.each([
    ["deliver", "deliver", "deliver"],
    ["review_fix", "review-fix", "review fix"],
  ])("names %s once when its skill has its name, and marks it as the skill", (phase, skill, text) => {
    draw([building("TASK-1", { phase: { ...BUILD, phase, skill } })]);

    expect(on("TASK-1").querySelector(".ph .chain")!.textContent).toBe(text);
    expect(on("TASK-1").querySelector(".ph .chain b.skill")!.textContent).toBe(text);
  });

  it("names no skill for a phase that runs none", () => {
    draw([building("TASK-1", { phase: { ...BUILD, skill: undefined } })]);

    expect(on("TASK-1").querySelector(".ph .chain")!.textContent).toBe("build");
    expect(on("TASK-1").querySelector(".ph .skill")).toBeNull();
  });

  it("heats the track by its phase, not by a newer session in another machine, and draws no time on the line", () => {
    draw([
      building("TASK-5", {
        live: { machine: "harness", state: "stopped", at: NOW },
        phase: { ...BUILD, at: NOW - 3600 },
      }),
    ]);

    const ph = on("TASK-5").querySelector(".ph")!;
    expect(ph.querySelector(".mk.hot")).toBeNull();
    expect(ph.textContent).not.toContain(ago(3600));
  });

  it("streaks the marker's glide to a new phase, and back to an earlier one", () => {
    draw([building("TASK-3")]);
    expect(on("TASK-3").querySelector(".ph .sk")).toBeNull();
    draw([building("TASK-3", { phase: { ...BUILD, phase: "qa", skill: "qa" } })]);
    expect(on("TASK-3").querySelector(".ph .sk")!.className).toBe("sk");
    draw([building("TASK-3")]);
    expect(on("TASK-3").querySelector(".ph .sk")!.className).toBe("sk back");
  });

  it("draws the track with no machine line read, as the phase is the card's own", () => {
    draw([building("TASK-9", { live: null })]);

    expect(on("TASK-9").querySelector(".ph .chain")!.textContent).toBe("build· tdd");
  });

  it("keeps the harness line for a card in no phase, or outside In Progress", () => {
    draw([building("TASK-4", { phase: null }), building("TASK-5", { lane: "review" })]);

    expect(on("TASK-4").querySelector(".ph")).toBeNull();
    expect(on("TASK-4").querySelector(".mach")!.textContent).toContain("harness");
    expect(on("TASK-5").querySelector(".ph")).toBeNull();
  });
});
