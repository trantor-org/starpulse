// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { DETAIL_TIMEOUT_MS } from "../features/kanban/taskViewModel";
import { spelled } from "../tests/spelled";

const page = readFileSync(new URL("../../index.html", import.meta.url), "utf8");

/** Every `<link>` tag in the page's head, as its attributes. */
function links(): Record<string, string>[] {
  return [...page.matchAll(/<link\b([^>]*)>/g)].map(([, attrs]) =>
    Object.fromEntries([...attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, k, v]) => [k, v ?? ""])),
  );
}

describe("index.html's first paint", () => {
  it("waits on no stylesheet from another origin: a pending one holds the bundle's script until it arrives", () => {
    const blocking = links().filter(
      (l) => l.rel === "stylesheet" && /^https?:/.test(l.href ?? "") && l.media !== "print",
    );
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
    expect(
      preloaded
        .map((l) =>
          l.href
            ?.split("/")
            .pop()
            ?.replace(/\.woff2$/, ""),
        )
        .sort(),
    ).toEqual(["inter-latin-300-normal", "inter-latin-400-normal"]);
  });
});

/** The list of the tasks that have not ended. */
const OPEN = "/api/v1/tasks?pageSize=250&filter=ended%3Dfalse";
const RELATIONS = "/api/v1/taskRelations?pageSize=1000&filter=done%3Dfalse";
const MILESTONES = "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse";
/** The reads the Kanban's first cards wait on, in the order the head sends them: three at once, then each as one answers. */
const CARDS = [OPEN, "/api/v1/board", "/api/v1/machines/board", RELATIONS, MILESTONES];
/** The reads of the Star Map's first picture the head sends at once, and the two it sends as they answer. */
const STAR = [
  OPEN,
  "/api/v1/machines/-/history?pageSize=500&filter=open%3Dtrue%20AND%20latest%3Dtrue",
  "/api/v1/machines?view=FULL&pageSize=25",
];
const BOARD = "/api/v1/board";
const DRAWING = "/api/v1/machines/board/drawing";

type Early = Promise<{ ok: boolean; json: () => Promise<unknown> }>;

describe("index.html's early reads", () => {
  const inline = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(([, body]) => body);
  const start = (
    search = "",
    {
      pathname = "/",
      hash = "",
      phone = false,
      opensOn = "star-map",
      filled = true,
      document = undefined as object | undefined,
      script = inline[0],
    } = {},
  ) => {
    const win: {
      location: { search: string; pathname: string; hash: string };
      innerWidth: number;
      innerHeight: number;
      matchMedia: (q: string) => { matches: boolean };
      addEventListener: () => void;
      __boot?: { prefs: { opensOn: string }; commit: string };
      __earlyRecord?: { id: string; read: unknown };
      __earlyList?: Record<string, Early>;
      __earlyRead?: { name: string; urls?: Record<string, Early> };
    } = {
      location: { search, pathname, hash },
      innerWidth: 1280,
      innerHeight: 720,
      matchMedia: (q) => ({ matches: phone && q === "(max-width: 900px)" }),
      addEventListener: () => {},
    };
    if (filled) win.__boot = { prefs: { opensOn }, commit: "abc1234def" };
    const asked: { url: string; query?: string; operationName?: string; variables?: object }[] = [];
    const parsed: string[] = [];
    const signals: Record<string, AbortSignal | null | undefined> = {};
    const named: RequestInit["headers"][] = [];
    const fetched = (url: string, init: RequestInit) => {
      signals[url] = init.signal;
      named.push(init.headers);
      asked.push({ url, ...JSON.parse(String(init.body ?? "{}")) });
      return Promise.resolve({ ok: true, json: () => spelled((parsed.push(url), Promise.resolve(`read ${url}`))) });
    };
    new Function("window", "fetch", "document", script)(win, fetched, document);
    return { win, asked, parsed, signals, named };
  };

  it.each([
    ["the Kanban's address", "?view=kanban", {}, ["/assets/Kanban.js"]],
    ["a phone, which shows the Kanban for the Star Map's", "?view=star-map", { phone: true }, ["/assets/Kanban.js"]],
    ["a task's address, which opens its dialog", "?view=kanban&task=T-9", {}, ["/assets/Kanban.js", "/assets/Task.js"]],
    ["the Star Map's address", "", {}, []],
    ["the Admin's address", "?view=admin", {}, []],
  ])(
    "asks for the Kanban's code, ahead of the entry script, on %s only if it shows the Kanban",
    (_, search, set, hrefs) => {
      const asked: { rel?: string; href?: string }[] = [];
      const document = { createElement: () => ({}), head: { appendChild: (link: object) => void asked.push(link) } };
      // as the build writes the chunks' names in (vite.config.ts)
      start(search, {
        ...set,
        document,
        script: inline[0]
          .replace("/*starpulse:kanban-code*/", '"/assets/Kanban.js"')
          .replace("/*starpulse:task-code*/", '"/assets/Task.js"'),
      });

      expect(asked.map((link) => [link.rel, link.href])).toEqual(hrefs.map((href) => ["modulepreload", href]));
    },
  );

  it("runs before the bundle's module script, after the place the server writes the page's settings into", () => {
    expect(inline).toHaveLength(1);
    expect(page.indexOf("<script>")).toBeLessThan(page.indexOf('<script type="module"'));
    expect(page.indexOf("<!--starpulse:boot-->")).toBeGreaterThan(-1);
    expect(page.indexOf("<!--starpulse:boot-->")).toBeLessThan(page.indexOf("<script>"));
  });

  it("asks for the Kanban's first cards while the bundle loads, three reads at once, each held under its URL for the stream", async () => {
    const { win, asked } = start("?view=kanban");
    expect(asked).toEqual(CARDS.slice(0, 3).map((url) => ({ url })));
    // all are held from the start, so the page's stream waits on each rather than asking again
    expect([win.__earlyRead!.name, Object.keys(win.__earlyRead!.urls!)]).toEqual(["kanban", CARDS]);
    const read = await win.__earlyRead!.urls![MILESTONES]!;

    expect([read.ok, await read.json()]).toEqual([true, `read ${MILESTONES}`]);
    expect(asked).toEqual(CARDS.map((url) => ({ url })));
  });

  it("names the page and the served release's commit on each early read, the addressed task's too", async () => {
    const { win, named } = start("?view=kanban&task=TASK-1");
    await Promise.all(Object.values(win.__earlyRead!.urls!));

    expect(named).toHaveLength(CARDS.length + 2);
    for (const headers of named)
      expect(headers).toEqual({ "X-StarPulse-Client": "web", "X-StarPulse-Client-Commit": "abc1234def" });
  });

  it("parses the read's body as soon as it answers, while the bundle loads, so the stream finds it parsed", async () => {
    const { win, parsed } = start("?view=kanban");

    expect(parsed).toEqual([]);
    await Promise.all(Object.values(win.__earlyRead!.urls!));

    expect(parsed).toEqual(CARDS);
  });

  it("asks for the Star Map's first picture, three reads at once, then the Board's and its drawing as they answer", async () => {
    const { win, asked } = start();

    expect(win.__earlyRead!.name).toBe("star-map");
    // no finished task, milestone or job read is sent ahead of the map's first draw
    expect(asked.map((a) => a.url)).toEqual(STAR);
    // both are held under their URLs from the start, so the page's stream waits on each rather than asking again
    const [board, drawing] = await Promise.all([BOARD, DRAWING].map((url) => win.__earlyRead!.urls![url]!));
    expect([await board!.json(), await drawing!.json()]).toEqual([`read ${BOARD}`, `read ${DRAWING}`]);
    expect(asked.map((a) => a.url)).toEqual([...STAR, BOARD, DRAWING]);
  });

  it.each([
    ["the Admin opens on the Kanban", "", { opensOn: "kanban" }, "kanban"],
    ["the address names Jobs", "?view=jobs", {}, "kanban"],
    ["the page is phone width", "?view=star-map", { phone: true }, "kanban"],
    ["the address is a retired per-graph one", "", { pathname: "/board", opensOn: "kanban" }, "star-map"],
  ])("reads the view the page opens on when %s", async (_, search, where, view) => {
    const { win, asked } = start(search, where);

    expect(win.__earlyRead!.name).toBe(view);
    expect(asked.map((a) => a.url)).toEqual(view === "kanban" ? CARDS.slice(0, "phone" in where ? 5 : 3) : STAR);
  });

  it.each([
    ["the address names Clusters", "?view=clusters", {}],
    ["the Admin opens on Clusters", "", { opensOn: "clusters" }],
  ])("reads the Clusters view's lists ahead of the Kanban's other first reads when %s", async (_, search, where) => {
    const { win, asked } = start(search, where);

    expect(win.__earlyRead!.name).toBe("kanban");
    expect(asked.map((a) => a.url)).toEqual([OPEN, MILESTONES, RELATIONS]);
    await Promise.all(Object.values(win.__earlyRead!.urls!));
    // a list both draw from is asked once
    expect(asked.map((a) => a.url)).toEqual([OPEN, MILESTONES, RELATIONS, "/api/v1/board", "/api/v1/machines/board"]);
    expect(Object.keys(win.__earlyList!)).toEqual([OPEN, MILESTONES, RELATIONS]);
  });

  it("asks for the Clusters view's first page of tasks while the bundle loads, parsed as it ends, on a desktop alone", async () => {
    const { win, parsed } = start("?view=clusters");
    const list = await win.__earlyList![OPEN]!;

    expect([list.ok, await list.json()]).toEqual([true, `read ${OPEN}`]);
    expect(parsed).toContain(OPEN);
    expect([start("?view=clusters", { phone: true }).win.__earlyList, start("?view=kanban").win.__earlyList]).toEqual([
      undefined,
      undefined,
    ]);
  });

  it("asks for each next page of the Clusters view's list as the one before names it, held for the view alone", async () => {
    const first = OPEN,
      second = `${first}&pageToken=TASK%202`;
    const bodies: Record<string, unknown> = {
      [first]: { nextPageToken: "TASK 2" },
      [second]: { nextPageToken: "" },
    };
    const win: {
      location: { search: string };
      __boot: object;
      __earlyList?: Record<string, Early>;
      __earlyRead?: { urls: Record<string, Early> };
    } = Object.assign({ location: { search: "?view=clusters" }, __boot: {} }, { addEventListener: () => {} });
    const asked: string[] = [];
    new Function("window", "fetch", inline[0]!)(
      win,
      (url: string) => (
        asked.push(url),
        Promise.resolve({ ok: true, json: () => spelled(Promise.resolve(bodies[url] ?? {})) })
      ),
    );
    await win.__earlyList![first];
    await Promise.resolve();

    expect(Object.keys(win.__earlyList!)).toEqual([
      first,
      "/api/v1/milestones?pageSize=250&filter=closed%3Dfalse",
      RELATIONS,
      second,
    ]);
    expect(asked.filter((url) => url === second)).toEqual([second]);
    expect(win.__earlyRead!.urls[second]).toBe(win.__earlyList![second]);
  });

  it("starts no early read of a page the server did not fill, such as the development server's", () => {
    const { win, asked } = start("", { filled: false });

    expect(win.__earlyRead).toBeUndefined();
    expect(asked).toEqual([]);
  });

  it("asks for the record of the task the address names as well, and holds the answer for the boot", async () => {
    const limit = new AbortController().signal,
      timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(limit);
    const { win, asked, signals } = start("?view=kanban&task=TASK-9");

    expect(asked.filter((a) => a.url.startsWith("/api/v1/tasks/"))).toEqual([
      { url: "/api/v1/tasks/TASK-9/record" },
      { url: "/api/v1/tasks/TASK-9/comments?pageSize=250" },
    ]);
    // each given up at a Detail read's limit, so one that never answers cannot leave the modal waiting
    expect([
      signals["/api/v1/tasks/TASK-9/record"],
      signals["/api/v1/tasks/TASK-9/comments?pageSize=250"],
      timeout.mock.calls,
    ]).toEqual([limit, limit, [[DETAIL_TIMEOUT_MS]]]);
    timeout.mockRestore();
    const held = (await win.__earlyRecord!.read) as { json: () => Promise<unknown> };
    expect([win.__earlyRecord?.id, await held.json()]).toEqual(["TASK-9", "read /api/v1/tasks/TASK-9/record"]);
  });

  it("asks for no record when the address names no task", () => {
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
    expect([at("c"), at("root"), at("tip"), at("panel")]).toEqual(
      [...[at("c"), at("root"), at("tip"), at("panel")]].sort((a, b) => a - b),
    );
  });

  it("leaves the navigator and crumb inside #root, where the React page replaces them at its first commit", () => {
    const root = body.slice(at("root"), at("tip"));
    for (const id of ["nav", "crumb"]) expect(root).toContain(`id="${id}"`);
  });
});

describe("index.html after a load the browser aborted", () => {
  const inline = page.match(/<script>([\s\S]*?)<\/script>/)![1]!;
  /** One load of the page in a tab: `kept` is the tab's session storage, which a reload keeps. */
  const load = (kept = new Map<string, string>(), storage = true) => {
    const heard: { type: string; fn: (e: unknown) => void; capture: boolean }[] = [];
    const reload = vi.fn();
    const win = {
      location: { search: "", pathname: "/", hash: "", reload },
      addEventListener: (type: string, fn: (e: unknown) => void, capture = false) =>
        void heard.push({ type, fn, capture }),
      get sessionStorage() {
        if (!storage) throw new Error("storage off");
        return { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v) };
      },
    };
    new Function("window", "fetch", inline)(win, vi.fn());
    const fire = (type: string, event: unknown, resource = false) =>
      heard.filter((h) => h.type === type && (h.capture || !resource)).forEach((h) => h.fn(event));
    // a resource's error does not bubble: only a listener in the capture phase hears it on the window
    return {
      reload,
      kept,
      failed: (tagName: string) => fire("error", { target: { tagName } }, true),
      viewFailed: () => fire("starpulse:view-failed", {}),
      preloadFailed: () => fire("vite:preloadError", {}),
    };
  };

  it.each([
    ["the entry script or a chunk it imports", (tab: ReturnType<typeof load>) => tab.failed("SCRIPT")],
    ["a chunk the view needs", (tab: ReturnType<typeof load>) => tab.viewFailed()],
  ])("reloads when the load of %s fails", (_, fail) => {
    const tab = load();

    fail(tab);

    expect(tab.reload).toHaveBeenCalledTimes(1);
  });

  it("leaves the page alone when something it draws without fails, as an image, a font or a chunk no view waits on", () => {
    const tab = load();

    tab.failed("IMG");
    tab.failed("LINK");
    tab.preloadFailed();

    expect(tab.reload).not.toHaveBeenCalled();
  });

  it("does not reload again when the load it reloaded for fails too, and does for one a minute later", () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(1_000_000);
    const first = load();
    first.viewFailed();

    now.mockReturnValue(1_059_000);
    const second = load(first.kept);
    second.failed("SCRIPT");
    expect(second.reload).not.toHaveBeenCalled();

    now.mockReturnValue(1_061_000);
    second.viewFailed();
    expect(second.reload).toHaveBeenCalledTimes(1);
    now.mockRestore();
  });

  it("does not reload where storage is off, since it could not tell a second failure from the first", () => {
    const tab = load(new Map(), false);

    tab.failed("SCRIPT");

    expect(tab.reload).not.toHaveBeenCalled();
  });
});
