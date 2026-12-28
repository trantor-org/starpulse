import { describe, expect, it } from "vitest";

// Shared page code never names a view: a view's own code stays in its own folder.
const RECORD = "docs/adr/starpulse-views-are-template-cards-bound-in-starpulse-toml.md";

const sources = import.meta.glob<string>(
  ["./**/*.{ts,tsx,css}", "../index.html", "!./**/*.test.{ts,tsx}", "!./**/*.gen.ts", "!./tests/**"],
  { query: "?raw", import: "default", eager: true },
);

/** Today's uses in each shared file. A count only goes down. */
const LISTED: Record<string, number> = {
  "App.tsx": 47,
  "api/clusters.ts": 1,
  "api/pageStream.ts": 6,
  "boot.ts": 7,
  "features/admin/Admin.tsx": 3,
  "features/admin/adminPrefs.ts": 3,
  "host/derive.ts": 2,
  "host/kanban.ts": 19,
  "kanbanView.ts": 2,
  "lazyViews.ts": 3,
  "main.tsx": 3,
  "render/boardFeed.ts": 1,
  "render/hud.ts": 2,
  "render/hudCompose.ts": 1,
  "render/hudViews.ts": 6,
  "render/panels.ts": 1,
  "render/renderer.ts": 4,
  "render/rendererTypes.ts": 1,
  "render/taskTitles.ts": 1,
  "render/traceDraw.ts": 2,
  "shared/boardKeep.ts": 1,
  "shared/nav.ts": 18,
  "../index.html": 10,
};

const NAME = /(["'`])(?:kanban|star-map|clusters|jobs)\1/g;
const PATH = /(["'`])((?:\.{1,2}|\/src)\/[^"'`\n]*)\1/g;
// Every features/ and templates/ folder is a view's own, but the two the Admin page draws.
const VIEW_FOLDER = /^\/src\/(?:templates|features(?!\/(?:admin|scheduler)(?:\/|$)))(?:\/|$)/;

const inSrc = (path: string, file: string) => new URL(path, `file:///src/${file}`).pathname;

/** The line of each quoted view name and each path into a view's folder, one entry per use. */
function uses(src: string, file: string): number[] {
  if (VIEW_FOLDER.test(`/src/${file}`)) return [];
  const paths = [...src.matchAll(PATH)].filter((m) => VIEW_FOLDER.test(inSrc(m[2], file)));
  return [...src.matchAll(NAME), ...paths].map((m) => src.slice(0, m.index).split("\n").length).sort((a, b) => a - b);
}

/** One message for each file whose uses differ from its listed count. */
function viewNameViolations(files: Record<string, string>, listed: Record<string, number>): string[] {
  const found = new Map(Object.entries(files).map(([key, src]) => [key.replace(/^\.\//, ""), src]));
  return [...new Set([...found.keys(), ...Object.keys(listed)])].flatMap((file) => {
    const lines = uses(found.get(file) ?? "", file);
    const allowed = listed[file] ?? 0;
    if (lines.length === allowed) return [];
    const counts = `${file}: view uses ${lines.length}, listed ${allowed}`;
    return lines.length > allowed
      ? [`${counts}, on lines ${lines.join(", ")}. Shared page code never names a view: ${RECORD}`]
      : [`${counts}: lower its count in viewNames.guard.test.ts`];
  });
}

const refusal = (file: string, count: number, lines: string) =>
  `${file}: view uses ${count}, listed 0, on lines ${lines}. Shared page code never names a view: ${RECORD}`;

describe("view name guard", () => {
  it("finds today's shared code naming views only as often as listed", () => {
    expect(viewNameViolations(sources, LISTED)).toEqual([]);
  });

  it("refuses a quoted view name in a shared file, naming the file and line", () => {
    const src = 'const a = view;\nif (a === "kanban") go(\'star-map\', `jobs`);\nconst b = "clusters";';
    expect(viewNameViolations({ "./shared/nav.ts": src }, {})).toEqual([refusal("shared/nav.ts", 4, "2, 2, 2, 3")]);
  });

  it("refuses every form of import from a view's folder, from any depth", () => {
    const src = [
      'import { a } from "./features/kanban/a";',
      'const b = () => import("./features/clusters/B");',
      'import "./templates/kanban";',
    ].join("\n");
    expect(viewNameViolations({ "./App.tsx": src }, {})).toEqual([refusal("App.tsx", 3, "1, 2, 3")]);
    expect(viewNameViolations({ "./features/admin/A.tsx": 'import { c } from "../dags/c";' }, {})).toEqual([
      refusal("features/admin/A.tsx", 1, "1"),
    ]);
    expect(viewNameViolations({ "../index.html": '<script>import("/src/features/level/d")</script>' }, {})).toEqual([
      refusal("../index.html", 1, "1"),
    ]);
  });

  it("lets a view's own folder name itself, and shared code import the Admin page and say a name unquoted", () => {
    const files = {
      "./features/kanban/a.ts": 'const v = "kanban"; import "./b";',
      "./templates/kanban/c.ts": 'import { d } from "../../features/kanban/d";',
      "./App.tsx":
        'import { A } from "./features/admin/Admin";\nimport "./features/scheduler/S";\nconst k = { jobs: 1 };',
    };
    expect(viewNameViolations(files, {})).toEqual([]);
  });

  it("says to lower the count of a file that has fewer uses than listed, or is gone", () => {
    expect(viewNameViolations({ "./shared/nav.ts": 'go("jobs");' }, { "shared/nav.ts": 2, "gone.ts": 1 })).toEqual([
      "shared/nav.ts: view uses 1, listed 2: lower its count in viewNames.guard.test.ts",
      "gone.ts: view uses 0, listed 1: lower its count in viewNames.guard.test.ts",
    ]);
  });
});
