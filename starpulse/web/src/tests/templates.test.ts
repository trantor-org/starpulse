import { describe, expect, it } from "vitest";

// A built-in template draws what its host hands it: it holds no grouping, count or layout function, and imports its own folder and
// `src/host/` alone. The templates are whatever folders `src/templates` holds, so a new one is bounded without being named here.
const sources = import.meta.glob<string>("/src/templates/**/*.{js,jsx,ts,tsx}", { query: "?raw", import: "default", eager: true });

/** The functions that grouped, counted or laid out a board in the page, and whose work the server or the host now does. */
const DERIVATIONS = [
  "assigneeOptions", "boardCount", "chainOf", "chainRole", "columnsOf", "crossOf", "holdCounts", "holders", "labelSuggestions", "layout",
  "milestoneOptions", "milestoneOutline", "stackOf", "stacksOf", "unheldShown", "whyHidden",
];
const DERIVATION = new RegExp(`\\b(${DERIVATIONS.join("|")})\\b`, "g");

/** A relative specifier of `from`, `import` or `import()`. */
const SPECIFIER = /(?:\bfrom|\bimport(?:\s*\()?)\s*["'](\.[^"']*)["']/g;

function offenders(files: Record<string, string>): string[] {
  return Object.entries(files).flatMap(([path, text]) => {
    const own = /^\/src\/templates\/[^/]+\//.exec(path)![0];
    const outside = [...text.matchAll(SPECIFIER)].flatMap(([, specifier]) => {
      const target = new URL(specifier, `file://${path}`).pathname;
      return target.startsWith(own) || target.startsWith("/src/host/") ? [] : [`${path} imports ${specifier}`];
    });
    return [...outside, ...[...text.matchAll(DERIVATION)].map(([name]) => `${path} holds ${name}`)];
  });
}

describe("built-in templates", () => {
  it("hold no grouping, count or layout function and import their folder and the host alone", () => {
    expect(Object.keys(sources)).not.toEqual([]);
    expect(offenders(sources)).toEqual([]);
  });

  it("are refused a milestone outline of their own, and any import past the host", () => {
    const kanban = "/src/templates/kanban/Kanban.tsx";

    expect(offenders({ [kanban]: `${sources[kanban]}\nconst outline = milestoneOutline(cards, roles);\n` })).toEqual([`${kanban} holds milestoneOutline`]);
    expect(offenders({ [kanban]: 'import { a } from "../../features/kanban/kanbanModel";\nimport b from "./own";\nimport c from "../../host/kanban";' })).toEqual([
      `${kanban} imports ../../features/kanban/kanbanModel`,
    ]);
  });
});
