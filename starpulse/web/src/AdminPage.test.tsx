// @vitest-environment jsdom
import { act } from "react";
import type { Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AdminPage } from "./AdminPage";
import { AdminStore } from "./features/admin/adminPrefs";
import { BoardKeepStore } from "./features/admin/boardKeep";
import { applyTheme } from "./features/admin/theme/apply";
import { BUILTIN, SLATE, build } from "./features/admin/theme/scheme";
import { ThemeStore } from "./features/admin/theme/themeStore";
import { mount } from "./tests/mount";
import { spelled } from "./tests/spelled";

let host: HTMLDivElement, root: Root;

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(spelled({ error: "offline" })), { status: 503 })),
  );
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  ({ host, root } = mount(null));
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Admin view", () => {
  it("draws an Autopilot card holding the switch and scheduler's quiet hours, on and in the window's zone, and the Board card holds neither", async () => {
    const admin = {
      autopilot: true,
      harness: "claude-code",
      quietHours: { start: "22:00", end: "07:00", timezone: "America/Denver" },
    };
    const scheduler = {
      position: 1,
      status: { enabled: true, harness: "claude-code", sampledOn: null, dimensions: [] },
    };
    const answers: Record<string, unknown> = { "/api/v1/admin": admin, "/api/v1/scheduler": scheduler };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const known = Object.keys(answers).find((path) => String(url).endsWith(path));
        return known ? new Response(JSON.stringify(spelled(answers[known]))) : new Response("{}", { status: 503 });
      }),
    );

    await act(async () =>
      root.render(<AdminPage store={new AdminStore()} theme={new ThemeStore()} board={new BoardKeepStore()} />),
    );
    await act(async () => {
      for (let i = 0; i < 6; i++) await Promise.resolve();
    });

    const cards = [...host.querySelectorAll("#admin .card")];
    const named = (name: string) => cards.find((c) => c.querySelector("h2")?.textContent?.startsWith(name));
    expect(named("Autopilot")?.querySelector('[role="switch"][aria-label="Autopilot"]')).not.toBeNull();
    expect(named("Autopilot")?.querySelector('[aria-label="Autopilot quiet hours"]')).not.toBeNull();
    expect(named("Board")?.textContent).not.toContain("quiet hours");
    const sw = host.querySelector<HTMLButtonElement>('[aria-label="Autopilot quiet hours"]');
    expect(sw?.getAttribute("aria-checked")).toBe("true");
    expect(host.querySelector<HTMLInputElement>('[aria-label="Quiet hours start"]')?.value).toBe("22:00");
    expect(host.querySelector<HTMLInputElement>('[aria-label="Quiet hours end"]')?.value).toBe("07:00");
    expect(host.textContent).toContain("Times in America/Denver");
  });

  const theme = () => new ThemeStore(applyTheme);
  /** A server that keeps each theme written to it and answers a read with the last one; `puts` holds every body written. */
  const serve = () => {
    const puts: { theme?: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: { method?: string; body?: string }) => {
        if (init?.method === "PATCH") {
          puts.push(JSON.parse(init.body!));
          return new Response("{}");
        }
        return new Response(JSON.stringify(spelled({ theme: puts.at(-1)?.theme })));
      }),
    );
    return puts;
  };
  const mountAdmin = async (t: ThemeStore) =>
    act(async () => root.render(<AdminPage store={new AdminStore()} theme={t} board={new BoardKeepStore()} />));
  const tile = (name: string) =>
    [...host.querySelectorAll<HTMLButtonElement>("#admin .thm .pick")].find(
      (b) => b.querySelector(".nm")?.textContent === name,
    )!;
  const rootToken = (k: string) => document.documentElement.style.getPropertyValue(`--${k}`);

  it("lays out two columns: Display then the Board and Autopilot cards, and Preview with Theme directly under it", async () => {
    await mountAdmin(theme());

    const cols = [...host.querySelectorAll("#admin .grid > .col")];
    const heads = (c: Element) =>
      [...c.querySelectorAll(":scope .card > h2, :scope > div > .card > h2")].map((h) => h.textContent?.split(/\s/)[0]);
    expect(cols).toHaveLength(2);
    expect(heads(cols[0])[0]).toBe("Display");
    expect(heads(cols[0])).toEqual(expect.arrayContaining(["Board", "Autopilot"]));
    expect(heads(cols[1])).toEqual(["Preview", "Theme"]);
  });

  it("lists the nine packs and the Slate background, with StarPulse on Slate marked while the server holds none", async () => {
    const puts = serve();
    await mountAdmin(theme());

    expect([...host.querySelectorAll("#admin .thm .packs .pick")]).toHaveLength(Object.keys(BUILTIN).length);
    expect(tile("StarPulse").getAttribute("aria-pressed")).toBe("true");
    expect(tile("Slate").getAttribute("aria-pressed")).toBe("true");
    expect(puts).toEqual([]);
    expect(rootToken("ok")).toBe(build(BUILTIN.starpulse, SLATE).t.ok);
  });

  it("applies a clicked pack at once, saves it for every device, and a reload adopts it", async () => {
    const puts = serve();
    await mountAdmin(theme());

    await act(async () => tile("Nord").click());

    const want = build(BUILTIN.nord, SLATE).t;
    expect(puts.at(-1)?.theme).toMatchObject({ pack: "nord" });
    expect(host.textContent).toContain("Saved for every device");
    expect(rootToken("ok")).toBe(want.ok);
    expect(tile("Nord").getAttribute("aria-pressed")).toBe("true");
    expect(tile("StarPulse").getAttribute("aria-pressed")).toBe("false");

    act(() => root.unmount());
    ({ root } = mount(null, host));
    const reloaded = theme();
    await mountAdmin(reloaded);
    reloaded.adopt(await (await fetch("/api/v1/admin")).json());
    await act(async () => {});
    expect(reloaded.get().pack).toBe("nord");
    expect(tile("Nord").getAttribute("aria-pressed")).toBe("true");
  });

  it("tells a refused write in the box with the server's reason and Not saved. as its own line", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: { method?: string }) =>
        init?.method === "PATCH"
          ? new Response(JSON.stringify(spelled({ error: { message: "theme.pack is unknown" } })), { status: 400 })
          : new Response("{}"),
      ),
    );
    await mountAdmin(theme());
    expect(host.querySelector("#admin .foot")?.textContent).toContain(
      "Changes save for every device as you make them.",
    );

    await act(async () => tile("Nord").click());

    expect(host.querySelector("#admin .thm .refusal")?.textContent).toBe(
      "the server refused the changetheme.pack is unknown",
    );
    expect(host.querySelector("#admin .thm .no")?.textContent).toBe("Not saved.");
  });
});

describe("the Board card", () => {
  const board = (fetcher: typeof fetch) => new BoardKeepStore(fetcher);
  const mountBoard = async (store: BoardKeepStore) =>
    act(async () => root.render(<AdminPage store={new AdminStore()} theme={new ThemeStore()} board={store} />));
  const row = (name: string) =>
    [...host.querySelectorAll<HTMLElement>("#board .row")].find((r) => r.querySelector(".lb")?.textContent === name)!;

  it("draws a row for each view with Until midnight, For and Not kept, and the hours field enabled only for For", async () => {
    const store = board(vi.fn() as never);
    store.adopt({
      board: { starmap: { keep: "midnight", hours: 6 }, kanban: { keep: "hours", hours: 24 } },
      timezone: "America/Denver",
    });
    await mountBoard(store);

    expect(host.querySelector("#board h2")?.textContent).toBe(
      "Board how long a Done card stays · shared by every device",
    );
    expect(
      [...row("Star Map").querySelectorAll(".seg button")].map((b) => [b.textContent, b.getAttribute("aria-pressed")]),
    ).toEqual([
      ["Until midnight", "true"],
      ["For", "false"],
      ["Not kept", "false"],
    ]);
    expect(row("Star Map").querySelector("input")?.disabled).toBe(true);
    expect(row("Star Map").textContent).toContain("Midnight in America/Denver");
    expect(row("Kanban").querySelector("input")?.disabled).toBe(false);
    expect(row("Kanban").textContent).toContain("1 to 720 hours");
  });

  it("tells a refused hours value in the box, keeps it in the field and says Not saved.", async () => {
    const store = board(
      vi.fn(
        async () =>
          new Response(
            JSON.stringify(
              spelled({
                error: { message: "invalid request: board.kanban.hours: Input should be greater than or equal to 1" },
              }),
            ),
            { status: 422 },
          ),
      ) as never,
    );
    await mountBoard(store);
    const input = row("Kanban").querySelector("input")!;
    await act(async () => {
      store.edit("kanban", "0");
      await store.commit("kanban");
    });

    expect(host.querySelector("#board .refusal")?.textContent).toBe(
      'the server refused the changeboard.kanban.hours must be a number of hours from 1 to 720; got "0".',
    );
    expect(host.querySelector("#board .no")?.textContent).toBe("Not saved.");
    expect(input.value).toBe("0");
  });
});
