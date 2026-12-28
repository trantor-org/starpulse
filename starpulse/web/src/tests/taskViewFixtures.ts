import { vi } from "vitest";
import { card } from "./cards";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";
import type { KanbanTask } from "../features/kanban/kanbanModel";
import type { TaskView } from "../features/kanban/TaskView";
import type { TaskDetail, TaskRecord } from "../features/kanban/taskViewModel";
import { holdMilestones } from "../api/v1";
import { v1Detail } from "./v1Answers";
import { spelled } from "./spelled";

// a Detail names its milestone by key, so the view reads no milestone list to resolve these
holdMilestones(["m-1", "m-89", "m-90"].map((key) => ({ id: key, key })));

/** Test fixtures shared by the task view's test files. */
/** A Task's Detail as the page holds it, its owned fields each once, as `record` holds them; `v1Detail` is its answer. */
export const detailOf = (record: TaskRecord | object, over: object = {}): TaskDetail => {
  const r = record as Partial<TaskRecord>;
  return spelled({
    title: r.title ?? "",
    state: r.status ?? "ready",
    assignee: "",
    milestone: r.milestone || null,
    tier: r.tier ?? "",
    type: r.type ?? "",
    kind: r.kind ?? null,
    size: r.size ?? null,
    follows: r.follows || null,
    model: r.model ?? null,
    effort: r.effort ?? null,
    labels: r.labels ?? [],
    dependencies: (r.dependencies ?? []).map((key) => ({
      kind: "TASK" as const,
      source: null,
      criterion: null,
      task: { key },
      title: null,
      state: null,
    })),
    startCriteria: [],
    archiveTime: null,
    description: r.description ?? "",
    plan: r.plan ?? "",
    notes: r.notes ?? "",
    references: r.references ?? [],
    documentation: r.documentation ?? [],
    criteria: r.acceptanceCriteria ?? [],
    definitionOfDone: r.definitionOfDone ?? [],
    planRevisions: 0,
    rel: { incident: null },
    ...over,
  });
};

/** A Task's whole record as `GET /api/v1/tasks/{id}/record` answers it around `task`, with `over`'s rows, moves, milestone, docs and faults. */
export const wholeOf = (task: object, over: object = {}) =>
  spelled({
    task: v1Detail(task),
    rows: [],
    moves: [],
    milestone: null,
    docs: [],
    faults: [],
    ...over,
  });

export const task: KanbanTask = {
  id: "TASK-9",
  title: "Redraw the view",
  lane: "ready",
  milestone: "m-89",
  labels: ["needs-review"],
  assignee: "@alice",
  model: "standard",
  effort: "high",
  dependencies: ["TASK-1"],
  openDeps: 0,
  prs: [
    {
      number: 12,
      repo: "o/r",
      url: "http://pr/12",
      checks: "pass",
      merged: false,
      merge_sha: null,
      merged_at: null,
      threads: 0,
      stale: false,
    },
  ],
  pauseReason: "",
  live: null,
  entered: 700,
  created: 100,
  workableSince: null,
  machines: [{ machine: "in-progress", state: "pr_opened", at: 900, trail: [] }],
  moves: {
    in_progress: { allowed: true, reason: "", skill: "" },
    review: { allowed: false, reason: "no review yet", skill: "completing-tasks" },
  },
};
export const record: TaskRecord = {
  title: "Redraw the view",
  model: "standard",
  effort: "high",
  priority: "High",
  tier: "bug",
  labels: ["needs-review"],
  milestone: "m-89",
  dependencies: ["TASK-1"],
  description: "the full description",
  plan: "1. Write the test\n2. Make it pass",
  notes: "Checked against the live config",
  acceptanceCriteria: [
    { n: 1, text: "A Vitest test failed first", checked: true },
    { n: 2, text: "make lint-changed passes", checked: false },
  ],
  definitionOfDone: [{ n: 1, text: "The completing-tasks skill was invoked", checked: false }],
  session: "",
};
export const board = [card("TASK-1", "done"), task];
export const props = (over: Partial<Parameters<typeof TaskView>[0]> = {}): Parameters<typeof TaskView>[0] => ({
  task,
  record,
  lane: "Ready",
  now: 1000,
  tasks: board,
  open: () => {},
  milestones: [],
  refusal: null,
  startNote: null,
  names: { ready: "Ready", done: "Done", review: "Review" },
  roles: LIFECYCLE_ROLES,
  saving: false,
  claiming: false,
  close: () => {},
  hide: () => {},
  starMap: () => {},
  move: () => {},
  start: () => {},
  ...over,
});

/** A page of `GET /api/v1/taskRelations` that names none. */
export const noRelations = () => ({ position: 1, taskRelations: [], nextPageToken: "" });

/** Install `writer` as fetch, except that the dialog's board spend and kind list reads and a read of the task itself are answered "not found", its comments with none, and never reach it, so it sees only the writes. The spend read is cached for a minute, so a loaded run lands it in whichever case runs when the cache expires. */
export const stubWrites = (writer: typeof fetch) =>
  vi.stubGlobal("fetch", (url: string | URL | Request, init?: RequestInit) =>
    !init?.method && String(url).startsWith("/api/v1/taskRelations?")
      ? Promise.resolve(Response.json(noRelations()))
      : !init?.method && String(url).includes("/comments?")
        ? Promise.resolve(Response.json(spelled({ comments: [], nextPageToken: "" })))
        : /^\/api\/(analytics\/spend|v1\/taskKinds)$/.test(String(url)) ||
            (!init?.method && /^\/api\/v1\/tasks\/[^/]+$/.test(String(url)))
          ? Promise.resolve(new Response("{}", { status: 404 }))
          : writer(url, init),
  );
