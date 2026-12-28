import { describe, expect, it } from "vitest";
import { hold } from "./pageStream";
import { foldTaskChange } from "./taskChange";
import { cardOfV1 } from "./v1";
import { streamedLinks } from "./streamedLinks";
import { v1Card } from "../tests/v1Answers";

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

const card = (over: object = {}) => cardOfV1(v1Card({ ...summary, ...over }) as never);

describe("a change carrying the card a list read held", () => {
  it("redraws nothing when only fields no card draws moved", () => {
    const held = hold(
      {
        tasks: {
          position: 1,
          items: [card()],
          settled: [],
          milestoneDone: [],
          archivedToday: 0,
        },
        board: { taskPrefix: "PROJ", roles, machines: [], layout: [] },
      } as never,
      null,
    );

    expect(foldTaskChange(held, { id: "PROJ-1", event: null, card: card({ updatedAt: 400 }) })).toBe(false);
  });
});

describe("a change's card", () => {
  const board = () => ({
    tasks: { position: 1, items: [card()], settled: [], milestoneDone: [], archivedToday: 0 },
    board: { taskPrefix: "PROJ", roles, machines: [], layout: [] },
  });

  it("keeps the links it carried until the page reads its cards again", () => {
    const held = hold(board() as never, null);
    const wait = { kind: "INCIDENT", source: "i", task: { key: "PROJ-2" }, criterion: null, done: false };

    foldTaskChange(held, { id: "PROJ-1", event: null, card: card({ dependencies: [wait] }) });
    const carried = streamedLinks.of("PROJ-1");
    hold(board() as never, null);

    expect(carried).toEqual({ dependencies: ["PROJ-2"], parks: [{ id: "PROJ-2", source: "i" }] });
    expect(streamedLinks.of("PROJ-1")).toBeUndefined();
  });
});
