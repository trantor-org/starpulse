// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { TaskView } from "./TaskView";
import { props, task } from "../../tests/taskViewFixtures";

const draw = (over: Partial<Parameters<typeof TaskView>[0]> = {}) =>
  renderToStaticMarkup(<TaskView {...props(over)} />);
const skeletons = (html: string) =>
  [...html.matchAll(/<section class="sec skel" aria-label="([^"]+)"/g)].map((m) => m[1]);
const carried = {
  ...task,
  acceptanceCriteria: [{ n: 1, text: "A snapshot criterion", checked: true }],
  definitionOfDone: [{ n: 1, text: "A snapshot DoD item", checked: false }],
};

describe("the task view while its record is read", () => {
  it("draws the AC the snapshot entry carries before the record arrives", () => {
    const html = draw({ record: undefined, task: carried });

    expect(html).toContain("A snapshot criterion");
    expect(html).not.toContain("A snapshot DoD item");
    expect(html).toContain("1/1");
    expect(skeletons(html)).toEqual(["Description", "Implementation plan", "Notes"]);
  });

  it("draws a skeleton in description, AC, DoD, plan and notes while the record read is pending, never a dash", () => {
    const html = draw({ record: undefined });

    expect(skeletons(html)).toEqual(["Description", "Acceptance criteria", "Implementation plan", "Notes"]);
    expect(html).toContain('aria-busy="true"');
  });

  it("draws the read note above the body, so the stacked rail of a narrow screen never pushes it below the fold", () => {
    const html = draw({ record: undefined, readNote: "The record could not be read" });

    const note = html.indexOf("The record could not be read");

    expect(note).toBeGreaterThan(html.indexOf('class="tvhead"'));
    expect(note).toBeLessThan(html.indexOf('class="tvbody"'));
  });

  it("drops the skeleton once the record arrives or the read fails", () => {
    expect(skeletons(draw())).toEqual([]);
    expect(skeletons(draw({ record: undefined, readNote: "The record could not be read" }))).toEqual([]);
  });
});

describe("the task view's CI counts", () => {
  const step = (number: number, event: string, state: string) => ({
    id: `ci:https://github.com/o/r/pull/${number}:${event}`,
    event,
    state,
    at: 900,
  });
  const onCi = (...trail: ReturnType<typeof step>[]) => ({
    ...task,
    prs: [task.prs[0], { ...task.prs[0], number: 13 }],
    machines: [{ machine: "ci", state: "passing", at: 900, trail }],
  });
  // the one step the live stream delivered to a card whose trail the page never read
  // 14 is a pull request the task no longer lists, drawn as a row of its own
  const live = onCi(...[12, 13, 14].map((number) => step(number, "CHECKS_PASSED", "passing")));
  const counts = /\d+ (run|re-run|rebase)s?\b/g;

  it("leaves the counts out after the record read failed, and keeps the state light", () => {
    const html = draw({ record: null, readNote: "The record could not be read", task: live });

    expect(html.match(counts)).toBeNull();
    expect(html).toContain("passing</span>");
  });

  it("leaves the counts out while the record is being read", () => {
    expect(draw({ record: null, reading: true, task: live }).match(counts)).toBeNull();
  });

  it("counts the whole trail once the record is read", () => {
    const read = onCi(
      step(12, "PR_OPENED", "running"),
      step(12, "PUSHED", "running"),
      step(12, "CHECKS_FAILED", "failing"),
      step(12, "REBASED", "running"),
      step(12, "CHECKS_PASSED", "passing"),
    );

    expect(draw({ task: { ...read, prs: [task.prs[0]] } }).match(counts)).toEqual(["1 run", "0 re-runs", "1 rebase"]);
  });
});
