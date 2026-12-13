import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { NewTaskAction, NewTaskForm, type NewTaskFormProps } from "./NewTask";
import { EMPTY_DRAFT } from "./newTaskModel";

const draw = (over: Partial<NewTaskFormProps> = {}) => renderToStaticMarkup(
  <NewTaskForm draft={EMPTY_DRAFT} busy={false} refused={null} lane="To Do" assignees={["alice"]} milestones={["m-1"]}
    change={() => {}} cancel={() => {}} submit={() => {}} {...over} />,
);

describe("the New task form", () => {
  it("is a dialog like the task view, with every field a new task takes, landing in the starting lane", () => {
    const html = draw();

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-label="New task"');
    for (const field of ["Title", "Assignee", "Model", "Effort", "Priority", "Labels", "Milestone", "Dependencies", "Outcome", "Why", "Current state", "Scope", "Out of scope", "Stop conditions", "Rollback", "Blast radius reach", "Blast radius note", "Acceptance criterion #1"]) {
      expect(html).toContain(`aria-label="${field}"`);
    }
    expect(html).toContain("Lands in To Do");
    expect(html).toContain("+ Add criterion");
    expect(html).not.toContain('role="alert"');
  });

  it("offers each model and effort as its own select, unset leaving the board's default", () => {
    const html = draw();
    const options = (label: string) => [...html.split(`aria-label="${label}"`)[1].split("</select>")[0].matchAll(/<option value="([^"]*)"/g)].map((m) => m[1]);

    expect(options("Model")).toEqual(["", "standard", "deep"]);
    expect(options("Effort")).toEqual(["", "low", "medium", "high", "xhigh", "max"]);
  });

  it("suggests the board's assignees and milestones", () => {
    const html = draw();

    expect(html).toContain('<option value="alice">');
    expect(html).toContain('<option value="m-1">');
  });

  it("keeps the whole draft and shows the board's reason after a refusal", () => {
    const draft = { ...EMPTY_DRAFT, title: "Write the docs", outcome: "Every lane", labels: "docs, ui", acceptanceCriteria: ["Names every lane"] };
    const html = draw({ draft, refused: "the board is read-only" });

    expect(html).toContain("Write the docs");
    expect(html).toContain("Every lane");
    expect(html).toContain('value="docs, ui"');
    expect(html).toContain('value="Names every lane"');
    expect(html).toContain('role="alert"');
    expect(html).toContain("the board is read-only");
  });

  it("will not create without a title, nor anything while a create runs", () => {
    expect(draw({ draft: { ...EMPTY_DRAFT, title: "  " } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: { ...EMPTY_DRAFT, title: "x" }, busy: true })).toMatch(/<button[^>]*disabled=""[^>]*>Creating/);
    expect(draw({ draft: { ...EMPTY_DRAFT, title: "x" } })).not.toMatch(/<button[^>]*disabled=""[^>]*>Create/);
  });
});

describe("a refusal naming a template section", () => {
  it("shows beside that field, not beside another", () => {
    const html = draw({ refused: "The description is not readable: expected heading `Why`, found `Current State` (line 3)" });
    const why = html.slice(html.indexOf('aria-label="Why"'), html.indexOf('aria-label="Current state"'));

    expect(why).toContain("expected heading `Why`");
    expect(why).toContain('aria-describedby="nt-why-err"');
    expect(html.slice(html.indexOf('aria-label="Outcome"'), html.indexOf('aria-label="Why"'))).not.toContain("expected heading");
  });
});

describe("the New task action beside the task count", () => {
  it("is a button that opens no dialog until pressed", () => {
    const html = renderToStaticMarkup(<NewTaskAction lane="To Do" assignees={[]} milestones={[]} created={() => {}} />);

    expect(html).toContain("+ New task");
    expect(html).not.toContain('role="dialog"');
  });
});
