import { describe, expect, it } from "vitest";
import {
  EMPTY_DRAFT,
  createBody,
  refusedField,
  createOutcome,
  postCreate,
  newTaskKey,
  type NewTaskDraft,
} from "./newTaskModel";
import { spelled } from "../../tests/spelled";

const answer = (status: number, body: unknown) => async () => new Response(JSON.stringify(spelled(body)), { status });
const FULL: NewTaskDraft = {
  title: " Write the quickstart ",
  outcome: " Explain the lanes ",
  why: "Readers get lost",
  currentState: "No quickstart",
  scope: "Write it\n\n Link it ",
  outOfScope: "Translations",
  stopConditions: "A lane is unnamed",
  reach: "1",
  data: "0",
  undo: "2",
  detect: "1",
  blastNote: "Docs only",
  rollback: "Revert the doc",
  priority: "High",
  impact: "high",
  urgency: " low ",
  labels: "docs, ui ,",
  milestone: "m-1",
  kind: "execute",
  size: "2",
  model: "deep",
  effort: "high",
  dependencies: "task-1",
  acceptanceCriteria: ["Names every lane", " ", "Creates a task"],
};

describe("the field a refusal names", () => {
  it.each([
    ["The description is not readable: expected heading `Why`, found `Current State` (line 3)", "why"],
    ["The description is not readable: missing heading `Stop Conditions` (line 12)", "stopConditions"],
    [
      "The description is not readable: `Blast Radius` opens with `reach N · data N · undo N · detect N. <sentence>`, each N 0 to 3 (line 9)",
      "blastNote",
    ],
    ["The description is not readable: `undo` is 3 and no `Stop Conditions` bullet names it (line 14)", "undo"],
    ["The description is not readable: `Scope` names the path `app.yaml` (line 11)", "scope"],
    ["The description is not readable: text before the first heading (line 1)", null],
    ["invalid request: description: Field required", null],
  ])("%s is %s", (reason, field) => expect(refusedField(reason)).toBe(field));
});

describe("the body of a create", () => {
  it("names the operator and carries every filled field, trimmed, with the description written in template order, labels and dependencies split on commas and blank criteria dropped", () => {
    expect(createBody(FULL)).toEqual({
      title: "Write the quickstart",
      description: [
        "## Outcome\n\nExplain the lanes",
        "## Why\n\nReaders get lost",
        "## Current State\n\nNo quickstart",
        "## Scope\n\n- Write it\n- Link it",
        "## Out of Scope\n\n- Translations",
        "## Blast Radius\n\nreach 1 · data 0 · undo 2 · detect 1. Docs only",
        "## Rollback\n\nRevert the doc",
        "## Stop Conditions\n\n- A lane is unnamed",
      ].join("\n\n"),
      priority: "High",
      impact: "high",
      urgency: "low",
      labels: ["docs", "ui"],
      milestone: "m-1",
      kind: "execute",
      size: 2,
      model: "deep",
      effort: "high",
      dependencies: ["task-1"],
      acceptanceCriteria: ["Names every lane", "Creates a task"],
      actor: "operator",
    });
  });

  it("leaves out the section of a blank field, so the board names it", () => {
    const body = createBody({ ...FULL, why: " ", rollback: "" }).description as string;

    expect(body).not.toContain("## Why");
    expect(body).not.toContain("## Rollback");
  });

  it("is the title alone and an empty description when nothing else was filled", () => {
    expect(createBody({ ...EMPTY_DRAFT, title: "Write the docs" })).toEqual({
      title: "Write the docs",
      actor: "operator",
      description: "",
    });
  });
});

describe("creating a task", () => {
  it("posts the draft and returns the id the board gave it", async () => {
    let sent: { url: string; init?: RequestInit } | null = null;
    const fetcher = async (url: string, init?: RequestInit) => {
      sent = { url, init };
      return new Response(JSON.stringify(spelled({ key: "TASK-1" })), { status: 201 });
    };

    expect(await postCreate(FULL, fetcher)).toEqual({ ok: true, task: "TASK-1" });
    expect(sent!.url).toBe("/api/v1/tasks");
    expect(sent!.init?.method).toBe("POST");
    expect(JSON.parse(String(sent!.init?.body))).toEqual(createBody(FULL));
  });

  it("returns a refusal's reason and skill as a value", async () => {
    const draft = { ...EMPTY_DRAFT, title: "x" };
    const readOnly = { message: "the board is read-only", details: [{ metadata: { skill: "completing-tasks" } }] };
    expect(await postCreate(draft, answer(409, { error: readOnly }))).toEqual({
      ok: false,
      reason: "the board is read-only",
      skill: "completing-tasks",
    });
    expect(await postCreate(draft, answer(404, { error: { message: "this board does not create tasks" } }))).toEqual({
      ok: false,
      reason: "this board does not create tasks",
      skill: "",
    });
  });

  it("returns the reason of a 400 for a body the server's model refuses", async () => {
    const draft = { ...EMPTY_DRAFT, title: "x" };
    const refused = answer(400, {
      error: {
        code: 400,
        status: "INVALID_ARGUMENT",
        message: "invalid request: title: String should have at most 200 characters",
        details: [{ reason: "INVALID_REQUEST", metadata: {} }],
      },
    });
    expect(await postCreate(draft, refused)).toEqual({
      ok: false,
      reason: "invalid request: title: String should have at most 200 characters",
      skill: "",
    });
  });

  it("names the status when a refusal carries no reason, and says the writer could not be reached on a network failure", async () => {
    const draft = { ...EMPTY_DRAFT, title: "x" };
    expect(await postCreate(draft, answer(500, {}))).toMatchObject({
      ok: false,
      reason: expect.stringContaining("500"),
    });
    const down = async () => {
      throw new TypeError("offline");
    };

    expect(await postCreate(draft, down)).toMatchObject({
      ok: false,
      reason: expect.stringContaining("could not be reached"),
    });
  });
});

describe("what the form holds after a create", () => {
  it("empties the draft and names the new task when the board created it", () => {
    expect(createOutcome(FULL, { ok: true, task: "TASK-1" })).toEqual({
      draft: EMPTY_DRAFT,
      refused: null,
      created: "TASK-1",
    });
  });

  it("keeps the whole draft with the reason when the board refused", () => {
    expect(createOutcome(FULL, { ok: false, reason: "the board is read-only", skill: "" })).toEqual({
      draft: FULL,
      refused: "the board is read-only",
      created: null,
    });
  });
});

describe("the form's keys", () => {
  it("creates on Ctrl or Cmd+Enter, cancels on Escape, leaves a plain Enter to the field, and does nothing while a create runs", () => {
    expect(newTaskKey("Enter", true, false)).toBe("submit");
    expect(newTaskKey("Enter", false, false)).toBeNull();
    expect(newTaskKey("Escape", false, false)).toBe("cancel");
    expect(newTaskKey("a", true, false)).toBeNull();
    expect(newTaskKey("Enter", true, true)).toBeNull();
    expect(newTaskKey("Escape", false, true)).toBeNull();
  });
});
