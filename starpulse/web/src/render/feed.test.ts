import { describe, expect, it } from "vitest";
import type { FlowSnapshot } from "../api";
import { feedOf, heldTasks, rowName } from "./feed";
import type { Move } from "./sky";

const alert = (event: string, at: number): Move => ({ machine: "alert", task: "StarPulse Request p95 Slow", at, event, to: event.toLowerCase(), from: null });

describe("feedOf state changes", () => {
  it("shows one item's repeated moves to the same state as one line, with no count, and keeps another move", () => {
    const firing = Array.from({ length: 30 }, (_, i) => alert("FIRING", 100 + i));
    const other = { machine: "delivery", task: "TASK-7", at: 115, event: "PR_OPENED", to: "pr_opened", from: "claimed" };

    const lines = feedOf([...firing, other], 200);

    expect(lines).toHaveLength(2);
    expect(lines.find((l) => l.where === "alert")).toEqual({ key: "malert:StarPulse Request p95 Slow:FIRING:100", at: 100, who: "StarPulse Request p95 Slow", what: "firing", where: "alert", task: "StarPulse Request p95 Slow" });
  });

  it("keeps a change of state as its own line: firing, resolved, firing is three lines", () => {
    const lines = feedOf([alert("FIRING", 10), alert("RESOLVED", 20), alert("FIRING", 30)], 100);

    expect(lines.map((l) => l.what)).toEqual(["firing", "resolved", "firing"]);
  });

  it("never shows a self-loop, so ten GREEN start->start steps add no line", () => {
    const green = Array.from({ length: 10 }, (_, i) => ({ machine: "review_fix", task: "TASK-9", at: 10 + i, event: "GREEN", to: "start", from: "start" }));

    const lines = feedOf(green, 100);

    expect(lines.filter((l) => l.where === "review_fix")).toHaveLength(0);
  });

  it("shows an actor fault that moved no task though it leaves the task where it stands", () => {
    const steps = [
      { machine: "board", task: "TASK-7", at: 10, event: "START", to: "in_progress", from: "ready" },
      { machine: "board", task: "TASK-7", at: 20, event: "ACTOR_FAULT_UNMOVED", to: "in_progress", from: "in_progress" },
    ];

    expect(feedOf(steps, 100).map((l) => l.what)).toEqual(["actor_fault_unmoved", "start"]);
  });

  it("drops a step to the state the item is already in, even under another event name", () => {
    const steps = [
      { machine: "delivery", task: "TASK-7", at: 10, event: "CLAIM", to: "claimed", from: "ready" },
      { machine: "delivery", task: "TASK-7", at: 20, event: "RECLAIM", to: "claimed", from: null },
    ];

    expect(feedOf(steps, 100).map((l) => l.what)).toEqual(["claim"]);
  });

  it("shows a session's stop after a tool use took it back to active, since the stop changes its state again", () => {
    const step = (event: string, at: number, from: string | null, to: string) => ({ machine: "harness", task: "TASK-5", at, event, from, to });
    const steps = [step("SESSION_STARTED", 10, null, "active"), step("SESSION_STOPPED", 11, "active", "stopped"), step("TOOL_USED", 12, "stopped", "active"), step("SESSION_STOPPED", 13, "active", "stopped")];

    expect(feedOf(steps, 100).map((l) => [l.what, l.at])).toEqual([["session_stopped", 13], ["session_stopped", 11], ["session_started", 10]]);
  });

  it("shows each line at its step's own time, not the time a burst was queued to play", () => {
    const burst = ["CLAIM", "START", "PR_OPENED"].map((event, i) => ({ machine: "delivery", task: "TASK-7", at: 1600 + i, stamp: 1100 + 200 * i, event, to: event.toLowerCase(), from: null }));

    expect(feedOf(burst, 2000).map((l) => l.at).sort()).toEqual([1100, 1300, 1500]);
  });
});

describe("feedOf session names", () => {
  const LOCAL = "92ead411-c78b-4454-a63e-fcae6a3d6259";
  const HEX = /[0-9a-f]{8}/i;
  const ended = (task: string): Move => ({ machine: "harness", task, at: 10, event: "SESSION_ENDED", to: "ended", from: "active" });
  const board = {
    agents: [{ id: "TASK-6160", assignee: "https://claude.ai/code/session_01AbCdEf", session_activity: { state: "working", session: LOCAL } }],
  } as unknown as FlowSnapshot;

  it("names a session keyed by its local id for the task whose pin is its cloud URL", () => {
    const [line] = feedOf([ended(LOCAL)], 20, heldTasks(board));

    expect(line).toMatchObject({ who: "TASK-6160", task: "TASK-6160" });
  });

  it("keeps naming an ended session's line for its task once the board no longer shows the session", () => {
    const held = heldTasks({ agents: [] } as unknown as FlowSnapshot, heldTasks(board));

    expect(feedOf([ended(LOCAL)], 20, held)[0].who).toBe("TASK-6160");
  });

  it("names a machine row keyed by a session UUID for its machine, and a task row for its task", () => {
    expect(rowName({ task: LOCAL, title: LOCAL }, "harness")).toBe("harness");
    expect(rowName({ task: "TASK-7", title: "TASK-7" }, "delivery")).toBe("TASK-7");
  });

  it("never labels a line with a session UUID or its 8-hex prefix", () => {
    const v5 = "6f1c2b3a-9d8e-5f7a-8b6c-1d2e3f4a5b6c";

    const digest = "c0cfdd4a1f6f".padEnd(64, "0");

    const lines = feedOf([ended(LOCAL), { ...ended(v5), at: 11 }, { ...ended(digest), at: 12 }], 20, heldTasks(board));

    expect(lines.map((l) => l.who)).toEqual(["harness", "harness", "TASK-6160"]);
    expect(lines.filter((l) => HEX.test(l.who))).toEqual([]);
  });
});
