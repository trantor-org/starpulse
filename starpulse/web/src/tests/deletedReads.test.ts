import { describe, expect, it } from "vitest";

// The page reads no history and places no star on the server's say: every read is a list or detail read and the Tasks stream. This lists what the page used to read
// or work out another way, so a later change that brings one back fails here. The page's own geometry (`transit.ts`) stays: placement in the browser is
// its job (TASK-19912).
const sources = import.meta.glob<string>(["/src/**/*.{js,jsx,ts,tsx}", "!/src/**/*.test.*", "!/src/tests/**"], {
  query: "?raw",
  import: "default",
  eager: true,
});

const DELETED = [
  "HistoryReplay",
  "HistoryLane",
  "HistoryMachine",
  "createHistory",
  "api/history",
  "history.replay",
  "history.lane",
  "history.machine",
  "StarMapRows",
  "StarMapChanges",
];
const DELETED_NAMES = new RegExp(DELETED.map((name) => name.replaceAll(".", "\\.")).join("|"), "g");

const offenders = (files: Record<string, string>) =>
  Object.entries(files).flatMap(([path, text]) =>
    [...text.matchAll(DELETED_NAMES)].map(([name]) => `${path} holds ${name}`),
  );

describe("the page's source", () => {
  it("holds none of the reads and allocations the list and detail reads replaced", () => {
    expect(Object.keys(sources)).not.toEqual([]);
    expect(offenders(sources)).toEqual([]);
  });

  it("fails a source that brings a deleted read back", () => {
    expect(
      offenders({ "/src/api/x.ts": "import { createHistory } from './history';\nconst q = 'query HistoryReplay';" }),
    ).toEqual(["/src/api/x.ts holds createHistory", "/src/api/x.ts holds HistoryReplay"]);
  });
});
