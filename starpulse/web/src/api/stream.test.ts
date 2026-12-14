import { describe, expect, it } from "vitest";

describe("the page's sources", () => {
  const sources = import.meta.glob<string>(["../**/*.ts", "../**/*.tsx", "!../**/*.test.ts", "!../**/*.test.tsx", "!../api/types.gen.ts"], { query: "?raw", import: "default", eager: true });

  it("name no snapshot endpoint and keep no timed poll of one: every flow arrives over the stream", () => {
    const polling = Object.entries(sources).filter(([, text]) => /api\/snapshot|fetchSnapshot|\bpoll/i.test(text));

    expect(Object.keys(sources).length).toBeGreaterThan(5);
    expect(polling.map(([file]) => file)).toEqual([]);
  });

  it("keeps no timed GET refresh for level", () => {
    // clock-only setInterval (ago stamps) may share a file with apiFetch; ban the live-data refresh patterns
    const text = Object.entries(sources)
      .filter(([file]) => /orbit\/levelData/.test(file))
      .map(([, body]) => body)
      .join("\n");
    expect(text).not.toMatch(/setInterval/);
    expect(text).not.toMatch(/REFRESH_MS/);
  });

  it("keeps no timed refresh anywhere but the clock-only and non-data timers", () => {
    // each allowed timer repaints a clock stamp, a DOM busy state or a simulator (the drill-in's replay and move animation); none refetches live data
    const clockOnly = /\/(App\.tsx|Kanban\.tsx|Dags\.tsx|SunsDrillIn\.tsx|reload\.ts|renderer\.ts|boardFeed\.ts)$/;
    const timed = Object.entries(sources)
      .filter(([file, text]) => !clockOnly.test(file) && /setInterval|REFRESH_MS/.test(text))
      .map(([file]) => file);
    const refreshing = Object.entries(sources)
      .filter(([, text]) => /REFRESH_MS/.test(text))
      .map(([file]) => file);
    const idle = Object.entries(sources)
      .filter(([file, text]) => clockOnly.test(file) && !/setInterval/.test(text))
      .map(([file]) => file);

    expect(timed).toEqual([]);
    expect(refreshing).toEqual([]);
    // an allowlisted file that no longer holds a timer is a stale entry: drop it from the list
    expect(idle).toEqual([]);
  });
});
