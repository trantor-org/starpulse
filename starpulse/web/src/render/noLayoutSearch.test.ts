// The page draws each level from the places the server sends (`geometry`): it ships no layout search of its own.
import { describe, expect, it } from "vitest";
import pkg from "../../package.json";

const sources = import.meta.glob<string>(["/src/**/*.{ts,tsx}", "!/src/**/*.test.*", "!/src/tests/**"], {
  eager: true,
  query: "?raw",
  import: "default",
});
/** Graph-layout engines, and the solvers a layout search is written over. */
const SEARCHES = /elkjs|dagre|graphviz|cytoscape|d3-force|d3-dag|webcola|kiwi\.js|highs|glpk|javascript-lp-solver/;
/** What a breadth-first walk of a machine is written with: a depth per state, taken off a queue. */
const BREADTH_FIRST = /\bdepth\[[^\]]+\]\s*=\s*depth\[|\blayers\(|\bordOf\b/;
/** An import of one. */
const IMPORTED = new RegExp(`from\\s+["'][^"']*(${SEARCHES.source})`);

describe("the page bundle", () => {
  it("depends on no layout engine or solver", () => {
    expect(Object.keys(pkg.dependencies).filter((name) => SEARCHES.test(name))).toEqual([]);
    expect(Object.keys(sources).length).toBeGreaterThan(50);
    expect(
      Object.entries(sources)
        .filter(([, code]) => IMPORTED.test(code))
        .map(([file]) => file),
    ).toEqual([]);
  });

  it("carries no breadth-first machine layout: a machine's columns, rows and name sides come from its ledger", () => {
    expect(
      Object.entries(sources)
        .filter(([, code]) => BREADTH_FIRST.test(code))
        .map(([file]) => file),
    ).toEqual([]);
  });
});
