import { describe, expect, it } from "vitest";
import { hold } from "./stream";
import { foldTaskChange, taskOfSummary } from "./taskChange";

const roles = {
  initial: null,
  final: null,
  done: "done",
  working: "in_progress",
  ready: "ready",
  waiting: null,
  review: null,
  verifying: null,
  attention: null,
  startable: [],
  lanes: ["ready"],
};
const rel = {
  pull_requests: [
    {
      repo: "o/r",
      number: 5,
      state: "OPEN",
      isDraft: false,
      checksVerdict: "passed",
      checksSettled: true,
      conflictVerdict: "mergeable",
      threads: 0,
      url: "https://github.com/o/r/pull/5",
    },
  ],
};
const summary = {
  id: "PROJ-1",
  title: "a card",
  state: "ready",
  created: 100,
  entered: 200,
  workable: true,
  rel,
  uuid: "u",
  key: "PROJ-1",
  updatedAt: 300,
  profile: "p",
  previousLane: null,
  assignee: "",
  milestone: null,
  tier: "",
  type: "",
  source: "",
  model: null,
  effort: null,
  labels: [],
  dependencies: [],
  awaiting: null,
  frozen: null,
  startCriteria: [],
  pauseReason: "",
};

describe("a change carrying the Summary a list read held", () => {
  it("redraws nothing when only fields no card draws moved", () => {
    const held = hold(
      {
        tasks: {
          position: 1,
          items: [taskOfSummary(summary as never)],
          settled: [],
          milestoneDone: [],
          archivedToday: 0,
        },
        board: { taskPrefix: "PROJ", roles, machines: [], layout: [] },
      } as never,
      null,
    );

    expect(
      foldTaskChange(held, {
        id: "PROJ-1",
        event: null,
        card: taskOfSummary({ ...summary, updatedAt: 400 } as never),
      }),
    ).toBe(false);
  });
});
