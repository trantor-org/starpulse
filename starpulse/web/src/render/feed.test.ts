import { describe, expect, it } from "vitest";
import { feedOf } from "./feed";
import type { Move } from "./sky";

const alert = (event: string, at: number): Move => ({ machine: "alert", task: "StarPulse Request p95 Slow", at, event, to: event.toLowerCase(), from: null });

describe("feedOf grouping", () => {
  it("shows one item's repeated moves as one line with the latest time and a count, and keeps another move", () => {
    const firing = Array.from({ length: 30 }, (_, i) => alert("FIRING", 100 + i));
    const other = { machine: "delivery", task: "TASK-7", at: 115, event: "PR_OPENED", to: "pr_opened", from: "claimed" };

    const lines = feedOf([...firing, other], [], [], 200);

    expect(lines).toHaveLength(2);
    expect(lines.find((l) => l.where === "alert")).toMatchObject({ at: 129, count: 30, task: "StarPulse Request p95 Slow" });
    expect(lines.find((l) => l.where === "delivery")?.count).toBeUndefined();
  });

  it("keeps a change of state as its own line: firing, resolved, firing is three lines", () => {
    const lines = feedOf([alert("FIRING", 10), alert("RESOLVED", 20), alert("FIRING", 30)], [], [], 100);

    expect(lines.map((l) => [l.what, l.count])).toEqual([["firing", undefined], ["resolved", undefined], ["firing", undefined]]);
  });

  it("keeps a grouped line's key as its count grows, so a hover note on it stays", () => {
    const keyAfter = (n: number) => feedOf(Array.from({ length: n }, (_, i) => alert("FIRING", 10 + i)), [], [], 100)[0].key;

    expect(keyAfter(3)).toBe(keyAfter(2));
  });

  it("shows each line at its step's own time, not the time a burst was queued to play", () => {
    const burst = ["CLAIM", "START", "PR_OPENED"].map((event, i) => ({ machine: "delivery", task: "TASK-7", at: 1600 + i, stamp: 1100 + 200 * i, event, to: event.toLowerCase(), from: null }));

    expect(feedOf(burst, [], [], 2000).map((l) => l.at).sort()).toEqual([1100, 1300, 1500]);
  });
});
