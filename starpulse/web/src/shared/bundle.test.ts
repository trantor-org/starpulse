// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { execFile } from "node:child_process";
// @ts-expect-error Node-only, as above.
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
// @ts-expect-error Node-only, as above.
import { tmpdir } from "node:os";
// @ts-expect-error Node-only, as above.
import { join } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

/** The entry chunk of the build that held every view in it (main before TASK-3337), in bytes. The split entry must be smaller. */
const UNSPLIT_ENTRY_BYTES = 566_872;
/** The views the Board does not draw first: each loads on demand, so none belongs to the entry chunk. */
const LAZY_VIEWS = ["templates/kanban/Kanban.tsx", "features/dags/Dags.tsx", "features/admin/Admin.tsx"];
/** The other views load after the Board's first paint; none belongs to the sync first-paint chunks. */
const LAZY_BOARD_EXTRAS = ["features/kanban/kanban.ts", "features/dags/dags.ts"];

const root = new URL("../..", import.meta.url).pathname;
const vite = join(root, "node_modules/.bin/vite");

/** `vite build` into `out` as production, with source maps so each chunk says which source files it holds. */
function build(out: string): Promise<void> {
  return new Promise((done, fail) => {
    execFile(
      vite,
      ["build", "--outDir", out, "--emptyOutDir", "--sourcemap", "--logLevel", "silent"],
      {
        cwd: root,
        // @ts-expect-error Node-only, as above.
        env: { ...process.env, NODE_ENV: "production" },
      },
      (err: unknown) => (err ? fail(err) : done()),
    );
  });
}

/** Each script chunk in a build's `assets/`: its size and the source files it holds. */
function chunks(out: string): { name: string; bytes: number; sources: string[] }[] {
  const files: string[] = readdirSync(join(out, "assets"));
  return files
    .filter((f) => f.endsWith(".js"))
    .map((name) => ({
      name,
      bytes: readFileSync(join(out, "assets", name)).length,
      // the bundler's own helper chunk, when the build emits one, holds no source file and has no map
      sources: existsSync(join(out, "assets", `${name}.map`))
        ? (JSON.parse(readFileSync(join(out, "assets", `${name}.map`), "utf8")).sources as string[])
        : [],
    }));
}

const holds = (sources: string[], view: string) => sources.some((s) => s.endsWith(view));

describe("the built page", () => {
  let served: string;
  beforeAll(async () => {
    served = mkdtempSync(join(tmpdir(), "starpulse-served-"));
    await build(served);
  }, 120_000);
  afterAll(() => rmSync(served, { recursive: true, force: true }));

  it("evaluates a smaller entry chunk than the unsplit build, with none of the views the Board does not draw first", () => {
    const html = readFileSync(join(served, "index.html"), "utf8");
    const entry = /<script type="module"[^>]*src="\/assets\/([^"]+)"/.exec(html)![1];
    const main = chunks(served).find((c) => c.name === entry)!;
    expect(main.bytes).toBeLessThan(UNSPLIT_ENTRY_BYTES);
    expect(LAZY_VIEWS.filter((v) => holds(main.sources, v))).toEqual([]);
  });

  it("keeps the other views out of the sync first-paint chunks", () => {
    const html = readFileSync(join(served, "index.html"), "utf8");
    const entry = /<script type="module"[^>]*src="\/assets\/([^"]+)"/.exec(html)![1];
    const preloads = [...html.matchAll(/modulepreload[^>]*href="\/assets\/([^"]+)"/g)].map((m) => m[1]);
    const sync = chunks(served).filter((c) => c.name === entry || preloads.includes(c.name));
    const sources = sync.flatMap((c) => c.sources);
    expect(LAZY_BOARD_EXTRAS.filter((v) => holds(sources, v))).toEqual([]);
  });

  it("names the Kanban's code in the page's head, for it to ask for ahead of the entry script", () => {
    const html = readFileSync(join(served, "index.html"), "utf8");
    const list = /var kanbanCode = (\[[^\]]*\]);/.exec(html)![1];
    const named = (JSON.parse(list) as string[]).map((href) => href.replace("/assets/", ""));
    const sources = chunks(served).flatMap((c) => (named.includes(c.name) ? c.sources : []));
    // the page and the models its cards draw from too: one left out is asked for only once the entry script has run
    const needed = ["templates/kanban/Kanban.tsx", "src/mount.tsx", "dags/dagsModel.ts", "kanban/kanbanDerived.ts"];
    expect(needed.filter((source) => !holds(sources, source))).toEqual([]);
  });

  it("asks for the task dialog's code only on an address that names a task, so the first cards do not wait on it", () => {
    const html = readFileSync(join(served, "index.html"), "utf8");
    const sources = (list: string) => {
      const named = JSON.parse(new RegExp(`var ${list} = (\\[[^\\]]*\\]);`).exec(html)![1]) as string[];
      return chunks(served).flatMap((c) => (named.includes(`/assets/${c.name}`) ? c.sources : []));
    };
    const dialog = ["kanban/TaskView.tsx", "kanban/Markdown.tsx"];
    expect(dialog.filter((source) => holds(sources("kanbanCode"), source))).toEqual([]);
    expect(dialog.filter((source) => !holds(sources("taskCode"), source))).toEqual([]);
  });

  it("still ships every view, each in a chunk the page loads on demand", () => {
    const all = chunks(served).flatMap((c) => c.sources);
    expect(LAZY_VIEWS.filter((v) => !holds(all, v))).toEqual([]);
  });
});
