// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import kanban from "../../../schemas/views/kanban.graphql?raw";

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
  const start = (search = "") => {
    const win: { location: { search: string }; __earlyRecord?: { id: string; read: unknown }; __earlyRead?: { view: Promise<{ query: string }>; read: Promise<unknown> } } = { location: { search } };
    const asked: { url: string; query?: string; operationName?: string; variables?: object }[] = [];
    const fetched = (url: string, init: RequestInit) => {
      asked.push({ url, ...JSON.parse(String(init.body ?? "{}")) });
      return url === "/api/views/kanban" ? Promise.resolve(Response.json({ name: "kanban", query: kanban })) : `read ${url}`;
    };
    new Function("window", "fetch", inline[0])(win, fetched);
    return { win, asked };
  };

  it("runs before the bundle's module script", () => {
    expect(inline).toHaveLength(1);
    expect(page.indexOf("<script>")).toBeLessThan(page.indexOf('<script type="module"'));
  });

  it("asks for the Kanban's stored view while the bundle loads, then runs its query by name, and holds both answers for the stream", async () => {
    const { win, asked } = start("?view=kanban");

    expect(await win.__earlyRead!.view).toEqual({ name: "kanban", query: kanban });
    expect(await win.__earlyRead!.read).toBe("read /graphql");
    expect(asked).toEqual([{ url: "/api/views/kanban" }, { url: "/graphql", query: kanban, operationName: "Kanban" }]);
  });

  it("asks for the Board on every view, since the stream reads it whichever view opens", () => {
    expect(start().asked).toEqual([{ url: "/api/views/kanban" }]);
  });

  it("asks for the record of the task the address names as well, and holds the answer for the boot", () => {
    const { win, asked } = start("?view=kanban&task=TASK-9");

    expect(asked.map((a) => a.query)).toEqual([undefined, "query($id: ID!) { task(id: $id) { record } }"]);
    expect(asked[1].variables).toEqual({ id: "TASK-9" });
    expect(win.__earlyRecord).toEqual({ id: "TASK-9", read: "read /graphql" });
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
