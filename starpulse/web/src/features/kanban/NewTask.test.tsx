// @vitest-environment jsdom
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { mountAsync } from "../../tests/mount";
import { NewTaskAction, NewTaskForm, type NewTaskFormProps } from "./NewTask";
import { EMPTY_DRAFT } from "./newTaskModel";
import { spelled } from "../../tests/spelled";

const draw = (over: Partial<NewTaskFormProps> = {}) =>
  renderToStaticMarkup(
    <NewTaskForm
      draft={EMPTY_DRAFT}
      busy={false}
      refused={null}
      lane="To Do"
      milestones={["m-1"]}
      change={() => {}}
      cancel={() => {}}
      submit={() => {}}
      {...over}
    />,
  );

describe("the New task form", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("says it could not read the kinds, and Retry reads them again without leaving the dialog", async () => {
    const answers = [
      async () => new Response("", { status: 500 }),
      async () => Promise.reject(new TypeError("offline")),
      async () => Response.json(spelled({ taskKinds: [{ key: "weld", label: "Weld", retired: false }], version: 1 })),
    ];
    vi.stubGlobal("fetch", () => answers.shift()!());
    const { host } = await mountAsync(
      <NewTaskForm
        draft={EMPTY_DRAFT}
        busy={false}
        refused={null}
        lane="To Do"
        milestones={[]}
        change={() => {}}
        cancel={() => {}}
        submit={() => {}}
      />,
    );
    const note = () => host.querySelector('select[aria-label="Kind"] ~ [role="alert"]');
    const retry = async () => {
      const button = note()!.querySelector("button")!;
      button.focus();
      await act(async () => button.click());
    };
    await vi.waitFor(() => expect(note()?.textContent).toBe("Could not read the kinds Retry"));

    await retry();
    await vi.waitFor(() => expect(note()).not.toBeNull());
    await retry();

    await vi.waitFor(() => expect(host.querySelector('option[value="weld"]')).not.toBeNull());
    expect(note()).toBeNull();
    expect(host.querySelector('[role="dialog"]')!.contains(document.activeElement)).toBe(true);
  });

  it("is a dialog like the task view, with every field a new task takes, landing in the starting lane", () => {
    const html = draw();

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-label="New task"');
    for (const field of [
      "Title",
      "Kind",
      "Size",
      "Model",
      "Effort",
      "Priority",
      "Labels",
      "Milestone",
      "Dependencies",
      "Outcome",
      "Why",
      "Current state",
      "Scope",
      "Out of scope",
      "Stop conditions",
      "Rollback",
      "Blast radius reach",
      "Blast radius note",
      "Acceptance criterion #1",
    ]) {
      expect(html).toContain(`aria-label="${field}"`);
    }
    expect(html).toContain("Lands in To Do");
    expect(html).toContain("+ Add criterion");
    expect(html).not.toContain('role="alert"');
  });

  it("offers each model and effort as its own select, unset leaving the board's default", () => {
    const html = draw();
    const options = (label: string) =>
      [
        ...html
          .split(`aria-label="${label}"`)[1]
          .split("</select>")[0]
          .matchAll(/<option value="([^"]*)"/g),
      ].map((m) => m[1]);

    expect(options("Model")).toEqual(["", "standard", "deep"]);
    expect(options("Effort")).toEqual(["", "low", "medium", "high", "xhigh", "max"]);
  });

  it("lays out like the task view: the sections in order in the main column, the properties in the rail", () => {
    const [main, rail] = draw().split('<div class="tvcol tvrail">');
    const at = [
      "Outcome",
      "Why",
      "Current state",
      "Scope",
      "Out of scope",
      "Stop conditions",
      "Rollback",
      "Blast radius reach",
      "Acceptance criterion #1",
    ].map((label) => main.indexOf(`aria-label="${label}"`));

    expect(main).toContain('<div class="tvcol tvleft">');
    expect(at[0]).toBeGreaterThan(-1);
    expect(at).toEqual([...at].sort((a, b) => a - b));
    for (const field of [
      "Kind",
      "Size",
      "Model",
      "Effort",
      "Priority",
      "Impact",
      "Urgency",
      "Labels",
      "Milestone",
      "Dependencies",
    ]) {
      expect(rail).toContain(`aria-label="${field}"`);
    }
  });

  it("shows a refusal above the columns, where no scroll hides it", () => {
    const html = draw({ refused: "the board is read-only" });

    expect(html.indexOf("the board is read-only")).toBeLessThan(html.indexOf('class="tvbody"'));
  });

  it("heads the dialog as the task view does: the lane line and actions in one row above the title", () => {
    const html = draw();
    const meta = html.indexOf('class="tvmeta"');

    expect(meta).toBeGreaterThan(-1);
    expect(html.indexOf("Lands in To Do")).toBeGreaterThan(meta);
    expect(html.indexOf('class="acts"')).toBeLessThan(html.indexOf('aria-label="Title"'));
  });

  it("closes from the header's actions, so the close mark covers no field", () => {
    const acts = draw().split('<div class="acts">')[1].split("</div>")[0];

    expect(acts).toContain('aria-label="Close"');
  });

  it("suggests the board's milestones", () => {
    const html = draw();

    expect(html).toContain('<option value="m-1">');
  });

  it("keeps the whole draft and shows the board's reason after a refusal", () => {
    const draft = {
      ...EMPTY_DRAFT,
      title: "Write the docs",
      outcome: "Every lane",
      labels: "docs, ui",
      acceptanceCriteria: ["Names every lane"],
    };
    const html = draw({ draft, refused: "the board is read-only" });

    expect(html).toContain("Write the docs");
    expect(html).toContain("Every lane");
    expect(html).toContain('value="docs, ui"');
    expect(html).toContain('value="Names every lane"');
    expect(html).toContain('role="alert"');
    expect(html).toContain("the board is read-only");
  });

  it("will not create without a title, a kind, a size or a criterion, nor anything while a create runs", () => {
    const named = { ...EMPTY_DRAFT, title: "x", kind: "execute", size: "2", acceptanceCriteria: ["Names every lane"] };
    expect(draw({ draft: { ...named, title: "  " } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: { ...named, kind: "" } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: { ...named, size: "" } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: { ...named, acceptanceCriteria: [] } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: { ...named, acceptanceCriteria: ["  "] } })).toMatch(/<button[^>]*disabled=""[^>]*>Create/);
    expect(draw({ draft: named, busy: true })).toMatch(/<button[^>]*disabled=""[^>]*>Creating/);
    expect(draw({ draft: named })).not.toMatch(/<button[^>]*disabled=""[^>]*>Create/);
  });
});

describe("a refusal naming a template section", () => {
  it("shows beside that field, not beside another", () => {
    const html = draw({
      refused: "The description is not readable: expected heading `Why`, found `Current State` (line 3)",
    });
    const why = html.slice(html.indexOf('aria-label="Why"'), html.indexOf('aria-label="Current state"'));

    expect(why).toContain("expected heading `Why`");
    expect(why).toContain('aria-describedby="nt-why-err"');
    expect(html.slice(html.indexOf('aria-label="Outcome"'), html.indexOf('aria-label="Why"'))).not.toContain(
      "expected heading",
    );
  });
});

describe("the New task action beside the task count", () => {
  it("is a button that opens no dialog until pressed", () => {
    const html = renderToStaticMarkup(<NewTaskAction lane="To Do" milestones={[]} created={() => {}} />);

    expect(html).toContain("+ New task");
    expect(html).not.toContain('role="dialog"');
  });
});
