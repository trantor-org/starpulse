import { describe, expect, it } from "vitest";
import { arrivalRings, tierColor } from "./draw";
import { orbiterLook } from "./boardDraw";
import { DAG_COLOR } from "./draw";
import { token } from "./palette";
import { nameLines } from "./dagTies";

describe("a task's arrival pulse", () => {
  it("is one ring at any age, never a second one a beat behind", () => {
    const ages = Array.from({ length: 101 }, (_, i) => i / 100),
      rings = ages.map(arrivalRings);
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
