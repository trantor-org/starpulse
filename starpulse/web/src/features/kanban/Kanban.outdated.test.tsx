// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pageBuild } from "../../api/pageBuild";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { Kanban } from "../../templates/kanban/Kanban";
import type { KanbanTask } from "./kanbanModel";
import { MoveStore } from "./move";
import { StartStore } from "./start";

const card = (id: string): KanbanTask => ({
  id, title: `title ${id}`, lane: "ready", milestone: "", labels: [], assignee: "", dependencies: [], openDeps: 0, prs: [], pauseReason: "", live: null, released: false, moves: {}, entered: 0, created: null, workableSince: null, machines: [],
});
const hud = { cards: [card("TASK-1")], names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
const record = {
  title: "title TASK-1", priority: "High", labels: [], milestone: "", dependencies: [], description: "", plan: "", notes: "the full record's notes",
  acceptanceCriteria: [], definitionOfDone: [], session: "",
};

let host: HTMLDivElement, root: Root;
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const alert = () => dialog()?.querySelector<HTMLElement>("[role=alert]") ?? null;
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); });
const reply = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body });

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", vi.fn(async () => reply(200, { data: { task: { record } } })));
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
  const moves = new MoveStore(async () => ({ ok: true }) as never);
  act(() => root.render(<Kanban hud={hud} moves={moves} starts={new StartStore((async () => ({})) as never, moves)} compact={false} constellation={() => {}} searchSlot={null} outlineSlot={null} />));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("a task opened on a page whose build the server no longer serves", () => {
  it("asks for a reload as the modal opens, once the server names a newer build", () => {
    vi.spyOn(pageBuild, "outdated").mockReturnValue(true);

    act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());

    expect(alert()?.textContent).toContain("updated since this page loaded");
    expect(alert()?.textContent).toContain("an unsaved edit is lost");
    expect(alert()?.querySelector("button")?.textContent).toBe("Reload");
  });

  it("reloads onto the open task's address, so the new build reopens it", () => {
    vi.spyOn(pageBuild, "outdated").mockReturnValue(true);
    act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());
    history.replaceState(null, "", "/?view=kanban");

    act(() => alert()!.querySelector("button")!.click());

    expect(new URLSearchParams(location.search).get("task")).toBe("TASK-1");
    expect(new URLSearchParams(location.search).get("view")).toBe("kanban");
  });

  it("offers a reload, not a retry, when the record read finds its route gone", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => reply(404, null)));

    act(() => host.querySelector<HTMLElement>('#cols .card[data-id="TASK-1"]')!.click());
    await settle();

    expect(alert()?.textContent).toContain("updated since this page loaded");
    expect(alert()?.querySelector("button")?.textContent).toBe("Reload");
    expect(pageBuild.outdated()).toBe(true);
  });
});
