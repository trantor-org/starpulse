// @vitest-environment jsdom
// The server's "Opens on" arrives after the first frame: a bare address follows it unless the visitor already chose a view.
import { act } from "react";
import type { Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { AdminStore } from "./features/admin/adminPrefs";
import { HudStore } from "./render/hud";
import { BOARD_DRAWN } from "./shared/boardDrawn";
import { mount } from "./tests/mount";

const boot = vi.hoisted(() => ({ held: null as object | null }));
vi.mock("./boot", () => ({ booted: () => boot.held }));
vi.mock("./lazyViews", () => ({
  Kanban: () => <div id="kb" />,
  Clusters: () => <div id="cl" />,
  Dags: () => <div id="dg" />,
  AdminPage: () => <div id="admin" />,
  OrbitCard: () => <div id="og" />,
  prefetchViews: () => () => {},
}));

let host: HTMLDivElement, root: Root, admin: AdminStore;
const settle = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setTimeout(resolve, 0));
  });
const openApp = async (address: string) => {
  history.replaceState(null, "", address);
  const store = new HudStore();
  store.set({
    tree: { states: ["ready"], subs: {}, children: {} },
    states: [{ id: "ready", name: "Ready", count: 2 }],
  });
  admin = new AdminStore({ style: { setProperty: () => {} }, classList: { toggle: () => {} } }, vi.fn() as never);
  boot.held = {
    store,
    admin,
    canvas: document.createElement("canvas"),
    tip: document.createElement("div"),
    panel: document.createElement("div"),
    renderer: new Proxy({}, { get: () => () => {} }),
  };
  performance.mark(BOARD_DRAWN);
  await act(async () => root.render(<App />));
  await settle();
};

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}")),
  );
  ({ host, root } = mount(null));
});
afterEach(() => {
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("a switch to the Star Map", () => {
  it("keeps the machine the map named in the address while the switch settled", async () => {
    await openApp("/?view=admin");
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));

    act(() => host.querySelector<HTMLButtonElement>('#nav button[title="Star Map"]')!.click());
    history.replaceState(null, "", "/?view=admin&open=qa"); // the map names the machine it opened
    // the switch writes the address after eight frames, each asking for the next
    for (let i = 0; i < 8; i++) await act(async () => frames.splice(0).forEach((frame) => frame(0)));

    expect(new URLSearchParams(location.search).get("open")).toBe("qa");
    expect(new URLSearchParams(location.search).get("view")).not.toBe("admin");
  });
});

describe("the view a bare address opens on", () => {
  it("moves to the Kanban when the server's Opens on names it", async () => {
    await openApp("/");
    expect(host.querySelector("#kb")).toBeNull();

    await act(async () => admin.adopt({ prefs: { opensOn: "kanban" } }));
    await settle();

    expect(host.querySelector("#kb")).not.toBeNull();
  });

  it("keeps the view an address names, whatever the server holds", async () => {
    await openApp("/?view=star-map");

    await act(async () => admin.adopt({ prefs: { opensOn: "kanban" } }));
    await settle();

    expect(host.querySelector("#kb")).toBeNull();
  });
});
