import { describe, expect, it } from "vitest";
import { arrivalRings, tierColor } from "./draw";
import { orbiterLook } from "./boardDraw";
import { DAG_COLOR } from "./draw";
import { token } from "./palette";
import { feedOf } from "./feed";
import { nameLines } from "./dagTies";

describe("a task's arrival pulse", () => {
  it("is one ring at any age, never a second one a beat behind", () => {
    const ages = Array.from({ length: 101 }, (_, i) => i / 100), rings = ages.map(arrivalRings);
    expect(rings.every((r) => r.length <= 1)).toBe(true);
    expect(rings[50]).toEqual([0.5]);
    expect([rings[0], rings[100]]).toEqual([[], []]);
  });
});

describe("an agent's colour", () => {
  it("follows the tier its profile names, whatever the effort", () => {
    expect(["deep"].map(tierColor)).toEqual(Array(1).fill(token("agent-text")));
    expect(["standard"].map(tierColor)).toEqual(Array(1).fill(token("waits")));
  });

  it("is the other colour for fast, a person or no assignee", () => {
    expect(["fast", "adin", ""].map(tierColor)).toEqual(Array(3).fill(token("run-text")));
    expect(tierColor()).toBe(token("run-text"));
  });
});

describe("the Recent feed's lines", () => {
  it("points a move's line at the task it moved", () => {
    const [line] = feedOf([{ machine: "delivery", task: "TASK-7", at: 10, event: "PR_OPENED", to: "pr_opened", from: "claimed" }], 20);

    expect(line).toMatchObject({ who: "TASK-7", what: "pr_opened", where: "delivery", task: "TASK-7" });
  });

  it("keeps a move line's key when an older move ages out, so the line under the pointer is not remounted", () => {
    const old = { machine: "delivery", task: "TASK-6", at: 5, event: "CLAIMED", to: "claimed", from: "ready" };
    const kept = { machine: "delivery", task: "TASK-7", at: 10, event: "PR_OPENED", to: "pr_opened", from: "claimed" };

    const before = feedOf([old, kept], 20).find((l) => l.task === "TASK-7");
    const after = feedOf([kept], 20).find((l) => l.task === "TASK-7");

    expect(after?.key).toBe(before?.key);
  });

  it("keys a task's repeated move apart from its earlier one, so a note lands on the hovered line alone", () => {
    const red = (at: number, from: string) => ({ machine: "delivery", task: "TASK-7", at, event: "CI_RED", to: "ci_red", from });

    const merged = { machine: "delivery", task: "TASK-7", at: 7, event: "MERGED", to: "merged", from: "ci_red" };

    const [late, , early] = feedOf([red(5, "ci_green"), merged, red(10, "merged")], 20);

    expect(late.key).not.toBe(early.key);
  });

  const SID = "92ead411-c78b-4454-a63e-fcae6a3d6259";
  const session = (event: string, at = 10) => ({ machine: "harness", task: SID, at, event, to: event === "SESSION_STOPPED" ? "stopped" : "active", from: null });

  it("leaves out a session's tool and skill uses, keeping its start and stop", () => {
    const lines = feedOf([session("SESSION_STARTED", 4), session("TOOL_USED", 5), session("SKILL_USED", 6), session("SESSION_STOPPED", 7)], 20);

    expect(lines.map((l) => l.what)).toEqual(["session_stopped", "session_started"]);
  });

  it("names a session's line by the task it holds, and lights that task", () => {
    const [line] = feedOf([session("SESSION_STOPPED")], 20, new Map([[SID, "TASK-6160"]]));

    expect(line).toMatchObject({ who: "TASK-6160", task: "TASK-6160", where: "harness" });
  });

  it("names a session that holds no task for its harness, never its id", () => {
    const [line] = feedOf([session("SESSION_STARTED")], 20);

    expect(line.who).toBe("harness");
  });
});

describe("a tied DAG's orbiter", () => {
  it("draws the Spinner while its DAG runs", () => {
    expect(orbiterLook("running")).toEqual({ spin: true, color: DAG_COLOR.running, dashed: false });
  });

  it("shows its last run's colour at rest, with a plain ring", () => {
    expect(orbiterLook("succeeded")).toEqual({ spin: false, color: DAG_COLOR.succeeded, dashed: false });
    expect(orbiterLook("aborted")).toEqual({ spin: false, color: DAG_COLOR.aborted, dashed: false });
  });

  it("draws red with a dashed ring after a failed run", () => {
    expect(orbiterLook("failed")).toEqual({ spin: false, color: DAG_COLOR.failed, dashed: true });
  });

  it("is slate for a DAG that has not reported, and for one that is only queued", () => {
    expect(orbiterLook("")).toMatchObject({ spin: false, color: token("slate"), dashed: false });
    expect(orbiterLook("queued")).toMatchObject({ spin: false, color: token("slate"), dashed: false });
  });
});

describe("a tied-DAG hangar's label", () => {
  const orbs = (...labels: string[]) => labels.map((label) => ({ label }));

  it("is the name alone, whichever of its DAGs run or failed", () => {
    expect(nameLines(orbs("main-follow"))).toEqual(["main-follow"]);
    expect(nameLines(orbs("board-scheduler"))).toEqual(["board-", "scheduler"]);
    expect(nameLines(orbs("healthcheck", "apply-on-merge"))).toEqual(["2 DAGs"]);
  });
});
