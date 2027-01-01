import { afterEach, describe, expect, it, vi } from "vitest";
import type { KanbanTask } from "./kanbanModel";
import {
  DETAIL_TIMEOUT_MS,
  DetailCache,
  changedFields,
  ciHistory,
  dependencyRows,
  unlistedPulls,
  detailFields,
  docLinks,
  fetchDetail,
  fetchDoc,
  fetchWhole,
  editKey,
  fetchRecord,
  fetchRows,
  labelRuleError,
  linkedSession,
  menuKey,
  mergeRows,
  recordOf,
  repoBase,
  repoPath,
  postComment,
  saveSection,
  saveTask,
  SECTION_FIELDS,
  setArea,
  taskActivity,
  taskBody,
  type Item,
  type MenuState,
  type TaskRecord,
} from "./taskViewModel";
import { detailOf } from "../../tests/taskViewFixtures";
import { v1Detail, v1History } from "../../tests/v1Answers";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { said, spelled } from "../../tests/spelled";

const record = {
  title: "T",
  model: "standard",
  effort: "high",
  priority: "High",
  labels: ["needs-review"],
  milestone: "m-89",
  description: "d",
  plan: "1. a",
  notes: "n",
  acceptanceCriteria: [{ n: 1, text: "a gate", checked: true }],
};
const reply = (status: number, body: unknown) => async () => new Response(JSON.stringify(spelled(body)), { status });

describe("dependencyRows", () => {
  it("names the criterion a task waits on beside the title and lane of the task that holds it", () => {
    const task = (id: string, dependencies: string[]) =>
      ({ id, title: `title of ${id}`, lane: "ready", labels: [], dependencies }) as unknown as KanbanTask;

    const { dependsOn } = dependencyRows(
      [task("TASK-1", []), task("TASK-2", ["TASK-1#2"])],
      task("TASK-2", ["TASK-1#2"]),
    );

    expect(dependsOn).toMatchObject([{ id: "TASK-1#2", title: "title of TASK-1", lane: "ready" }]);
  });
});

describe("taskActivity", () => {
  const step = (event: string, state: string, at: number) => ({ event, state, at });
  const machineTask = (machines: KanbanTask["machines"]) => ({ id: "TASK-1", machines }) as KanbanTask;
  const at = (created: string) => Date.parse(created.replace(" ", "T")) / 1000;

  it("draws checkpoint evidence, the claim and the board's own notes as activity, and keeps the rest as comments", () => {
    const { activity, comments } = taskActivity(machineTask([]), [
      {
        created: "2026-10-26 10:20",
        author: "agent",
        text: "**Session Link:** https://claude.ai/code/session_01SDztUtQe9r — local",
      },
      { created: "2026-10-26 10:28", author: "agent", text: "Verified AC #2: `pnpm test` GREEN" },
      { created: "2026-10-26 10:41", author: "Adin", text: "Drop AC #4." },
      { created: "2026-10-26 10:56", author: "starpulse/task-actor", text: "Every dependency has merged." },
    ]);

    expect(activity.map(({ kind, who, ac, body }) => ({ kind, who, ac, body }))).toEqual([
      {
        kind: "system",
        who: "agent",
        ac: undefined,
        body: "Claimed by session [`01SDztUt`](https://claude.ai/code/session_01SDztUtQe9r)",
      },
      { kind: "checkpoint", who: "agent", ac: 2, body: "`pnpm test` GREEN" },
      { kind: "system", who: "starpulse", ac: undefined, body: "Every dependency has merged." },
    ]);
    expect(activity[1].at).toBe(at("2026-10-26 10:28"));
    expect(comments.map(({ kind, who, body }) => ({ kind, who, body }))).toEqual([
      { kind: "comment", who: "Adin", body: "Drop AC #4." },
    ]);
  });

  it("groups the machines' lifecycle steps per machine, oldest first, apart from the flat activity and without the harness's tool calls or a checkpoint's echo", () => {
    const evidence = at("2026-10-26 10:28");
    const { activity, machines } = taskActivity(
      machineTask([
        {
          machine: "deliver",
          state: "pr_ready",
          at: evidence + 60,
          trail: [
            step("AC_CHECKPOINTED", "start", evidence),
            step("PR_OPENED", "pr_opened", evidence + 30),
            step("PR_READY", "pr_ready", evidence + 60),
          ],
        },
        {
          machine: "build",
          state: "worktree_ready",
          at: evidence - 60,
          trail: [step("WORKTREE_READY", "worktree_ready", evidence - 60)],
        },
        { machine: "harness", state: "active", at: evidence + 1, trail: [step("TOOL_USED", "active", evidence + 1)] },
      ]),
      [{ created: "2026-10-26 10:28", text: "Verified AC #1: green" }],
    );

    expect(activity.map(({ kind, who, body }) => [kind, who, body])).toEqual([["checkpoint", "agent", "green"]]);
    expect(machines.map(({ machine, state, at, steps }) => [machine, state, at, steps.map((s) => s.body)])).toEqual([
      ["build", "worktree_ready", evidence - 60, ["`WORKTREE_READY` → worktree ready"]],
      ["deliver", "pr_ready", evidence + 60, ["`PR_OPENED` → pr opened", "`PR_READY` → pr ready"]],
    ]);
  });

  it("keeps a checkpoint's command line as its body and its fenced output tail apart as detail", () => {
    const { activity } = taskActivity(machineTask([]), [
      {
        created: "2026-10-26 09:11",
        text: "Verified AC #1: `pnpm exec vitest run` exited 0\n\n```\n\n Test Files  1 passed (1)\n```",
      },
    ]);

    expect(activity.map(({ body, detail }) => ({ body, detail }))).toEqual([
      { body: "`pnpm exec vitest run` exited 0", detail: "Test Files  1 passed (1)" },
    ]);
  });

  it("keeps a failed checkpoint's fenced output apart as detail under Comments", () => {
    const { comments } = taskActivity(machineTask([]), [
      { created: "2026-10-26 09:11", text: "AC #1 not verified: `vitest` exited 1\n\n```\nError: no such file\n```" },
    ]);

    expect(comments.map(({ body, detail }) => ({ body, detail }))).toEqual([
      { body: "AC #1 not verified: `vitest` exited 1", detail: "Error: no such file" },
    ]);
  });

  it("is empty for a task with no steps and no comments", () => {
    expect(taskActivity(machineTask([{ machine: "in-progress", state: "ready", at: 0, trail: [] }]), [])).toEqual({
      activity: [],
      machines: [],
      comments: [],
    });
  });
});

describe("fetching a task's Detail", () => {
  it("asks GET /api/v1/tasks/{id} and returns the Detail, and from it the record, the server sends", async () => {
    const detail = detailOf(record, { planRevisions: 2 });
    const asked: [string, RequestInit | undefined][] = [];
    const fetcher = async (url: string, init?: RequestInit) => {
      asked.push([url, init]);
      return new Response(JSON.stringify(spelled(v1Detail(detail))));
    };

    expect(await fetchDetail("TASK-2712", fetcher)).toEqual(spelled(detail));
    expect(await fetchRecord("TASK-2712", fetcher)).toEqual(recordOf(spelled(detail)));
    // the view draws no priority, so the Detail holds none
    expect(recordOf(spelled(detail))).toMatchObject({ ...spelled(record), priority: "" });
    expect(asked.map(([url]) => url)).toEqual(["/api/v1/tasks/TASK-2712", "/api/v1/tasks/TASK-2712"]);
    expect(asked.map(([, init]) => init?.method)).toEqual([undefined, undefined]);
  });

  it("returns null when the board holds no such task or the request fails", async () => {
    expect(await fetchRecord("TASK-1", reply(404, { error: "no such task" }))).toBeNull();
    expect(await fetchRecord("TASK-1", reply(503, { error: "no" }))).toBeNull();
    expect(
      await fetchRecord("TASK-1", async () => {
        throw new Error("offline");
      }),
    ).toBeNull();
  });
});

describe("a task's Detail the server never answers", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("is given up on after DETAIL_TIMEOUT_MS, as a failed read, so the modal can show its Retry", async () => {
    vi.useFakeTimers();
    const hung = (_url: string, init?: RequestInit) =>
      new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new Error("aborted"))));
    const read = fetchDetail("TASK-1", hung as never);

    await vi.advanceTimersByTimeAsync(DETAIL_TIMEOUT_MS);

    expect(await read).toBeNull();
  });

  const unanswered = (_url: string, init?: RequestInit) =>
    new Promise<Response>((_, reject) => init?.signal?.addEventListener("abort", () => reject(new Error("aborted"))));
  const stalledBody = async (_url: string, init?: RequestInit) =>
    ({
      ok: true,
      json: () =>
        spelled(
          new Promise((_, reject) => init?.signal?.addEventListener("abort", () => reject(new Error("aborted")))),
        ),
    }) as Response;

  it.each([
    ["no answer", unanswered],
    ["a stalled body", stalledBody],
  ])("settles the record read and a doc read with %s as failed", async (_name, fetcher) => {
    vi.useFakeTimers();
    const reads = Promise.all([fetchWhole("TASK-1", fetcher as never), fetchDoc("doc-1", fetcher as never)]);

    await vi.advanceTimersByTimeAsync(DETAIL_TIMEOUT_MS);

    expect(await reads).toEqual([undefined, undefined]);
  });
});

describe("records read ahead", () => {
  const answer = vi.fn(async () => new Response(JSON.stringify(spelled({ rows: [] }))));

  it("holds a read only for the lane it was read in, and reads again for another", () => {
    answer.mockClear();
    const cache = new DetailCache(answer as never);
    cache.readAhead("TASK-1", undefined, "ready");

    expect(cache.fresh("TASK-1", "ready")).toBeDefined();
    expect(cache.fresh("TASK-1", "review")).toBeUndefined();
    expect(cache.last("TASK-1", "review")).toBeUndefined();
    expect(cache.fresh("TASK-1")).toBeDefined();

    cache.readAhead("TASK-1", undefined, "review");

    expect(answer).toHaveBeenCalledTimes(4); // each read ahead sends the record and the spend beside it
    expect(cache.fresh("TASK-1", "review")).toBeDefined();
  });
});

describe("postComment", () => {
  it("posts the comment on the edit endpoint with no etag, changing no field", async () => {
    let sent: { url: string; body: unknown } | undefined;
    const ok = await postComment("TASK-1", "  looks good  ", async (url, init) => {
      sent = { url, body: JSON.parse(String(init?.body)) };
      return new Response("{}");
    });

    expect(ok).toBe(true);
    expect(sent?.url).toBe("/api/v1/tasks/TASK-1");
    expect(sent?.body).toEqual({ comment: "looks good", actor: "operator" });
  });

  it("reports a refused or unreachable write as not posted", async () => {
    expect(await postComment("TASK-1", "x", reply(409, { error: { message: "stale" } }))).toBe(false);
    expect(
      await postComment("TASK-1", "x", async () => {
        throw new Error("offline");
      }),
    ).toBe(false);
  });
});

describe("saving an edited task", () => {
  const base = record as TaskRecord;

  it("sends the reason for a plan rewrite with the plan, and none for any other change", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify(spelled({ task: "TASK-9", changed: ["plan"] }))));
    const had = { ...base, plan: "1. build" };

    await saveTask("TASK-9", had, { ...had, plan: "1. build\n2. ship" }, {}, fetcher, "  scope grew ");
    await saveTask("TASK-9", had, { ...had, title: "New" }, {}, fetcher, "scope grew");

    const sent = fetcher.mock.calls.map(
      (call) => JSON.parse(String((call as unknown as [string, RequestInit])[1].body)).changes,
    );
    expect(sent).toEqual([{ plan: "1. build\n2. ship", planReason: "scope grew" }, { title: "New" }]);
  });

  /** A writer that refuses a stale edit, over a task read again as `now`. */
  const staleOver = (now: TaskRecord) =>
    vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "PATCH"
        ? new Response(
            JSON.stringify(spelled({ error: { message: "changed: etag", details: [{ reason: "STALE_EDIT" }] } })),
            {
              status: 409,
            },
          )
        : new Response(JSON.stringify(spelled(v1Detail(detailOf(now, { etag: "e2" }))))),
    );

  it("reads the task again on a stale edit as the board's lanes draw it", async () => {
    const done = detailOf(base, {
      etag: "e2",
      state: LIFECYCLE_ROLES.done!,
      startCriteria: [{ id: "c1", kind: "check", subject: "the spec is published" }],
    });
    const fetcher = vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "PATCH"
        ? new Response(JSON.stringify(spelled({ error: { details: [{ reason: "STALE_EDIT" }] } })), { status: 409 })
        : new Response(JSON.stringify(spelled(v1Detail(done)))),
    );

    const result = await saveTask("TASK-9", base, { ...base, title: "New" }, {}, fetcher, "", LIFECYCLE_ROLES);

    expect(result).toMatchObject({ ok: false, fresh: { start_criteria: [] } });
  });

  it("saves a picked model and effort as the two fields, and names a stale one by its own", async () => {
    const fetcher = staleOver({ ...base, model: null, effort: "high" });

    const result = await saveTask(
      "TASK-9",
      { ...base, model: null, effort: null, etag: "e1" },
      { ...base, model: "deep", effort: "low" },
      {},
      fetcher,
    );

    const sent = JSON.parse(String((fetcher.mock.calls[0] as unknown as [string, RequestInit])[1].body));
    expect([sent.etag, sent.changes]).toEqual(["e1", { model: "deep", effort: "low" }]);
    expect(result).toMatchObject({ ok: false, fields: ["effort"], fresh: { effort: said("high"), etag: "e2" } });
  });

  it("posts only changed fields and the etag in one request, and holds the etag it answers", async () => {
    const draft = { ...base, title: "New title", labels: ["ui", "needs-review"] };
    const fetcher = vi.fn(async () => new Response(JSON.stringify(spelled({ key: "TASK-9", etag: "e2" }))));

    const result = await saveTask("TASK-9", { ...base, etag: "e1" }, draft, {}, fetcher);

    expect(fetcher).toHaveBeenCalledOnce();
    expect(fetcher).toHaveBeenCalledWith("/api/v1/tasks/TASK-9", {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        etag: "e1",
        changes: { title: "New title", labels: ["ui", "needs-review"] },
        comment: "",
        actor: "operator",
      }),
    });
    expect(result).toMatchObject({ ok: true, changed: ["title", "labels"], record: { ...draft, etag: "e2" } });
    expect(changedFields(base, draft).fields).toEqual(["title", "labels"]);
  });

  it("retains the draft and marks refused fields on a stale or writer refusal", async () => {
    const draft = { ...base, title: "Mine", notes: "my note" };
    const stale = await saveTask("TASK-9", base, draft, {}, staleOver({ ...base, title: "Theirs" }));
    const gate = { message: "run the gate", details: [{ metadata: { skill: "authoring-docs" } }] };
    const refused = await saveTask("TASK-9", base, draft, {}, reply(409, { error: gate }));

    expect(stale).toMatchObject({
      ok: false,
      reason: "TASK-9 changed since it was opened: title",
      skill: "",
      fields: ["title"],
      record: draft,
      fresh: { title: "Theirs" },
    });
    expect(refused).toEqual({
      ok: false,
      reason: "run the gate",
      skill: "authoring-docs",
      fields: ["title", "notes"],
      record: draft,
    });
  });

  it("requires evidence for a newly checked acceptance criterion before making a request", async () => {
    const open = { ...base, acceptanceCriteria: [{ n: 1, text: "a gate", checked: false }] };
    const draft = { ...open, acceptanceCriteria: [{ n: 1, text: "a gate", checked: true }] };
    const fetcher = vi.fn();

    expect(await saveTask("TASK-9", open, draft, {}, fetcher)).toEqual({
      ok: false,
      missingEvidence: [1],
      record: draft,
    });
    expect(fetcher).not.toHaveBeenCalled();
    await saveTask(
      "TASK-9",
      open,
      draft,
      { 1: "Vitest failed before implementation" },
      fetcher.mockResolvedValue(new Response(JSON.stringify(spelled({ changed: ["acceptanceCriteria"] })))),
    );
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({
      comment: "AC #1: Vitest failed before implementation",
    });
  });
});

describe("saving one section", () => {
  const base = record as TaskRecord;
  const ok = () => vi.fn(async () => new Response(JSON.stringify(spelled({ task: "TASK-9" }))));
  const sent = (fetcher: ReturnType<typeof ok>) =>
    JSON.parse((fetcher.mock.calls[0] as unknown as [string, { body: string }])[1].body);

  it("sends only that section's diff although the draft differs elsewhere", async () => {
    const draft = { ...base, title: "Other title", description: "new text", plan: "2. b" };
    const fetcher = ok();

    const result = await saveSection("TASK-9", "description", base, draft, {}, fetcher);

    expect(fetcher).toHaveBeenCalledOnce();
    expect(sent(fetcher)).toMatchObject({ changes: { description: "new text" } });
    expect(Object.keys(sent(fetcher).changes)).toEqual(["description"]);
    expect(result).toMatchObject({ ok: true, changed: ["description"] });
  });

  it("writes Details' fields and labels and nothing else", async () => {
    const draft = {
      ...base,
      model: "deep" as const,
      effort: "low" as const,
      milestone: "m-90",
      labels: ["x"],
      notes: "z",
    };
    const fetcher = ok();

    await saveSection("TASK-9", "details", base, draft, {}, fetcher);

    expect(SECTION_FIELDS.details).toEqual(["kind", "size", "model", "effort", "labels", "milestone"]);
    expect(Object.keys(sent(fetcher).changes)).toEqual(["model", "effort", "labels", "milestone"]);
  });

  it("sends a criterion added in the editor without a number, which the board assigns", async () => {
    const draft = {
      ...base,
      acceptanceCriteria: [...base.acceptanceCriteria, { n: 0, text: "a new gate", checked: false }],
    };
    const fetcher = ok();

    await saveSection("TASK-9", "acceptanceCriteria", base, draft, {}, fetcher);

    expect(sent(fetcher).changes.acceptanceCriteria).toEqual([
      { n: 1, text: "a gate", checked: true },
      { text: "a new gate", checked: false },
    ]);
  });
});

describe("striking and rewriting a saved criterion", () => {
  const merge = {
    n: 1,
    text: "The pull request is merged",
    checked: false,
    proof: "event" as const,
    machine: "pull-request",
    event: "PR_MERGED",
  };
  const done = { n: 4, text: "It is fast", checked: true, proof: "word" as const };
  const base = { ...(record as TaskRecord), etag: "e1", acceptanceCriteria: [merge, done] };
  const writer = (...answers: Response[]) => {
    const fetcher = vi.fn<typeof fetch>();
    for (const answer of answers) fetcher.mockResolvedValueOnce(answer);
    return fetcher;
  };
  const wrote = (etag: string) => new Response(JSON.stringify(spelled({ etag })));
  const sent = (fetcher: ReturnType<typeof writer>) =>
    fetcher.mock.calls.map(([, init]) => JSON.parse(String(init?.body)) as { etag: string; changes: object });
  const save = (acceptanceCriteria: Item[], fetcher: ReturnType<typeof writer>) =>
    saveSection("TASK-9", "acceptanceCriteria", base, { ...base, acceptanceCriteria }, {}, fetcher);

  it("numbers what a rewrite adds before the other new rows, with the old one's proof", async () => {
    const fetcher = writer(wrote("e2"));

    await save(
      [{ ...merge, text: "Both are merged", why: "There are two" }, done, { n: 0, text: "Another", checked: false }],
      fetcher,
    );

    const { n: _n, ...proof } = merge;
    expect(sent(fetcher)[0].changes).toEqual({
      acceptanceCriteria: [
        { ...merge, text: "~~The pull request is merged~~ There are two", evidence: { to: { n: 5 } } },
        done,
        { ...proof, text: "Both are merged" },
        { text: "Another", checked: false },
      ],
    });
  });

  it("strikes a criterion whose text was cleared", async () => {
    const fetcher = writer(wrote("e2"));

    await save([{ ...merge, text: " ", why: "Not needed" }, done], fetcher);

    expect(sent(fetcher)[0].changes).toEqual({
      acceptanceCriteria: [{ ...merge, text: "~~The pull request is merged~~ Not needed" }, done],
    });
  });

  it("writes nothing for a text typed back to what it was", async () => {
    const fetcher = writer();

    expect(await save([{ ...merge, why: "Never mind" }, done], fetcher)).toMatchObject({ ok: true, changed: [] });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("unchecks a met criterion in a write of its own before it strikes it, as the board asks", async () => {
    const fetcher = writer(wrote("e2"), wrote("e3"));

    const result = await save([merge, { ...done, cut: true, why: "Not measured" }], fetcher);

    expect(sent(fetcher)).toMatchObject([
      { etag: "e1", changes: { acceptanceCriteria: [merge, { ...done, checked: false }] } },
      {
        etag: "e2",
        changes: { acceptanceCriteria: [merge, { ...done, text: "~~It is fast~~ Not measured", checked: false }] },
      },
    ]);
    expect(result).toMatchObject({ ok: true, record: { etag: "e3" } });
  });

  it("hands back the task as it stands when the strike of an unchecked criterion is refused", async () => {
    const refused = new Response(JSON.stringify(spelled({ error: { message: "frozen", details: [] } })), {
      status: 422,
    });

    const result = await save([merge, { ...done, cut: true, why: "Not measured" }], writer(wrote("e2"), refused));

    expect(result).toMatchObject({
      ok: false,
      reason: "#4 unchecked, but not struck: frozen",
      fresh: { etag: "e2", acceptanceCriteria: [merge, { ...done, checked: false }] },
    });
  });
});

describe("a checklist row left blank", () => {
  it("is dropped from the write, which the board refuses for blank text", async () => {
    const base = record as TaskRecord;
    const draft = { ...base, acceptanceCriteria: [...base.acceptanceCriteria, { n: 0, text: "  ", checked: false }] };
    const fetcher = vi.fn(async () => new Response(JSON.stringify(spelled({ task: "TASK-9" }))));

    const result = await saveSection("TASK-9", "acceptanceCriteria", base, draft, {}, fetcher);

    expect(fetcher).not.toHaveBeenCalled();
    expect(result).toMatchObject({ ok: true, changed: [], record: base });
  });
});

describe("edit keyboard actions", () => {
  it("cancels the open editor on Escape and saves on Ctrl/Command+Enter", () => {
    expect(editKey("Escape", false, false)).toBe("cancel");
    expect(editKey("Enter", true, false)).toBe("save");
    expect(editKey("Enter", false, true)).toBe("save");
    expect(editKey("Enter", false, false)).toBeNull();
  });
});

describe("the Move to menu's keyboard", () => {
  const closed: MenuState = { open: false, on: -1 };
  const all = [true, true, true];

  it("opens on ArrowDown at the first item and on ArrowUp at the last", () => {
    expect(menuKey(closed, "ArrowDown", all)).toEqual({ state: { open: true, on: 0 }, pick: null, handled: true });
    expect(menuKey(closed, "ArrowUp", all)).toEqual({ state: { open: true, on: 2 }, pick: null, handled: true });
  });

  it("steps through the items with the arrows and wraps at both ends", () => {
    const at = (on: number): MenuState => ({ open: true, on });

    expect(menuKey(at(0), "ArrowDown", all).state.on).toBe(1);
    expect(menuKey(at(2), "ArrowDown", all).state.on).toBe(0);
    expect(menuKey(at(0), "ArrowUp", all).state.on).toBe(2);
  });

  it("picks the highlighted item on Enter and closes", () => {
    expect(menuKey({ open: true, on: 1 }, "Enter", all)).toEqual({
      state: { open: false, on: -1 },
      pick: 1,
      handled: true,
    });
  });

  it("keeps the menu open when Enter lands on a disabled item", () => {
    const step = menuKey({ open: true, on: 1 }, "Enter", [true, false, true]);

    expect(step.pick).toBeNull();
    expect(step.state.open).toBe(true);
    expect(step.handled).toBe(true);
  });

  it("closes only the menu on Escape, and lets Escape through when the menu is already closed", () => {
    expect(menuKey({ open: true, on: 1 }, "Escape", all)).toEqual({
      state: { open: false, on: -1 },
      pick: null,
      handled: true,
    });
    expect(menuKey(closed, "Escape", all).handled).toBe(false);
  });

  it("leaves a menu with no items closed", () => {
    expect(menuKey(closed, "ArrowDown", []).state.open).toBe(false);
  });
});

describe("taskBody", () => {
  it("removes the creation sections and the Assignee line, and keeps a fenced heading", () => {
    const body = taskBody({
      ...(record as TaskRecord),
      description:
        "Intro.\n\n## Duplicate Search\n\nnone\n\n## Scope\n\nDo it.\n\n```md\n## ADR Needed\n```\n\n## ADR Needed\n\nNo",
      notes: "**Assignee:** abc\nKept note",
    });

    expect(body.description).toBe("Intro.\n\n## Scope\n\nDo it.\n\n```md\n## ADR Needed\n```");
    expect(body.notes).toBe("Kept note");
  });
});

describe("a task's CI history", () => {
  const url = (n: number) => `https://github.com/o/r/pull/${n}`;
  const step = (n: number | null, kind: string, event: string, state: string, at: number) => ({
    event,
    state,
    at,
    ...(n === null ? {} : { id: `ci:${url(n)}:${kind}` }),
  });
  const pull = (number: number) => ({
    number,
    repo: "o/r",
    url: url(number),
    checks: "pass" as const,
    merged: false,
    merge_sha: null,
    merged_at: null,
    threads: 0,
    stale: false,
  });
  // PR 12: pushed, failed, re-run, passed, conflicted, rebased, passed, merged. PR 15 opens after it and is failing after two pushes.
  const trail = [
    step(12, "opened", "PR_OPENED", "opened", 1),
    step(12, "push:a", "PUSHED", "running", 2),
    step(12, "checks:a", "CHECKS_FAILED", "failing", 3),
    step(12, "rerun", "RERUN", "running", 4),
    step(12, "checks:b", "CHECKS_PASSED", "passing", 5),
    step(12, "conflict", "CONFLICTED", "conflicting", 6),
    step(12, "rebase", "REBASED", "running", 7),
    step(12, "checks:c", "CHECKS_PASSED", "passing", 8),
    step(12, "merged", "MERGED", "merged", 9),
    step(15, "opened", "PR_OPENED", "opened", 10),
    step(15, "push:a", "PUSHED", "running", 11),
    step(15, "checks:a", "CHECKS_FAILED", "failing", 12),
    step(15, "push:b", "PUSHED", "running", 13),
    step(15, "checks:b", "CHECKS_FAILED", "failing", 14),
  ];
  const task = (over: Partial<KanbanTask>) =>
    ({
      prs: [pull(15), pull(12)],
      machines: [{ machine: "ci", state: "failing", at: 14, source: "GitHub", trail }],
      ...over,
    }) as KanbanTask;

  it("counts each pull request's runs, re-runs and rebases and names the state its trail left it in, then sums the task", () => {
    expect(ciHistory(task({}))).toEqual({
      pulls: [
        { number: 12, url: url(12), runs: 1, reruns: 1, rebases: 1, state: "merged" },
        { number: 15, url: url(15), runs: 2, reruns: 0, rebases: 0, state: "failing" },
      ],
      total: { runs: 3, reruns: 1, rebases: 1 },
    });
  });

  it("attributes a step to the pull request its id names, so a repeated PR_OPENED opens no second pull request", () => {
    const doubled = [trail[0], trail[1], trail[0], trail[1]];
    expect(
      ciHistory(task({ prs: [pull(12)], machines: [{ machine: "ci", state: "running", at: 2, trail: doubled }] }))
        ?.pulls,
    ).toEqual([{ number: 12, url: url(12), runs: 2, reruns: 0, rebases: 0, state: "running" }]);
  });

  it("keeps a pull request absent from the task's list from shifting another's counts, and links it by the url its id holds", () => {
    const history = ciHistory(task({ prs: [pull(15)] }));
    expect(history?.pulls.map((p) => [p.number, p.url, p.runs])).toEqual([
      [12, url(12), 1],
      [15, url(15), 2],
    ]);
  });

  it("draws an unlisted pull request as closed, not the last CI state its trail recorded, unless its trail merged it", () => {
    const listed = task({ prs: [pull(12)] });
    expect(unlistedPulls(listed, ciHistory(listed)).map((p) => [p.number, p.state])).toEqual([[15, "closed"]]);
    const merged = task({ prs: [pull(15)] });
    expect(unlistedPulls(merged, ciHistory(merged)).map((p) => [p.number, p.state])).toEqual([[12, "merged"]]);
  });

  it("has no history for a task outside the ci machine, and counts a step without an id on the pull request before it", () => {
    expect(ciHistory(task({ machines: [{ machine: "in-progress", state: "pr_opened", at: 1, trail }] }))).toBeNull();
    const bare = [step(null, "", "PUSHED", "running", 2), step(null, "", "CHECKS_FAILED", "failing", 3)];
    expect(
      ciHistory(task({ prs: [], machines: [{ machine: "ci", state: "running", at: 3, trail: bare }] }))?.pulls,
    ).toEqual([{ number: null, url: null, runs: 1, reruns: 0, rebases: 0, state: "failing" }]);
  });
});

describe("a task's rows read over those the stream held", () => {
  const step = (at: number) => ({ state: "s" + at, event: "E", at });

  it("appends the moves held since the read to the read trail, which holds the steps a held row never saw", () => {
    const read = [{ machine: "ci", state: "s2", at: 2, steps: 2, trail: [step(1), step(2)] }];
    const held = [{ machine: "ci", state: "s3", at: 3, steps: 1, trail: [step(3)] }];

    expect(mergeRows(read, held)).toEqual([
      { machine: "ci", state: "s3", at: 3, steps: 3, trail: [step(1), step(2), step(3)] },
    ]);
  });

  it("keeps the held row's fields the read does not carry, when the held one has moved since", () => {
    const read = [{ machine: "ci", state: "s2", at: 2, steps: 2, trail: [step(1), step(2)] }];
    const held = [{ machine: "ci", state: "s3", at: 3, steps: 1, trail: [step(3)], source: "mapped" as const }];

    expect(mergeRows(read, held)[0]).toMatchObject({ state: "s3", source: "mapped" });
  });
});

describe("a task's machine rows", () => {
  it("are where it is now on every machine but the Board, by machine, without trails, null when the read fails", async () => {
    const asked: string[] = [];
    const items = [
      { id: "TASK-1", machine: "board", state: "ready", active: 1 },
      { id: "TASK-1", machine: "harness", state: "s", active: 2 },
      { id: "TASK-1", machine: "ci", state: "s", active: 1 },
    ];
    const fetcher = async (url: string) => {
      asked.push(url);
      return new Response(JSON.stringify(spelled(v1History(items))));
    };

    const held = { id: "TASK-1", task: "TASK-1", title: "TASK-1", model: "" };
    expect(await fetchRows("TASK-1", fetcher)).toEqual([
      { ...held, machine: "ci", state: said("s"), from: null, at: 1, trail: [] },
      { ...held, machine: "harness", state: said("s"), from: null, at: 2, trail: [] },
    ]);
    expect(asked).toEqual(["/api/v1/machines/-/history?pageSize=500&filter=taskId%3DTASK-1%20AND%20latest%3Dtrue"]);
    expect(await fetchRows("TASK-1", async () => new Response("no", { status: 500 }))).toBeNull();
    expect(
      await fetchRows("TASK-1", async () => {
        throw new TypeError("offline");
      }),
    ).toBeNull();
  });
});

describe("the record a Detail holds", () => {
  const detail = detailOf(record);
  const event = { id: "rows", kind: "event", subject: "task.done.TASK-2", met: false };
  const check = { id: "c", kind: "check", subject: "it runs" };

  it("links the holder's session, else the last Session Link line of the texts read", () => {
    const notes = "**Session Link:** https://claude.ai/code/session_1";

    expect(recordOf({ ...detail, notes }).session).toBe("https://claude.ai/code/session_1");
    expect(recordOf({ ...detail, notes, assignee: "holder" }).session).toBe("holder");
    expect(
      linkedSession([notes, "**Session Link:** local claude session `abc`", "see **Session Link:** mid-line"]),
    ).toBe("abc");
  });

  it("keeps the start gate's Start Criteria in force in the task's lane, each with what it waits on and how it stands", () => {
    const stored = {
      ...detail,
      startCriteria: [
        event,
        check,
        { id: "stop", kind: "check", subject: "never drawn", gate: "stop" },
        { id: "past-answer-1", kind: "past_answer", subject: "never drawn", met: true },
        { id: "rejected-1", kind: "rejected_finding", subject: "never drawn" },
      ],
    };
    const ids = (state: string, archiveTime: number | null = null) =>
      recordOf({ ...stored, state, archiveTime }, LIFECYCLE_ROLES).start_criteria!.map((c) => c.id);

    expect(recordOf({ ...stored, state: LIFECYCLE_ROLES.waiting! }, LIFECYCLE_ROLES).start_criteria).toEqual([
      { id: "rows", kind: "event", expr: "task.done.TASK-2", status: "unmet" },
      { id: "c", kind: "check", expr: "it runs" },
    ]);
    expect(ids("ready")).toEqual(["c"]);
    expect(ids(LIFECYCLE_ROLES.done!)).toEqual([]);
    expect(ids("ready", 1)).toEqual([]);
  });
});

describe("labelRuleError", () => {
  it("refuses a date, an id, a long label and a field's prefix, and accepts a short kebab-case word", () => {
    expect(labelRuleError("weekly-code-audit-2026-10-25-follow-up")).toMatch(/3 words, 24 chars/);
    expect(labelRuleError("TASK-12")).toMatch(/not kebab-case/);
    expect(labelRuleError("a".repeat(25))).toMatch(/25 chars/);
    expect(labelRuleError("audit-signal-hotspot-a1597d40")).toMatch(/4 words/);
    expect(labelRuleError("release-2026")).toMatch(/carries a date or id/);
    expect(labelRuleError("size-3")).toBe("size- is a field; set size above.");
    expect(labelRuleError("follow-up")).toBe("");
    expect(labelRuleError("a".repeat(24))).toBe("");
  });
});

describe("detailFields", () => {
  it("reads the area from its label and leaves the free-form ones as chips", () => {
    expect(detailFields(["needs-review", "area-starpulse", "follow-up"])).toEqual({
      area: "starpulse",
      chips: ["needs-review", "follow-up"],
    });
  });

  it("draws the first of two area labels and an empty area for none", () => {
    expect(detailFields(["area-docs", "area-ci"])).toEqual({ area: "docs", chips: [] });
    expect(detailFields([])).toEqual({ area: "", chips: [] });
  });
});

describe("setArea", () => {
  it("replaces the area label in place, drops a second one, and removes it for an empty value", () => {
    expect(setArea(["area-ci", "x", "area-docs"], "web")).toEqual(["area-web", "x"]);
    expect(setArea(["x", "area-ci"], "")).toEqual(["x"]);
    expect(setArea(["x"], "docs")).toEqual(["x", "area-docs"]);
  });
});

describe("docLinks", () => {
  const milestone = { id: "m-89", title: "Task dialog", description: "d", specs: ["doc-993 — Task dialog redesign"] };
  const docs = [
    { id: "doc-993", key: "doc-993", title: "Task dialog redesign", type: "specification" },
    { id: "doc-12", key: "doc-12", title: "Working notes", type: "other" },
  ];

  it("lists the milestone, its spec, then each linked doc once, titled from the board's list", () => {
    const links = docLinks(
      {
        milestone: "m-89",
        documentation: ["docs/specs/doc-993 - Task dialog redesign.md", "docs/doc-12 - Working notes.md"],
      },
      milestone,
      docs,
    );

    expect(links).toEqual([
      { kind: "Milestone", id: "m-89", title: "Task dialog", openable: true },
      { kind: "Spec", id: "doc-993", title: "Task dialog redesign", openable: true },
      { kind: "Doc", id: "doc-12", title: "Working notes", openable: true },
    ]);
  });

  it("names a specification the milestone does not list a Spec, and leaves a file the board does not serve closed", () => {
    const links = docLinks(
      {
        milestone: "",
        documentation: ["docs/doc-993 - Task dialog redesign.md", "docs/doc-404 - Gone.md", "notes.md"],
      },
      null,
      docs,
    );

    expect(links).toEqual([
      { kind: "Spec", id: "doc-993", title: "Task dialog redesign", openable: true },
      { kind: "Doc", id: "doc-404", title: "Gone", openable: false },
      { kind: "Doc", id: "", title: "notes", openable: false },
    ]);
  });

  it("finds a listed doc by its key, since the board serves a stamped doc's UUID as its id", () => {
    const stamped = [
      {
        id: "0196b2f0-0000-7000-8000-0000000003e1",
        key: "doc-993",
        title: "Task dialog redesign",
        type: "specification",
      },
    ];

    expect(docLinks({ milestone: "", documentation: ["docs/doc-993 - Old name.md"] }, null, stamped)).toEqual([
      { kind: "Spec", id: "doc-993", title: "Task dialog redesign", openable: true },
    ]);
  });

  it("keeps the milestone row closed until the milestone is read, and has no rows for a task with neither", () => {
    expect(docLinks({ milestone: "m-89" }, null, [])).toEqual([
      { kind: "Milestone", id: "m-89", title: "m-89", openable: false },
    ]);
    expect(docLinks({ milestone: "" }, null, docs)).toEqual([]);
  });
});

describe("fetchWhole", () => {
  it("reads the whole record in one request, each row's last move as the card's time", async () => {
    const asked: string[] = [];
    const step = { state: "passing", event: "CI_PASSED" };
    const rows = [
      { machine: "build", key: "TASK-1", state: "green", activeOn: 50, trail: [] },
      { machine: "ci", key: "TASK-1", state: "passing", activeOn: 40, trail: [{ ...step, occurredOn: 40 }] },
    ];

    const whole = await fetchWhole("TASK-1", (async (url: string) => {
      asked.push(url);
      return new Response(JSON.stringify(spelled({ task: v1Detail(detailOf({})), rows })));
    }) as never);

    expect(asked).toEqual(["/api/v1/tasks/TASK-1/record"]);
    expect(whole).toMatchObject(
      spelled({
        rows: [
          { machine: "build", state: "green", at: 50, trail: [] },
          { machine: "ci", state: "passing", at: 40, trail: [{ ...step, at: 40 }] },
        ],
      }),
    );
  });
});

describe("the doc read", () => {
  it("reads the board's flat doc, and gives nothing when the board refuses", async () => {
    expect(await fetchDoc("doc-1", reply(200, { id: "doc-1", body: "b" }) as never)).toEqual({
      id: "doc-1",
      body: "b",
    });
    expect(await fetchDoc("doc-1", reply(404, { error: "no" }) as never)).toBeNull();
  });
});
describe("repo paths", () => {
  it("reads a file path repo-relative, dropping a checkout prefix", () => {
    expect(repoPath("starpulse/web/src/style.css")).toBe("starpulse/web/src/style.css");
    expect(repoPath("/home/dev/project/.claude/worktrees/task-1-x/starpulse/web/a.ts")).toBe("starpulse/web/a.ts");
    expect(repoPath("/home/dev/project/docs/a.md")).toBe("docs/a.md");
  });

  it("leaves commands, directories, URLs and parent paths as plain code", () => {
    for (const text of ["make lint", "pulls/model/", "https://x.io/a.md", "../a/b.md", "README", "a b/c.md"])
      expect(repoPath(text), text).toBeNull();
  });

  it("takes the repository page from the first pull request url that has one", () => {
    expect(repoBase([{ url: "http://pr/12" }, { url: "https://github.com/trantor-org/starpulse/pull/1152" }])).toBe(
      "https://github.com/trantor-org/starpulse",
    );
    expect(repoBase([])).toBeNull();
  });
});
