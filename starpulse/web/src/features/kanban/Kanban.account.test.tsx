// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import { Kept } from "../../shared/Kept";
import type { AccountV1 } from "../../api";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { TaskView } from "./TaskView";
import { card } from "../../tests/cards";
import { mount } from "../../tests/mount";
import { props } from "../../tests/taskViewFixtures";
import { said, spelled } from "../../tests/spelled";

const SECOND = {
  name: "second",
  harness: "claude-code",
  liveSessions: 0,
  state: "down",
  downReason: "SSH connection refused",
  downSince: Date.parse("2026-01-02T14:31:00Z") / 1000, // 07:31 in Arizona
} as AccountV1;

let host: HTMLDivElement, root: Root;
/** The writes asked of the server, and what answers the next one. */
let writes: string[], answer: (url: string) => { status: number; body: object };
let held: string[];

/** The board with every held Task on the down account, or on one that is up once `moved`. */
const draw = ({
  moved = false,
  shown = true,
  clock = "24" as "24" | "12",
  over = {} as Record<string, Partial<KanbanTask>>,
} = {}) => {
  const downAccount = moved ? undefined : SECOND;
  const cards: KanbanTask[] = held.map((id) => card(id, "in_progress", { assignee: id, downAccount, ...over[id] }));
  const hud = { cards, names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() =>
    root.render(
      <Kept on={shown}>
        <Kanban
          hud={hud}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          clock={clock}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
          onQuery={() => {}}
        />
      </Kept>,
    ),
  );
};
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((b) => b.textContent === name) as HTMLButtonElement;
const click = (name: string) => act(async () => button(name).click());
const press = (key: string) => act(async () => void dispatchEvent(new KeyboardEvent("keydown", { key })));
const strip = () => host.querySelector(".strip");
const box = () => document.querySelector("#efa");
const refusal = (message: string) => ({ status: 409, body: { error: { message } } });

beforeEach(() => {
  ({ host, root } = mount(null));
  held = ["TASK-1", "TASK-2", "TASK-3", "TASK-4"];
  writes = [];
  answer = () => ({ status: 200, body: {} });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/v1/accountPick")
        return { ok: true, status: 200, json: async () => ({ rule: said("closestRefresh"), target: "" }) };
      if (init?.method === "POST") writes.push(url);
      const { status, body } = answer(url);
      return { ok: status < 300, status, json: async () => body };
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const waiting = { lane: "waiting" };
const frozen = { frozen: { by: "operator", reason: "held for the new host" } as KanbanTask["frozen"] };

describe("a down account's strip", () => {
  it("asks before it switches, and Cancel or Esc moves nothing and returns focus to the button", async () => {
    draw();
    button("Switch to another account").focus();
    await click("Switch to another account");

    expect(box()?.textContent).toContain("Switch 4 Tasks to another account?");
    expect(box()?.textContent).toContain("Account second is down · SSH connection refused · since 07:31");
    expect(box()?.textContent).toContain("on the account Admin's rule picks: Closest refresh.");
    expect(box()?.textContent).toContain("Work their sessions had not pushed stays on second's machine");
    expect(document.activeElement).toBe(button("Cancel"));

    await click("Cancel");
    expect(box()).toBeNull();
    expect(document.activeElement).toBe(button("Switch to another account"));

    await click("Switch to another account");
    await press("Escape");
    expect(box()).toBeNull();
    expect(writes).toEqual([]);
  });

  it("leaves Waiting and frozen Tasks out of the switch, and still counts them on the strip", async () => {
    draw({ over: { "TASK-1": waiting, "TASK-3": frozen } });
    expect(strip()?.textContent).toContain("4 Tasks");

    await click("Switch to another account");
    expect(box()?.textContent).toContain("Switch 2 Tasks to another account?");
    await click("Switch 2 Tasks");

    expect(writes).toEqual(["/api/v1/tasks/TASK-2:switchAccount", "/api/v1/tasks/TASK-4:switchAccount"]);
  });

  it("offers only a reconnect when every Task is Waiting or frozen", () => {
    held = ["TASK-1", "TASK-2"];
    draw({ over: { "TASK-1": waiting, "TASK-2": frozen } });

    expect(button("Switch to another account")).toBeUndefined();
    expect(button("Try to reconnect")).toBeDefined();
  });

  it.each([
    [2, "Switched 2 of 4 Tasks. 2 not switched: no other account has room"],
    [0, "No Task switched: no other account has room"],
  ])("moves one Task at a time and stops at the first refusal after %i", async (room, said) => {
    let moved = 0;
    answer = () => (moved++ < room ? { status: 200, body: {} } : refusal("no other account has room"));
    draw();

    await click("Switch to another account");
    await click("Switch 4 Tasks");

    expect(writes).toEqual(held.slice(0, room + 1).map((id) => `/api/v1/tasks/${id}:switchAccount`));
    expect(strip()?.textContent).toContain(said);
  });

  it("says Switching… with both buttons off while a Task moves", async () => {
    let finish = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) =>
        url.endsWith(":switchAccount")
          ? new Promise((done) => (finish = () => done({ ok: true, status: 200, json: async () => ({}) })))
          : Promise.resolve({ ok: true, status: 200, json: async () => ({ rule: "highWater" }) }),
      ),
    );
    held = ["TASK-1"];
    draw();

    await click("Switch to another account");
    await click("Switch 1 Task");

    expect(button("Switching…").disabled).toBe(true);
    expect(button("Try to reconnect").disabled).toBe(true);
    await act(async () => finish());
    expect(button("Switch to another account").disabled).toBe(false);
  });

  it("says a reconnect that leaves the account down was tried", async () => {
    answer = () => ({ status: 200, body: SECOND });
    draw();

    await click("Try to reconnect");

    expect(writes).toEqual(["/api/v1/accounts/second:reconnect"]);
    expect(strip()?.textContent).toContain("Tried just now: still down");
  });

  it("says nothing more once a reconnect brings the account up", async () => {
    answer = () => ({ status: 200, body: spelled({ ...SECOND, state: "up" }) });
    draw();

    await click("Try to reconnect");

    expect(strip()?.textContent).not.toContain("still down");
  });

  it("writes the time in the clock Admin chose", () => {
    draw({ clock: "12" });

    expect(strip()?.textContent).toContain("since 7:31 am");
  });

  it("drops the confirm box and its keys while another view shows", async () => {
    draw();
    await click("Switch to another account");

    draw({ shown: false });
    await act(async () => void dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", ctrlKey: true })));

    expect(box()).toBeNull();
    expect(writes).toEqual([]);
  });

  it.each(["before", "after"])("focuses the first card when the strip goes %s the last Task answers", async (when) => {
    let finish = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        const moved = { ok: true, status: 200, json: async () => ({}) };
        return url.endsWith(":switchAccount")
          ? new Promise((done) => (finish = () => done(moved)))
          : Promise.resolve(moved);
      }),
    );
    held = ["TASK-1"];
    draw();
    button("Switch to another account").focus();
    await click("Switch to another account");
    await click("Switch 1 Task");

    if (when === "before") draw({ moved: true });
    await act(async () => finish());
    if (when === "after") draw({ moved: true });

    expect(strip()).toBeNull();
    expect(document.activeElement).toBe(host.querySelector("#cols .card"));
  });
});

describe("a down account's Task in its dialog", () => {
  const show = (over: Partial<KanbanTask> = {}) => {
    const task = card("TASK-1", "in_progress", { assignee: "s-1", downAccount: SECOND, ...over });
    act(() => root.render(<TaskView {...props({ task, tasks: [task], record: null })} />));
  };
  const section = () => [...host.querySelectorAll(".rs")].find((s) => s.querySelector(".t")?.textContent === "Session");
  const offer = () => section()?.lastElementChild?.textContent;
  const switches = () => writes.filter((url) => url.endsWith(":switchAccount"));

  it("ends the Session section with the reason and both buttons, and with neither for an account that is up", () => {
    show();
    expect(offer()).toBe(
      "Account second is down since 07:31 · SSH connection refusedSwitch to another accountTry to reconnect",
    );

    show({ downAccount: null });
    expect(section()?.textContent).not.toContain("is down");
    expect(button("Try to reconnect")).toBeUndefined();
  });

  it("asks about this Task only, moves only it, and keeps the focus in the dialog once the offers leave", async () => {
    show();
    button("Switch to another account").focus();
    await click("Switch to another account");

    expect(box()?.textContent).toContain("Switch this Task to another account?");
    expect(box()?.textContent).toContain("It restarts on the account Admin's rule picks: Closest refresh.");
    expect(switches()).toEqual([]);

    await click("Switch Task");
    expect(switches()).toEqual(["/api/v1/tasks/TASK-1:switchAccount"]);

    show({ downAccount: null });
    expect(button("Switch to another account")).toBeUndefined();
    expect(host.querySelector(".modal")?.contains(document.activeElement)).toBe(true);
  });

  it("says why a refused switch did not move the Task, and keeps the offers", async () => {
    answer = (url) =>
      url.endsWith(":switchAccount") ? refusal("no other account has room") : { status: 200, body: {} };
    show();

    await click("Switch to another account");
    await click("Switch Task");

    expect(offer()).toContain("Not switched: no other account has room");
    expect(button("Switch to another account").disabled).toBe(false);
  });

  it("says a reconnect that leaves the account down was tried", async () => {
    answer = () => ({ status: 200, body: SECOND });
    show();

    await click("Try to reconnect");

    expect(offer()).toContain("Tried just now: still down");
  });

  it.each([waiting, frozen])("offers only the reconnect to a Task no switch moves: %o", (over) => {
    show(over);

    expect(button("Switch to another account")).toBeUndefined();
    expect(button("Try to reconnect")).toBeDefined();
  });
});
