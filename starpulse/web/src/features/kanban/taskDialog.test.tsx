// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import type { HudState } from "../../render/hud";
import { sendThrough } from "../../shared/timings";
import { Kanban } from "../../templates/kanban/Kanban";
import { card } from "../../tests/cards";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { detailOf, wholeOf } from "../../tests/taskViewFixtures";
import { MoveStore } from "./move";
import { StartStore } from "./start";

const code = vi.hoisted(() => {
  let arrive = () => {};
  const arrived = new Promise<void>((done) => (arrive = done));
  return { arrive, arrived };
});
vi.mock("./TaskView", async (actual) => {
  await code.arrived;
  return actual();
});

const hud = { cards: [card("TASK-1")], names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
const record = {
  title: "title TASK-1",
  priority: "High",
  labels: [],
  milestone: "",
  dependencies: [],
  description: "",
  plan: "",
  notes: "",
  acceptanceCriteria: [],
  session: "",
};
const frames = () =>
  act(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

afterEach(() => vi.unstubAllGlobals());

it("draws a dialog opened before its code is in once the code arrives, and times the open only then", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const json = async () => wholeOf(detailOf(record));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok: true, status: 200, json })),
  );
  vi.stubGlobal("__boot", { faroUrl: "/faro" });
  const sent: string[] = [];
  sendThrough((name) => sent.push(name));
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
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
      />,
    ),
  );
  const dialog = () => document.querySelector("[role=dialog]");

  act(() => host.querySelector<HTMLElement>(".card")!.click());
  // the record is read in the first frames, and a report of it would follow in the next ones
  await frames();
  await frames();
  await frames();
  expect(dialog()).toBeNull();
  expect(sent).not.toContain("task_modal");

  code.arrive();
  await act(() => vi.dynamicImportSettled());
  expect(dialog()).not.toBeNull();
  await vi.waitFor(() => expect(sent).toContain("task_modal"));

  act(() => root.unmount());
  host.remove();
});
