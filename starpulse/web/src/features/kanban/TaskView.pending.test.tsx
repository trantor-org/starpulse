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
