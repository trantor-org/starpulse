import { describe, expect, it } from "vitest";

// A feature imports `api/`, `render/`, `shared/` and its own folder, never another feature's. It reaches the wire only through
// `api/`, so its code never imports the App that composes the features; its tests may. The features are whatever folders
// `src/features` holds, so a new one is bounded without being named here.
const sources = import.meta.glob<string>("/src/features/**/*.{js,jsx,ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
});

/** A relative specifier of `from`, `import`, `import()` or a vitest module mock. */
const SPECIFIER = /(?:\bfrom|\bimport(?:\s*\()?|\bvi\.(?:mock|doMock|importActual|importMock)\()\s*["'](\.[^"']*)["']/g;

const featureOf = (path: string) => /^\/src\/features\/([^/]+)/.exec(path)?.[1];

function offenders(files: Record<string, string>): string[] {
  return Object.entries(files).flatMap(([path, text]) =>
    [...text.matchAll(SPECIFIER)].flatMap(([, specifier]) => {
      const target = new URL(specifier, `file://${path}`).pathname;
      const other = featureOf(target);
      const crosses = other !== undefined && other !== featureOf(path);
      const composes = !path.includes(".test.") && /^\/src\/(App|main)(\.tsx)?$/.test(target);
      return crosses || composes ? [`${path} imports ${specifier}`] : [];
    }),
  );
}

describe("feature boundaries", () => {
  it("keeps every feature to its own folder", () => {
    expect(Object.keys(sources)).not.toEqual([]);
    expect(offenders(sources)).toEqual([]);
  });

  it("refuses another feature's module however it is named, and the App outside a test", () => {
    const fed = {
      "/src/features/admin/a.ts": 'import { ROUTE } from "../scheduler/scheduler";',
      "/src/features/scheduler/b.test.tsx":
        'import type { X } from "../admin/theme/c";\nvi.mock("../kanban/move");\nawait import("../dags");',
      "/src/features/admin/theme/d.ts": 'export { y } from "../../../App";\nimport "../../dags/z.css";',
      "/src/features/admin/theme/ok.ts":
        'import a from "../adminPrefs";\nimport b from "../../../api/apiFetch";\nimport c from "react";',
      "/src/features/admin/ok.test.ts": 'import { App } from "../../App";',
    };
    expect(offenders(fed)).toEqual([
      "/src/features/admin/a.ts imports ../scheduler/scheduler",
      "/src/features/scheduler/b.test.tsx imports ../admin/theme/c",
      "/src/features/scheduler/b.test.tsx imports ../kanban/move",
      "/src/features/scheduler/b.test.tsx imports ../dags",
      "/src/features/admin/theme/d.ts imports ../../../App",
      "/src/features/admin/theme/d.ts imports ../../dags/z.css",
    ]);
  });
});
