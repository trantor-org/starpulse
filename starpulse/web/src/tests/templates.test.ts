import { describe, expect, it } from "vitest";
import * as dagsModel from "../features/dags/dagsModel";

// A built-in template draws what its host hands it: it holds no grouping, count or layout function, and imports its own folder and
// `src/host/` alone. The templates are whatever folders `src/templates` holds, so a new one is bounded without being named here.
const sources = import.meta.glob<string>("/src/templates/**/*.{js,jsx,ts,tsx}", { query: "?raw", import: "default", eager: true });

/** What the Jobs view derived in the page and the server's `list` view query now decides (`runHours` is the model's own field, so it is not named here). */
const JOBS_DERIVATIONS = ["dagFacts", "jobRuns", "runLine", "runNote", "withJobs"];

/** The functions that grouped, counted or laid out a board in the page, and whose work the server or the host now does. */
const DERIVATIONS = [
  "assigneeOptions", "boardCount", "chainOf", "chainRole", "columnsOf", "crossOf", "holdCounts", "holders", "labelSuggestions", "layout",
  "milestoneOptions", "milestoneOutline", "stackOf", "stacksOf", "unheldShown", "whyHidden",
  ...JOBS_DERIVATIONS,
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

// The host data hook narrows what the server derived to the operator's Interaction state; the stacking, hold, outline and option-count rules it
// once ran on the cards it held belong to the server (ADR: StarPulse Reads Are REST Resources and the Page Draws Server-Built View Models, decision 1).
const hostSources = import.meta.glob<string>("/src/host/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true });
const SERVER_DERIVATIONS = ["assigneeOptions", "crossOf", "holdCounts", "holders", "labelSuggestions", "milestoneOptions", "milestoneOutline", "stacksOf"];
/** A function or constant the host defines by one of those names; the server's own fields of the same name (`derived.holders`) are no definition. */
const SERVER_DERIVATION = new RegExp(`\\b(?:function|const|let)\\s+(${SERVER_DERIVATIONS.join("|")})\\b`, "g");
const holding = (files: Record<string, string>) => Object.entries(files).flatMap(([path, text]) => [...text.matchAll(SERVER_DERIVATION)].map(([, name]) => `${path} holds ${name}`));

describe("the host data hook", () => {
  it("holds no stacking, hold, outline or option-count function: the server derives them", () => {
    expect(Object.keys(hostSources)).toContain("/src/host/derive.ts");
    expect(holding(hostSources)).toEqual([]);
  });

  it("is refused one that is added", () => {
    const derive = "/src/host/derive.ts";

    expect(holding({ [derive]: `${hostSources[derive]}\nexport const holdCounts = () => new Map();\n` })).toEqual([`${derive} holds holdCounts`]);
  });
});

describe("the Jobs view", () => {
  const JOBS = new RegExp(`\\b(${JOBS_DERIVATIONS.join("|")})\\b`, "g");
  const code = import.meta.glob<string>(["/src/**/*.{ts,tsx}", "!/src/**/*.test.*", "!/src/tests/**", "!/src/api/types.gen.ts"], { query: "?raw", import: "default", eager: true });

  it("holds no derivation the server's `list` view query now does, in any source file", () => {
    expect(Object.keys(code)).not.toEqual([]);
    expect(Object.entries(code).flatMap(([path, text]) => [...text.matchAll(JOBS)].map(([name]) => `${path} holds ${name}`))).toEqual([]);
  });

  it("exports from dagsModel none of the functions that built a row, a pane, an order or a group", () => {
    const gone = ["rows", "panes", "order", "group", "runNote", "runLine", "jobRuns", "dagFacts", "withJobs", "runHours", "FRESH"];

    expect(Object.keys(dagsModel).filter((name) => gone.includes(name))).toEqual([]);
  });
});
