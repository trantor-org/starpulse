// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { detailOf, wholeOf } from "../../tests/taskViewFixtures";
import { NO_DERIVED } from "../../host/derive";
import { BOARD_DRAWN } from "../../shared/boardMark";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { loadTaskDialog } from "./taskDialog";
import { card } from "../../tests/cards";
import { mount } from "../../tests/mount";
import { spelled } from "../../tests/spelled";

vi.mock("../../render/boardFeed", () => ({ boardFeed: () => ({ start: () => {}, stop: () => {} }) }));
vi.mock("../../render/fonts", () => ({ loadFonts: async () => {}, loadLateFonts: async () => {} }));

// the calls of the mocks, in the order the renders made them: the modal's body, the board's layout and the board's cards
const drawn: string[] = [];
vi.mock("./start", async (actual) => {
  const start = await actual<typeof import("./start")>();
  return {
    ...start,
    startLane: vi.fn((...a: Parameters<typeof start.startLane>) => (drawn.push("card"), start.startLane(...a))),
  };
});
vi.mock("../../host/derive", async (actual) => {
  const model = await actual<typeof import("../../host/derive")>();
  return {
    ...model,
    layout: vi.fn((...a: Parameters<typeof model.layout>) => (drawn.push("layout"), model.layout(...a))),
  };
});
vi.mock("./TaskView", async (actual) => {
  const view = await actual<typeof import("./TaskView")>();
  return {
    ...view,
    TaskView: vi.fn((...a: Parameters<typeof view.TaskView>) => (drawn.push("modal"), view.TaskView(...a))),
  };
});

const hud = {
  cards: [card("TASK-1"), card("TASK-2"), card("TASK-3")],
  names: {},
  roles: LIFECYCLE_ROLES,
} as unknown as HudState;

let host: HTMLDivElement, root: Root;
const draw = (search: string, state: HudState = hud) => {
  history.replaceState(null, "", `/${search}`);
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() =>
    root.render(
      <Kanban
        hud={state}
        moves={moves}
        starts={new StartStore((async () => ({})) as never, moves)}
        compact={false}
        starMap={() => {}}
        searchSlot={null}
        outlineSlot={null}
      />,
    ),
  );
};

beforeAll(async () => void (await loadTaskDialog()));
beforeEach(() => {
  localStorage.clear();
  drawn.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok: false, status: 404, json: async () => spelled({}) })),
  );
  ({ host, root } = mount(null));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a Kanban opened on a direct task link", () => {
  it("draws the linked task's modal before any card of the board", () => {
    draw("?view=kanban&task=TASK-1");
    expect(drawn.indexOf("modal")).toBeGreaterThanOrEqual(0);
    expect(drawn.indexOf("card")).toBeGreaterThan(drawn.indexOf("modal"));
  });

  it("lays the board out only after the modal's first draw", () => {
    draw("?view=kanban&task=TASK-1");
    expect(drawn.indexOf("layout")).toBeGreaterThan(drawn.indexOf("modal"));
  });

  it("lays the board out only after the modal's draw when the snapshot lands once the page is up", () => {
    const early = { ...hud, cards: [], tree: null } as unknown as HudState;
    draw("?view=kanban&task=TASK-1", early);
    drawn.length = 0;
    draw("?view=kanban&task=TASK-1", { ...hud, tree: {} } as unknown as HudState);
    expect(drawn.indexOf("modal")).toBeGreaterThanOrEqual(0);
    expect(drawn.indexOf("layout")).toBeGreaterThan(drawn.indexOf("modal"));
    expect(host.querySelectorAll("#cols .card").length).toBe(3);
  });

  it("keeps the task in the address until the snapshot lands, then removes it with the modal open", () => {
    draw("?view=kanban&task=TASK-1", { ...hud, cards: [], tree: null } as unknown as HudState);
    expect(location.search).toBe("?view=kanban&task=TASK-1");
    draw("?view=kanban&task=TASK-1", { ...hud, tree: {} } as unknown as HudState);
    expect(location.search).toBe("?view=kanban");
    expect(host.querySelector(".mh")?.textContent).toContain("TASK-1");
  });

  it("still draws the whole board behind the modal", () => {
    draw("?view=kanban&task=TASK-1");
    expect(host.querySelectorAll("#cols .card").length).toBe(3);
  });

  it("draws the board's cards at once when the address names no task", () => {
    draw("?view=kanban");
    expect(drawn).not.toContain("modal");
    expect(drawn.includes("card")).toBe(true);
  });

  const record = {
    title: "An older task",
    status: "Done",
    priority: "",
    labels: [],
    milestone: "m-1",
    dependencies: [],
    description: "",
    plan: "",
    notes: "",
    acceptanceCriteria: [],
  };
  const answering = async (answer: object | null) => {
    const fetcher = vi.fn(async (_url: string) => ({
      ok: answer !== null,
      status: answer ? 200 : 404,
      json: async () => spelled(wholeOf(detailOf(answer ?? {}))),
    }));
    vi.stubGlobal("fetch", fetcher);
    draw("?view=kanban&task=TASK-9");
    await act(async () => {
      await new Promise((done) => setTimeout(done));
    });
    return fetcher.mock.calls.map(([url]) => url);
  };

  it("opens a Done task the snapshot leaves out from its record, and draws it no card", async () => {
    await answering(record);
    expect(host.querySelector(".mh")?.textContent).toContain("An older task");
    expect(host.querySelectorAll("#cols .card").length).toBe(3);
  });

  it("fills that modal from the one record read that found the task off the board, and reads the task no second time", async () => {
    const asked = await answering({ ...record, description: "the Detail's description" });
    expect(host.querySelector("[role=dialog]")?.getAttribute("aria-busy")).toBe("false");
    expect(host.querySelector(".mh")?.textContent).toContain("the Detail's description");
    expect(asked.filter((url) => /^\/(api\/v1\/(tasks|spend|milestones|docs)|graphql)/.test(url))).toEqual([
      "/api/v1/tasks/TASK-9/record",
      "/api/v1/spend?view=FULL&filter=taskId%3DTASK-9",
      "/api/v1/tasks/TASK-9/comments?pageSize=250",
    ]);
  });

  it("opens nothing for an id the board has no record of", async () => {
    await answering(null);
    expect(host.querySelector(".mh")).toBeNull();
  });

  it("opens nothing for a record off the board that is not Done", async () => {
    await answering({ ...record, status: "Ready" });
    expect(host.querySelector(".mh")).toBeNull();
  });
});

describe("a Kanban the page boots on", () => {
  afterEach(async () => {
    // the boot asks for the views' code, which would otherwise arrive once the file's page is gone
    await vi.dynamicImportSettled();
    document.querySelectorAll(".frame").forEach((el) => el.remove());
  });

  it("keeps the booted page unseen, its header drawn, until the cards are in it", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (f: FrameRequestCallback) => frames.push(f));
    const paint = () => frames.splice(0).forEach((f) => f(0));
    performance.clearMarks(BOARD_DRAWN);
    host.id = "root";
    for (const id of ["c", "tip", "panel", "crumb"])
      host.insertAdjacentHTML("beforebegin", `<div id="${id}" class="frame"></div>`);
    history.replaceState(null, "", "/?view=kanban");
    const { boot } = await import("../../boot");

    boot(() => draw("?view=kanban", { ...hud, cards: [], tree: null } as unknown as HudState));
    paint();
    expect(host.querySelector("header")).not.toBeNull();
    expect(host.style.visibility).toBe("hidden");

    draw("?view=kanban", { ...hud, derived: NO_DERIVED } as unknown as HudState);
    paint();
    expect(host.querySelectorAll("#cols .card").length).toBe(3);
    expect(host.style.visibility).toBe("");
  });
});
