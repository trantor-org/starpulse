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
import type { AccountPickV1, AccountV1 } from "./api";
import { card } from "./tests/cards";
import { LIFECYCLE_ROLES } from "./tests/lifecycleRoles";
import { mount } from "./tests/mount";
import { said, spelled } from "./tests/spelled";

/** A page told of no account and no Task. */
const HUD = { accounts: [], cards: [], roles: LIFECYCLE_ROLES };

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
      root.render(
        <AdminPage store={new AdminStore()} theme={new ThemeStore()} board={new BoardKeepStore()} hud={HUD} />,
      ),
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
    act(async () =>
      root.render(<AdminPage store={new AdminStore()} theme={t} board={new BoardKeepStore()} hud={HUD} />),
    );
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

describe("the Accounts card", () => {
  const since = Date.parse("2026-01-02T14:31:00Z") / 1000; // 07:31 in Arizona
  const usage = (hours: number, week: number) => ({
    five_hour: { used_percentage: hours },
    seven_day: { used_percentage: week },
  });
  const MAIN = { name: "main", harness: "claude-code", adapter: "herdr", state: "up", liveSessions: 1 };
  const SECOND = {
    ...MAIN,
    name: "second",
    adapter: "ssh",
    liveSessions: 2,
    state: "down",
    downReason: "SSH connection refused",
    downSince: since,
    usage: usage(18, 73),
  };
  const ACCOUNTS = [{ ...MAIN, usage: usage(62.4, 41) }, SECOND, { ...MAIN, name: "spare", liveSessions: 0 }];
  /** The pick the server keeps, the bodies written to it, and every other write's path. */
  let kept: AccountPickV1, patches: object[], posts: string[], refuse: string;
  /** What each read of the accounts and each write of the pick waits for before the server answers it. */
  let reading: Promise<void>, writing: Promise<void>, picking: Promise<void>, unreadable: boolean;
  const gate = () => {
    let open = () => {};
    const shut = new Promise<void>((resolve) => (open = resolve));
    return { shut, open: () => act(async () => open()) };
  };

  const reload = async (held: string[] = []) => {
    const accounts = spelled(ACCOUNTS) as unknown as AccountV1[];
    const cards = held.map((id) => card(id, "in_progress", { assignee: id, downAccount: accounts[1] }));
    const hud = { accounts, cards, roles: LIFECYCLE_ROLES };
    act(() => root.render(null));
    await act(async () =>
      root.render(
        <AdminPage store={new AdminStore()} theme={new ThemeStore()} board={new BoardKeepStore()} hud={hud} />,
      ),
    );
  };
  const accounts = () => host.querySelector<HTMLElement>("#accounts")!;
  const button = (name: string) =>
    [...document.querySelectorAll<HTMLButtonElement>("#accounts button, #efa button")].find(
      (b) => b.textContent === name,
    )!;
  const click = (name: string) => act(async () => button(name).click());
  const pressed = () => [...accounts().querySelectorAll('[aria-pressed="true"]')].map((b) => b.textContent);
  /** The reason each of the card's two rows says its save was refused for, "" for a row with none. */
  const refusals = () =>
    [...accounts().querySelectorAll(".pickrow")].map(
      (row) => row.querySelector(".refusal")?.lastChild?.textContent ?? "",
    );

  beforeEach(() => {
    kept = { rule: said("closestRefresh"), highWaterPercent: 95, target: "", outOfUsage: "SWITCH" } as AccountPickV1;
    patches = [];
    posts = [];
    refuse = "";
    reading = writing = picking = Promise.resolve();
    unreadable = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          posts.push(url);
          return new Response("{}");
        }
        if (url === "/api/v1/accounts") {
          await reading;
          return new Response(JSON.stringify(spelled({ accounts: ACCOUNTS })));
        }
        if (url !== "/api/v1/accountPick") return new Response("{}", { status: 503 });
        if (init?.method === "PATCH") {
          if (refuse) {
            const reason = refuse;
            await writing;
            return new Response(JSON.stringify({ error: { message: reason } }), { status: 422 });
          }
          patches.push(JSON.parse(init.body as string));
          const givenUp = new Promise<void>((_, fail) =>
            init.signal?.addEventListener("abort", () => fail(init.signal!.reason)),
          );
          await Promise.race([writing, givenUp]);
          kept = { ...kept, ...JSON.parse(init.body as string) };
        } else {
          await picking;
          if (unreadable) return new Response("{}", { status: 503 });
        }
        return new Response(JSON.stringify(kept));
      }),
    );
  });

  it("lists every account with its sessions and usage, and a down one with since when and why", async () => {
    await reload();

    expect([...accounts().querySelectorAll(".acct")].map((row) => [row.className, row.textContent])).toEqual([
      ["row acct", "mainclaude-code · herdr1 session5-hour62%Weekly41%"],
      [
        "row acct down",
        "secondclaude-code · SSH2 sessions5-hour18%Weekly73%Down since 07:31 · SSH connection refusedTry to reconnect",
      ],
      ["row acct", "spareclaude-code · herdr0 sessions"],
    ]);
  });

  it("shows the sessions the view read when it opened, until the stream sends the account again", async () => {
    const told = (over: object) => spelled([{ ...MAIN, liveSessions: 0, ...over }]) as unknown as AccountV1[];
    const page = (accounts: AccountV1[]) => {
      const hud = { ...HUD, accounts };
      return <AdminPage store={new AdminStore()} theme={new ThemeStore()} board={new BoardKeepStore()} hud={hud} />;
    };
    await act(async () => root.render(page(told({}))));
    expect(accounts().querySelector(".acct")?.textContent).toContain("1 session5-hour62%");

    await act(async () => root.render(page(told({ state: "down", liveSessions: 3, usage: usage(70, 45) }))));

    expect(accounts().querySelector(".acct")?.textContent).toContain("3 sessions5-hour70%Weekly45%");

    const { shut, open } = gate();
    reading = shut;
    act(() => root.render(null));
    await act(async () => root.render(page(told({}))));
    await act(async () => root.render(page(told({ liveSessions: 4 })))); // sent while the read is under way
    await open();
    expect(accounts().querySelector(".acct")?.textContent).toContain("4 sessions");
  });

  it("saves each rule and High water's mark, which a reload reads back", async () => {
    await reload();
    expect(pressed()).toEqual(["Closest refresh", "Switch account"]);

    await click("Round robin");
    await reload();
    expect(pressed()).toEqual(["Round robin", "Switch account"]);
    await click("Closest refresh");
    await click("High water");
    const mark = accounts().querySelector<HTMLInputElement>('[aria-label="High water mark"]')!;
    expect(mark.value).toBe("95");
    expect(button("Save").disabled).toBe(true);
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(mark, "80");
      mark.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click("Save");
    await reload();

    expect(pressed()).toEqual(["High water", "Switch account"]);
    expect(accounts().querySelector("input")?.value).toBe("80");
    expect(patches).toEqual([
      { rule: "roundRobin" },
      { rule: "closestRefresh" },
      { rule: "highWater" },
      { highWaterPercent: 80 },
    ]);
  });

  it("saves Switch account or Pause, which a reload reads back", async () => {
    await reload();
    expect(pressed()).toEqual(["Closest refresh", "Switch account"]);
    expect(accounts().textContent).toContain("When an account runs out");
    expect(accounts().textContent).toContain("A task at work moves to the next account with room");

    await click("Pause");
    await reload();
    expect(pressed()).toEqual(["Closest refresh", "Pause"]);
    expect(accounts().textContent).toContain(
      "A task at work waits for its own account's usage to reset, even while another has room",
    );

    await click("Switch account");
    await reload();
    expect(pressed()).toEqual(["Closest refresh", "Switch account"]);
    expect(patches).toEqual([{ outOfUsage: "PAUSE" }, { outOfUsage: "SWITCH" }]);
  });

  it("starts Manual target with no account chosen, and saves it with the one picked", async () => {
    await reload();

    await click("Manual target");
    expect(pressed()).toEqual(["Manual target", "Switch account"]);
    expect(accounts().textContent).toContain("Pick an account");
    expect(patches).toEqual([]);
    await click("spare");
    await reload();

    expect(pressed()).toEqual(["Manual target", "spare", "Switch account"]);
    expect(patches).toEqual([{ rule: "manualTarget", target: "spare" }]);
  });

  it("marks the account picked for Manual target when another setting is saved before it is answered", async () => {
    await reload();
    const held = gate();

    await click("Manual target");
    writing = held.shut;
    await click("spare");
    await click("Pause");
    await held.open();

    expect(pressed()).toEqual(["Manual target", "spare", "Pause"]);
  });

  it("sends overlapping choices one at a time, and leaves Manual target open while an earlier one is saved", async () => {
    await reload();
    const first = gate();
    writing = first.shut;

    await click("Round robin");
    await click("High water");
    expect(patches).toEqual([{ rule: "roundRobin" }]);
    await click("Manual target");
    const second = gate();
    writing = second.shut;
    await first.open();
    expect(patches).toEqual([{ rule: "roundRobin" }, { rule: "highWater" }]);
    await second.open();

    expect(pressed()).toEqual(["Manual target", "Switch account"]);
    expect(accounts().textContent).toContain("Pick an account");

    const third = gate();
    writing = third.shut;
    await click("spare");
    await click("Round robin");
    await click("Manual target");
    await third.open();
    expect(accounts().textContent).toContain("Pick an account");
  });

  it("gives up a save the server never answers, says so, and sends the choice made after it", async () => {
    await reload();
    const limit = new AbortController();
    const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValueOnce(limit.signal);
    writing = gate().shut;
    await click("Round robin");
    await click("High water");
    expect(patches).toEqual([{ rule: "roundRobin" }]);

    writing = Promise.resolve();
    await act(async () => limit.abort());
    timeout.mockRestore();

    expect(patches).toEqual([{ rule: "roundRobin" }, { rule: "highWater" }]);
    expect(pressed()).toEqual(["High water", "Switch account"]);
    expect(accounts().querySelector(".refusal")?.textContent).toContain("the server did not answer");
  });

  it("keeps the rule the server holds when it refuses a change, and says why", async () => {
    await reload();
    refuse = "no scheduler runs here";

    await click("Round robin");
    expect(refusals()).toEqual(["no scheduler runs here", ""]);
    await click("Pause");

    expect(pressed()).toEqual(["Closest refresh", "Switch account"]);
    expect(refusals()).toEqual(["no scheduler runs here", "no scheduler runs here"]);
    expect(accounts().textContent).toContain("Not saved.");
  });

  it.each([
    ["Round robin", "Pause", 0],
    ["Pause", "Round robin", 1],
  ])("says the refusal of %s under its own row once %s is clicked before the answer", async (first, next, row) => {
    await reload();
    const held = gate();
    writing = held.shut;
    refuse = "no scheduler runs here";
    await click(first);
    refuse = "";

    await click(next);
    await held.open();

    expect(refusals()).toEqual(row ? ["", "no scheduler runs here"] : ["no scheduler runs here", ""]);
  });

  it("marks no choice and explains none before the pick is read, nor when the read fails", async () => {
    const held = gate();
    picking = held.shut;
    unreadable = true;

    await reload();
    const blank = () => {
      expect(pressed()).toEqual([]);
      expect([...accounts().querySelectorAll(".pickrow .hint")].map((hint) => hint.textContent)).toEqual(["", ""]);
    };
    blank();
    await held.open();

    blank();
  });

  it("offers a down account's Tasks a switch, asked first and made one Task at a time", async () => {
    await reload(["TASK-1", "TASK-2"]);

    await click("Switch to another account");
    expect(document.querySelector("body > #efa")?.textContent).toContain("Switch 2 Tasks to another account?");
    expect(posts).toEqual([]);
    await click("Switch 2 Tasks");

    expect(posts).toEqual(["/api/v1/tasks/TASK-1:switchAccount", "/api/v1/tasks/TASK-2:switchAccount"]);
  });
});

describe("the Board card", () => {
  const board = (fetcher: typeof fetch) => new BoardKeepStore(fetcher);
  const mountBoard = async (store: BoardKeepStore) =>
    act(async () =>
      root.render(<AdminPage store={new AdminStore()} theme={new ThemeStore()} board={store} hud={HUD} />),
    );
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
