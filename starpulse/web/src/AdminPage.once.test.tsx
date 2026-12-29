// @vitest-environment jsdom
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN } from "./shared/boardMark";
import { spelled } from "./tests/spelled";

vi.mock("./render/renderer", () => ({
  renderer: () => ({ start: vi.fn(), stop: vi.fn(), show: vi.fn(), follow: vi.fn(), refresh: vi.fn() }),
}));

const page = readFileSync(new NodeURL("../index.html", import.meta.url), "utf8");
const frames = page.slice(page.indexOf("<body>") + 6, page.indexOf('<script type="module"'));
const NIGHT = { start: "22:00", end: "07:00", timezone: "America/Denver" };
const SCHEDULER = { position: 1, status: { enabled: true, harness: "claude-code", sampledOn: null, dimensions: [] } };

let root: Root, host: HTMLElement;
/** The settings reads the page sends, newest answer last in `answers`; a status in `answers` fails that read. */
let reads: number;
const serve = (...answers: (number | undefined)[]) => {
  reads = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).startsWith("/api/v1/scheduler")) return new Response(JSON.stringify(spelled(SCHEDULER)));
      if (!String(url).endsWith("/api/v1/admin") || init?.method === "PATCH")
        return new Response("{}", { status: 503 });
      const status = answers[Math.min(reads++, answers.length - 1)];
      return status
        ? new Response("{}", { status })
        : new Response(JSON.stringify(spelled({ prefs: {}, quietHours: NIGHT })));
    }),
  );
};
/** A bare page load: the boot starts its read, then the Admin page mounts over the stores it made. */
const load = async () => {
  const { boot } = await import("./boot");
  const { AdminPage } = await import("./AdminPage");
  const held = boot(vi.fn());
  const hud = { accounts: [], cards: [], roles: {} };
  await act(async () => root.render(<AdminPage store={held.admin} theme={held.theme} board={held.board} hud={hud} />));
  await act(async () => {
    for (let i = 0; i < 8; i++) await Promise.resolve();
  });
};
const quiet = () => host.querySelector('[aria-label="Autopilot quiet hours"]')?.getAttribute("aria-checked");

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.resetModules();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  localStorage.clear();
  history.replaceState(null, "", "/?view=star-map");
  document.body.innerHTML = frames;
  performance.mark(BOARD_DRAWN);
  host = document.getElementById("root")!;
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  document.body.innerHTML = "";
  performance.clearMarks(BOARD_DRAWN);
  vi.unstubAllGlobals();
});

describe("a page load's read of /api/v1/admin", () => {
  it("is one GET, which the boot and the quiet hours share, and the card draws the window the server keeps", async () => {
    serve(undefined);

    await load();

    expect(reads).toBe(1);
    expect(quiet()).toBe("true");
  });

  it("is sent again by the quiet hours when the boot's read failed", async () => {
    serve(503, undefined);

    await load();

    expect(reads).toBe(2);
    expect(quiet()).toBe("true");
  });
});
