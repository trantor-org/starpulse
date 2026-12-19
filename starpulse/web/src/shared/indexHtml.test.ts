// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { READ_TIMEOUT_MS } from "../api/jobs";

const page = readFileSync(new URL("../../index.html", import.meta.url), "utf8");

/** Every `<link>` tag in the page's head, as its attributes. */
function links(): Record<string, string>[] {
  return [...page.matchAll(/<link\b([^>]*)>/g)].map(([, attrs]) =>
    Object.fromEntries([...attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, k, v]) => [k, v ?? ""])),
  );
}

describe("index.html's first paint", () => {
  it("waits on no stylesheet from another origin: a pending one holds the bundle's script until it arrives", () => {
    const blocking = links().filter((l) => l.rel === "stylesheet" && /^https?:/.test(l.href ?? "") && l.media !== "print");
    expect(blocking).toEqual([]);
  });

  it("links no font host: the page serves its own fonts, so no load paints in a fallback face or waits on another origin", () => {
    expect(page).not.toMatch(/fonts\.(googleapis|gstatic)\.com/);
  });

  it("preloads, from its own origin, only the Inter faces the Board's first canvas draw measures", () => {
    const preloaded = links().filter((l) => l.rel === "preload" && l.as === "font");
    for (const l of preloaded) {
      expect(l.type).toBe("font/woff2");
      expect(l).toHaveProperty("crossorigin"); // a font fetch is anonymous-CORS, so a preload without it is fetched twice
      expect(l.href).not.toMatch(/^(https?:)?\/\//);
    }
    // Inter 500 and JetBrains Mono load after starpulse:board-drawn (loadLateFonts), so they are not preloaded here
    expect(preloaded.map((l) => l.href?.split("/").pop()?.replace(/\.woff2$/, "")).sort()).toEqual([
      "inter-latin-300-normal",
      "inter-latin-400-normal",
    ]);
  });
});

const LISTS = ["/api/board", "/api/tasks?limit=250", "/api/tasks?doneWithinDays=1&limit=250", "/api/machines/board", "/api/machines/harness", "/api/machines/ci"];
/** The Star Map's list reads that name no machine, then the machine list; its machines' records follow the list's answer. */
const STAR = (since: string) => ["/api/board", "/api/tasks?limit=250", `/api/tasks?completeTime=${since}&limit=250`, `/api/tasks?archiveTime=${since}&limit=250`, "/api/machines/-/rows", "/api/machines?limit=250"];

type Early = Promise<{ ok: boolean; json: () => Promise<unknown> }>;

describe("index.html's early reads", () => {
  const inline = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(([, body]) => body);
  const start = (search = "", { pathname = "/", hash = "", phone = false, opensOn = "star-map", filled = true } = {}) => {
    const win: {
      location: { search: string; pathname: string; hash: string };
      matchMedia: (q: string) => { matches: boolean };
      __boot?: { opensOn: string };
      __earlyRecord?: { id: string; read: unknown };
      __earlyList?: Record<string, Early>;
      __earlyRead?: { name: string; since?: string; jobs?: Early; urls?: Record<string, Early> };
    } = { location: { search, pathname, hash }, matchMedia: (q) => ({ matches: phone && q === "(max-width: 900px)" }) };
    if (filled) win.__boot = { opensOn };
    const asked: { url: string; query?: string; operationName?: string; variables?: object }[] = [];
    const parsed: string[] = [];
    const signals: Record<string, AbortSignal | null | undefined> = {};
    const fetched = (url: string, init: RequestInit) => {
      signals[url] = init.signal;
      asked.push({ url, ...JSON.parse(String(init.body ?? "{}")) });
      return Promise.resolve({ ok: true, json: () => (parsed.push(url), Promise.resolve(`read ${url}`)) });
    };
    new Function("window", "fetch", inline[0])(win, fetched);
    return { win, asked, parsed, signals };
  };

  it("runs before the bundle's module script, after the place the server writes the page's settings into", () => {
    expect(inline).toHaveLength(1);
    expect(page.indexOf("<script>")).toBeLessThan(page.indexOf('<script type="module"'));
    expect(page.indexOf("<!--starpulse:boot-->")).toBeGreaterThan(-1);
    expect(page.indexOf("<!--starpulse:boot-->")).toBeLessThan(page.indexOf("<script>"));
  });

  it("asks for the Kanban's list reads while the bundle loads, and holds each under its URL for the stream", async () => {
    const { win, asked } = start("?view=kanban");
    const read = await win.__earlyRead!.urls!["/api/board"];

    expect([win.__earlyRead!.name, read.ok, await read.json()]).toEqual(["kanban", true, "read /api/board"]);
    expect(Object.keys(win.__earlyRead!.urls!)).toEqual(LISTS);
    expect(asked).toEqual(LISTS.map((url) => ({ url })));
  });

  it("parses the read's body as soon as it answers, while the bundle loads, so the stream finds it parsed", async () => {
    const { win, parsed } = start("?view=kanban");

    expect(parsed).toEqual([]);
    await Promise.all(Object.values(win.__earlyRead!.urls!));

    expect(parsed).toEqual(LISTS);
  });

  it("reads the Star Map for a bare address when the server wrote that the Admin opens on it", async () => {
    const { win, asked } = start();

    expect(win.__earlyRead!.name).toBe("star-map");
    expect(asked).toEqual([...STAR(win.__earlyRead!.since!), "/api/jobs?limit=500"].map((url) => ({ url })));
    expect(Date.now() - Date.parse(win.__earlyRead!.since!)).toBeLessThan(86_400_000 + 1000);
  });

  it("asks for each machine the list names once it answers, under the URL the stream reads it by", async () => {
    const head = inline[0]!;
    const win: { location: { search: string }; __boot: object; __earlyRead?: { urls: Record<string, Early> } } = { location: { search: "?view=star-map" }, __boot: {} };
    new Function("window", "fetch", head)(win, (url: string) => Promise.resolve({ ok: true, json: () => Promise.resolve(url === "/api/machines?limit=250" ? { items: [{ name: "board" }, { name: "qa" }] } : {}) }));

    await vi.waitFor(() => expect(Object.keys(win.__earlyRead!.urls)).toEqual(expect.arrayContaining(["/api/machines/board", "/api/machines/qa"])));
  });

  it("asks for the jobs beside the Star Map's read, parsed as it ends, and for none beside the Kanban's", async () => {
    const star = start(), kan = start("?view=kanban");
    const jobs = await star.win.__earlyRead!.jobs!;

    expect([jobs.ok, await jobs.json(), star.parsed, kan.win.__earlyRead!.jobs]).toEqual([true, "read /api/jobs?limit=500", [...STAR(star.win.__earlyRead!.since!), "/api/jobs?limit=500"], undefined]);
  });

  it("gives the jobs read up at the limit a read of its own has, so one that never answers cannot hold the first draw", () => {
    const limit = new AbortController().signal, timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(limit);

    const { signals } = start();

    expect([signals["/api/jobs?limit=500"], timeout.mock.calls]).toEqual([limit, [[READ_TIMEOUT_MS]]]);
    timeout.mockRestore();
  });

  it.each([
    ["the Admin opens on the Kanban", "", { opensOn: "kanban" }, "kanban"],
    ["the address names Jobs", "?view=jobs", {}, "kanban"],
    ["the page is phone width", "?view=star-map", { phone: true }, "kanban"],
    ["the address is a retired per-graph one", "", { pathname: "/board", opensOn: "kanban" }, "star-map"],
  ])("reads the view the page opens on when %s", async (_, search, where, view) => {
    const { win, asked } = start(search, where);

    expect(win.__earlyRead!.name).toBe(view);
    expect(asked.filter((a) => a.url !== "/api/jobs?limit=500").map((a) => a.url)).toEqual(view === "kanban" ? LISTS : STAR(win.__earlyRead!.since!));
  });

  it.each([
    ["the address names Clusters", "?view=clusters", {}],
    ["the Admin opens on Clusters", "", { opensOn: "clusters" }],
  ])("reads the Kanban's lists, which the Clusters feed takes over, and no View model when %s", (_, search, where) => {
    const { win, asked } = start(search, where);

    expect(win.__earlyRead!.name).toBe("kanban");
    expect(asked.map((a) => a.url).sort()).toEqual([...LISTS].sort()); // the first page once, shared with the Clusters view
  });

  it("asks for the Clusters view's first page of tasks while the bundle loads, parsed as it ends, on a desktop alone", async () => {
    const { win, parsed } = start("?view=clusters");
    const list = await win.__earlyList!["/api/tasks?limit=250"]!;

    expect([list.ok, await list.json()]).toEqual([true, "read /api/tasks?limit=250"]);
    expect(parsed).toContain("/api/tasks?limit=250");
    expect([start("?view=clusters", { phone: true }).win.__earlyList, start("?view=kanban").win.__earlyList]).toEqual([undefined, undefined]);
  });

  it("asks for each next page of the Clusters view's list as the one before names it, held for the view and the stream alike", async () => {
    const bodies: Record<string, unknown> = { "/api/tasks?limit=250": { next: "TASK 2" }, "/api/tasks?limit=250&cursor=TASK%202": { next: null } };
    const win: { location: { search: string }; __boot: object; __earlyList?: Record<string, Early>; __earlyRead?: { urls: Record<string, Early> } } = { location: { search: "?view=clusters" }, __boot: {} };
    const asked: string[] = [];
    new Function("window", "fetch", inline[0]!)(win, (url: string) => (asked.push(url), Promise.resolve({ ok: true, json: () => Promise.resolve(bodies[url] ?? {}) })));
    await win.__earlyList!["/api/tasks?limit=250"];
    await Promise.resolve();

    const second = "/api/tasks?limit=250&cursor=TASK%202";
    expect(Object.keys(win.__earlyList!)).toEqual(["/api/tasks?limit=250", second]);
    expect(asked.filter((url) => url === second)).toEqual([second]);
    expect(win.__earlyRead!.urls[second]).toBe(win.__earlyList![second]);
  });

  it("starts no early read of a page the server did not fill, such as the development server's", () => {
    const { win, asked } = start("", { filled: false });

    expect(win.__earlyRead).toBeUndefined();
    expect(asked).toEqual([]);
  });

  it("asks for the Detail of the task the address names as well, and holds the answer for the boot", async () => {
    const { win, asked } = start("?view=kanban&task=TASK-9");

    expect(asked.filter((a) => a.url.startsWith("/api/tasks/"))).toEqual([{ url: "/api/tasks/TASK-9" }]);
    const held = (await win.__earlyRecord!.read) as { json: () => Promise<unknown> };
    expect([win.__earlyRecord?.id, await held.json()]).toEqual(["TASK-9", "read /api/tasks/TASK-9"]);
  });

  it("asks for no Detail when the address names no task", () => {
    expect(start("?view=kanban").win.__earlyRecord).toBeUndefined();
  });
});

describe("index.html's frames", () => {
  const body = page.slice(page.indexOf("<body>"), page.indexOf('<script type="module"'));
  const at = (id: string) => body.search(new RegExp(`id="${id}"`));

  it("carries the canvas and the two boxes the renderer draws into, so the first frame does not wait on the React tree", () => {
    for (const id of ["c", "tip", "panel", "crumb", "nav"]) expect(at(id), id).toBeGreaterThan(-1);
  });

  it("keeps their stacking order: the canvas, then the page's chrome, then the tip and the panel above it", () => {
    expect([at("c"), at("root"), at("tip"), at("panel")]).toEqual([...[at("c"), at("root"), at("tip"), at("panel")]].sort((a, b) => a - b));
  });

  it("leaves the navigator and crumb inside #root, where the React page replaces them at its first commit", () => {
    const root = body.slice(at("root"), at("tip"));
    for (const id of ["nav", "crumb"]) expect(root).toContain(`id="${id}"`);
  });
});
