import { describe, expect, it } from "vitest";
import { feedOf } from "./feed";
import type { Move } from "./sky";

const alert = (event: string, at: number): Move => ({ machine: "alert", task: "StarPulse Request p95 Slow", at, event, to: event.toLowerCase(), from: null });

describe("feedOf state changes", () => {
  it("shows one item's repeated moves to the same state as one line, with no count, and keeps another move", () => {
    const firing = Array.from({ length: 30 }, (_, i) => alert("FIRING", 100 + i));
    const other = { machine: "delivery", task: "TASK-7", at: 115, event: "PR_OPENED", to: "pr_opened", from: "claimed" };

    const lines = feedOf([...firing, other], [], [], 200);

    expect(lines).toHaveLength(2);
    expect(lines.find((l) => l.where === "alert")).toEqual({ key: "malert:StarPulse Request p95 Slow:FIRING:100", at: 100, who: "StarPulse Request p95 Slow", what: "firing", where: "alert", task: "StarPulse Request p95 Slow" });
  });

  it("keeps a change of state as its own line: firing, resolved, firing is three lines", () => {
    const lines = feedOf([alert("FIRING", 10), alert("RESOLVED", 20), alert("FIRING", 30)], [], [], 100);

    expect(lines.map((l) => l.what)).toEqual(["firing", "resolved", "firing"]);
  });

  it("never shows a self-loop, so ten GREEN start->start steps add no line", () => {
    const green = Array.from({ length: 10 }, (_, i) => ({ machine: "review_fix", task: "TASK-9", at: 10 + i, event: "GREEN", to: "start", from: "start" }));

    const lines = feedOf(green, [], [], 100);

    expect(lines.filter((l) => l.where === "review_fix")).toHaveLength(0);
  });

  it("drops a step to the state the item is already in, even under another event name", () => {
    const steps = [
      { machine: "delivery", task: "TASK-7", at: 10, event: "CLAIM", to: "claimed", from: "ready" },
      { machine: "delivery", task: "TASK-7", at: 20, event: "RECLAIM", to: "claimed", from: null },
    ];

    expect(feedOf(steps, [], [], 100).map((l) => l.what)).toEqual(["claim"]);
  });

  it("shows a session's stop after a tool use took it back to active, since the stop changes its state again", () => {
    const step = (event: string, at: number, from: string | null, to: string) => ({ machine: "harness", task: "TASK-5", at, event, from, to });
    const steps = [step("SESSION_STARTED", 10, null, "active"), step("SESSION_STOPPED", 11, "active", "stopped"), step("TOOL_USED", 12, "stopped", "active"), step("SESSION_STOPPED", 13, "active", "stopped")];

    expect(feedOf(steps, [], [], 100).map((l) => [l.what, l.at])).toEqual([["session_stopped", 13], ["session_stopped", 11], ["session_started", 10]]);
  });

  it("shows each line at its step's own time, not the time a burst was queued to play", () => {
    const burst = ["CLAIM", "START", "PR_OPENED"].map((event, i) => ({ machine: "delivery", task: "TASK-7", at: 1600 + i, stamp: 1100 + 200 * i, event, to: event.toLowerCase(), from: null }));

    expect(feedOf(burst, [], [], 2000).map((l) => l.at).sort()).toEqual([1100, 1300, 1500]);
  });
});
