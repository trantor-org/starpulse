// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { READ_TIMEOUT_MS } from "../api/jobs";
import kanban from "../../../schemas/views/kanban.graphql?raw";
import starMap from "../../../schemas/views/star-map.graphql?raw";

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

describe("index.html's early reads", () => {
  const inline = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(([, body]) => body);
  const start = (search = "", { pathname = "/", hash = "", phone = false, opensOn = "constellation", filled = true } = {}) => {
    const win: {
      location: { search: string; pathname: string; hash: string };
      matchMedia: (q: string) => { matches: boolean };
      __boot?: { opensOn: string; views: Record<string, string> };
      __earlyRecord?: { id: string; read: unknown };
      __earlyRead?: { name: string; query: string; read: Promise<{ ok: boolean; json: () => Promise<unknown> }>; jobs?: Promise<{ ok: boolean; json: () => Promise<unknown> }> };
    } = { location: { search, pathname, hash }, matchMedia: (q) => ({ matches: phone && q === "(max-width: 900px)" }) };
    if (filled) win.__boot = { opensOn, views: { kanban, "star-map": starMap } };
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

  it("asks for the Kanban's query by name while the bundle loads, as its one read, and holds it for the stream", async () => {
    const { win, asked } = start("?view=kanban");
    const read = await win.__earlyRead!.read;

    expect([win.__earlyRead!.name, win.__earlyRead!.query, read.ok, await read.json()]).toEqual(["kanban", kanban, true, "read /graphql"]);
    expect(asked).toEqual([{ url: "/graphql", query: kanban, operationName: "Kanban" }]);
  });

  it("parses the read's body as soon as it answers, while the bundle loads, so the stream finds it parsed", async () => {
    const { win, parsed } = start("?view=kanban");

    expect(parsed).toEqual([]);
    await win.__earlyRead!.read;

    expect(parsed).toEqual(["/graphql"]);
  });

  it("reads the Star Map for a bare address when the server wrote that the Admin opens on it", async () => {
    const { win, asked } = start();

    expect(win.__earlyRead!.name).toBe("star-map");
    expect(asked).toEqual([{ url: "/graphql", query: starMap, operationName: "StarMap" }, { url: "/api/jobs" }]);
  });

  it("asks for the jobs beside the Star Map's read, parsed as it ends, and for none beside the Kanban's", async () => {
    const star = start(), kan = start("?view=kanban");
    const jobs = await star.win.__earlyRead!.jobs!;

    expect([jobs.ok, await jobs.json(), star.parsed, kan.win.__earlyRead!.jobs]).toEqual([true, "read /api/jobs", ["/graphql", "/api/jobs"], undefined]);
  });

  it("gives the jobs read up at the limit a read of its own has, so one that never answers cannot hold the first draw", () => {
    const limit = new AbortController().signal, timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(limit);

    const { signals } = start();

    expect([signals["/api/jobs"], timeout.mock.calls]).toEqual([limit, [[READ_TIMEOUT_MS]]]);
    timeout.mockRestore();
  });

  it.each([
    ["the Admin opens on the Kanban", "", { opensOn: "kanban" }, "kanban"],
    ["the address names Jobs", "?view=jobs", {}, "kanban"],
    ["the page is phone width", "?view=constellation", { phone: true }, "kanban"],
    ["the address is a retired per-graph one", "", { pathname: "/board", opensOn: "kanban" }, "star-map"],
  ])("reads the view the page opens on when %s", async (_, search, where, view) => {
    const { win, asked } = start(search, where);

    expect(win.__earlyRead!.name).toBe(view);
    expect(asked.map((a) => a.query).filter(Boolean)).toEqual([view === "kanban" ? kanban : starMap]);
  });

  it("starts no early read of a page the server did not fill, such as the development server's", () => {
    const { win, asked } = start("", { filled: false });

    expect(win.__earlyRead).toBeUndefined();
    expect(asked).toEqual([]);
  });

  it("asks for the record of the task the address names as well, and holds the answer for the boot", async () => {
    const { win, asked } = start("?view=kanban&task=TASK-9");
    const record = asked.find((a) => a.query === "query($id: ID!) { task(id: $id) { record } }");

    expect(record?.variables).toEqual({ id: "TASK-9" });
    const held = (await win.__earlyRecord!.read) as { json: () => Promise<unknown> };
    expect([win.__earlyRecord?.id, await held.json()]).toEqual(["TASK-9", "read /graphql"]);
  });

  it("asks for no record when the address names no task", () => {
    expect(start("?view=kanban").win.__earlyRecord).toBeUndefined();
  });
});

describe("index.html's frames", () => {
  const body = page.slice(page.indexOf("<body>"), page.indexOf('<script type="module"'));
  const at = (id: string) => body.search(new RegExp(`id="${id}"`));

  it("carries the canvas and the two boxes the renderer draws into, so the first frame does not wait on the React tree", () => {
    for (const id of ["c", "tip", "panel", "crumb", "nav", "rail"]) expect(at(id), id).toBeGreaterThan(-1);
  });

  it("keeps their stacking order: the canvas, then the page's chrome, then the tip and the panel above it", () => {
    expect([at("c"), at("root"), at("tip"), at("panel")]).toEqual([...[at("c"), at("root"), at("tip"), at("panel")]].sort((a, b) => a - b));
  });

  it("leaves the navigator, crumb and rail inside #root, where the React page replaces them at its first commit", () => {
    const root = body.slice(at("root"), at("tip"));
    for (const id of ["nav", "crumb", "rail"]) expect(root).toContain(`id="${id}"`);
  });
});
