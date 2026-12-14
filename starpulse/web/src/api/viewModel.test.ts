import { describe, expect, it } from "vitest";
import { hold } from "./stream";
import { foldTaskChange, readOfModel } from "./viewModel";

const roles = { initial: null, final: null, done: "done", working: "in_progress", ready: "ready", waiting: null, review: null, verifying: null, attention: null, startable: [], lanes: ["ready"] };
const rel = { pull_requests: [{ repo: "o/r", number: 5, state: "OPEN", isDraft: false, mergeable: "MERGEABLE", checks: "pass", threads: 0, mergedAt: null, mergeSha: null }] };
const card = { id: "PROJ-1", title: "a card", state: "ready", created: 100, entered: 200, workable: true, rel };
const summary = {
  ...card, uuid: "u", key: "PROJ-1", updatedAt: 300, finishedDependencies: [], profile: "p", kind: "execute", previousLane: null, phase: null, substate: null, skill: null,
  assignee: "", milestone: null, tier: "", type: "", source: "", impact: "", urgency: "", model: null, effort: null, labels: [], dependencies: [], waitingForRoom: null,
  sessionActivity: null, awaiting: null, frozen: null, startCriteria: [], pauseReason: "", worked: null,
};

describe("a View model Card", () => {
  it("holds the same Task as the Summary a change carries, so a change to nothing it draws redraws nothing", () => {
    const held = hold(readOfModel({ view: "kanban", template: "kanban", shaper: "group-by-state", position: 1, model: {
      taskPrefix: "PROJ", roles, machines: [], columns: [{ state: "ready", label: "Ready", count: 1, stacks: [{ milestone: null, cards: [card] }] }],
      off: [], settled: [], milestoneDone: [], archivedToday: 0, rows: [],
    } } as never), null);

    expect(foldTaskChange(held, { position: 2, id: "PROJ-1", event: null, card: summary } as never)).toBe(false);
  });
});
