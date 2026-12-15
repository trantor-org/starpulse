import { vi } from "vitest";
import { LIFECYCLE_ROLES } from "./lifecycleRoles";
import type { KanbanTask } from "../features/kanban/kanbanModel";
import type { TaskView } from "../features/kanban/TaskView";
import type { TaskDetail, TaskRecord } from "../features/kanban/taskViewModel";

/** Test fixtures shared by the task view's test files. */
/** A Task's Detail as `GET /api/tasks/{id}` answers it, around `record`. */
export const detailOf = (record: TaskRecord | object, over: Partial<TaskDetail> = {}): TaskDetail => ({
  record: record as TaskRecord, planRevisions: 0, moves: [], machineTasks: [], spend: [], spendSplits: [], incident: null, ...over,
});


export const task: KanbanTask = {
  id: "TASK-9", title: "Redraw the view", lane: "ready", milestone: "m-89", labels: ["needs-review"], assignee: "@alice", model: "standard", effort: "high",
  dependencies: ["TASK-1"], openDeps: 0, prs: [{ number: 12, repo: "o/r", url: "http://pr/12", checks: "pass", merged: false, merge_sha: null, merged_at: null, threads: 0, behind_main: null, stale: false }],
  pauseReason: "", live: null, released: false, entered: 700, created: 100, workableSince: null,
  machines: [{ machine: "in-progress", state: "pr_opened", at: 900, trail: [] }],
  moves: { in_progress: { allowed: true, reason: "", skill: "" }, review: { allowed: false, reason: "no review yet", skill: "completing-tasks" } },
};
export const record: TaskRecord = {
  title: "Redraw the view", model: "standard", effort: "high", priority: "High", tier: "bug", labels: ["needs-review"], milestone: "m-89", dependencies: ["TASK-1"],
  description: "the full description", plan: "1. Write the test\n2. Make it pass", notes: "Checked against the live config",
  acceptanceCriteria: [{ n: 1, text: "A Vitest test failed first", checked: true }, { n: 2, text: "make lint-changed passes", checked: false }],
  definitionOfDone: [{ n: 1, text: "The completing-tasks skill was invoked", checked: false }],
  session: "",
};
export const card = (id: string, lane: string, over: Partial<KanbanTask> = {}): KanbanTask => ({ ...task, id, title: `title ${id}`, lane, dependencies: [], prs: [], machines: [], ...over });
export const board = [card("TASK-1", "done"), task];
export const props = (over: Partial<Parameters<typeof TaskView>[0]> = {}): Parameters<typeof TaskView>[0] => ({
  task, record, lane: "Ready", now: 1000, tasks: board, open: () => {}, milestones: [], refusal: null, startNote: null,
  names: { ready: "Ready", done: "Done", review: "Review" }, roles: LIFECYCLE_ROLES, saving: false, claiming: false,
  close: () => {}, hide: () => {}, constellation: () => {}, move: () => {}, start: () => {}, ...over,
});

/** Install `writer` as fetch, except that the dialog's Docs and spend reads (the board's and the task's) are answered "not found" and never reach it, so it sees only the writes. The spend read is cached for a minute, so a loaded run lands it in whichever case runs when the cache expires. */
export const stubWrites = (writer: typeof fetch) => vi.stubGlobal("fetch", (url: string | URL | Request, init?: RequestInit) => (
  /^\/(api\/(milestones\/|docs$|analytics\/spend$)|graphql$)/.test(String(url)) ? Promise.resolve(new Response("{}", { status: 404 })) : writer(url, init)
));
