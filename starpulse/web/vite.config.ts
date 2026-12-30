// @ts-expect-error -- no Node types installed; vite runs this config in Node
import { execFileSync } from "node:child_process";
// @ts-expect-error -- as above
import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// src/api/types.gen.ts is built, not tracked: every vite build, dev server and vitest run writes it, and the
// ../schemas/openapi.json it comes from, as it loads this config. `--mode generated` writes neither, for a caller
// that wrote both itself (the browser tests, which can run neither pnpm nor uv).
const genTypes = {
  name: "gen-types",
  config: (_: unknown, { mode }: { mode: string }) => {
    // @ts-expect-error -- `dirname` is Node's
    if (mode !== "generated") execFileSync("pnpm", ["run", "gen:types"], { cwd: import.meta.dirname, stdio: "inherit" });
  },
};

// The API docs page (`GET /swagger`) loads Scalar's prebuilt bundle, which the build copies beside the page.
const scalar = {
  name: "scalar",
  generateBundle(this: { emitFile: (file: { type: "asset"; fileName: string; source: Uint8Array }) => string }) {
    // @ts-expect-error -- `dirname` is Node's
    const bundle = `${import.meta.dirname}/node_modules/@scalar/api-reference/dist/browser/standalone.js`;
    this.emitFile({ type: "asset", fileName: "scalar.js", source: readFileSync(bundle) });
  },
};

// What the Kanban's first cards are drawn by: the view, the page it sits in (`src/main.tsx`) and the models its cards are
// made by (`src/render/hudViews.ts`).
const KANBAN_CODE = ["templates/kanban/Kanban.tsx", "src/mount.tsx", "dags/dagsModel.ts", "kanban/kanbanDerived.ts"];
// What the dialog of a task the address names is drawn by, beside the Kanban's code.
const TASK_CODE = ["kanban/TaskView.tsx"];

// Writes the chunks of KANBAN_CODE and of TASK_CODE, and each chunk they import, into index.html's head script, which
// asks for them on the Kanban's address and a task's. Their names are known only once built.
const kanbanCode = () => {
  let base = "/";
  return {
    name: "kanban-code",
    configResolved: (config: { base: string }) => void (base = config.base),
    transformIndexHtml: {
      order: "post" as const,
      handler(html: string, { bundle = {} }: { bundle?: object }) {
        type Chunk = { fileName: string; facadeModuleId?: string | null; imports?: string[]; isEntry?: boolean };
        const chunks = bundle as Record<string, Chunk>;
        const all = Object.values(chunks);
        // the page's own tags already ask for the entry chunk and what it imports
        const asked = new Set(all.flatMap((c) => (c.isEntry ? [c.fileName, ...(c.imports ?? [])] : [])));
        // the chunks of `code` no list before it asks for
        const hrefs = (code: string[]) => {
          const views = all.filter((c) => code.some((source) => c.facadeModuleId?.endsWith(source)));
          const wanted = new Set(views.map((c) => c.fileName));
          for (const file of wanted) for (const next of chunks[file]?.imports ?? []) wanted.add(next);
          const left = [...wanted].filter((file) => !asked.has(file));
          left.forEach((file) => asked.add(file));
          return left.map((file) => JSON.stringify(base + file)).join(",");
        };
        return html
          .replace("/*starpulse:kanban-code*/", hrefs(KANBAN_CODE))
          .replace("/*starpulse:task-code*/", hrefs(TASK_CODE));
      },
    },
  };
};

// The commit the page is built from, which each request names; "" outside a git checkout, where it names none.
const builtFrom = (): string => {
  try {
    // @ts-expect-error -- `dirname` is Node's
    const options = { cwd: import.meta.dirname, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] };
    return execFileSync("git", ["rev-parse", "HEAD"], options).trim();
  } catch {
    return "";
  }
};

// Built into ../static, which starpulse.runtime.serving.server serves at the site root. The
// output is gitignored: the repo keeps source, and `pnpm --filter @starpulse/web
// build` puts the bundle in place. The views the Board does not draw first are
// chunks the page loads on demand (src/lazyViews.ts).
export default defineConfig({
  plugins: [genTypes, react(), kanbanCode(), scalar],
  define: {
    __BUILT_FROM__: JSON.stringify(builtFrom()),
    "import.meta.env.BUILT_FROM": JSON.stringify(builtFrom()), // `%BUILT_FROM%` in index.html
  },
  build: { outDir: "../static", emptyOutDir: true },
  // `pnpm --filter @starpulse/web dev` reads a running starpulse.runtime.serving.server's snapshot.
  server: { proxy: { "/api": "http://127.0.0.1:8766" } },
  // The stylesheet is read for real so a test can hold its scrolling rules (`src/shared/scroll.test.ts`).
  // A cold CI runner transforms every module on the first test of a file, which can pass the 5 s default, and a busy host stretches a test several times over.
  // Test files share four worker threads, each file in its own VM context: 46 CPU-seconds a run against 99 for a process per file on
  // every core. A context's globals are jsdom's own, so `src/testSetup.ts` adds the User Timing calls jsdom lacks.
  test: { pool: "vmThreads", maxWorkers: 4, setupFiles: ["src/testSetup.ts"], environment: "node", testTimeout: 30_000, css: { include: /style\.css/ } },
});
