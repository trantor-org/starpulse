import { describe, expect, it, vi } from "vitest";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import type { KanbanTask } from "./kanbanModel";
import { RENAMED_ROLES } from "./rolesFixtures";
import { MoveStore, type Post, type Reply } from "./move";
import {
  StartStore,
  canDrag,
  choose,
  defaultPick,
  dropAsks,
  fetchHarnesses,
  modelsOf,
  placeClaims,
  postStart,
  runsOn,
  startLane,
  startable,
  type Harnesses,
  type PostStart,
  type StartReply,
} from "./start";
import { said, spelled } from "../../tests/spelled";

const OK = { allowed: true, reason: "", skill: "" };
const GUARD = { allowed: false, reason: "TASK-D3 is not Done", skill: "" };
const task = (
  id: string,
  lane: string,
  assignee = "",
  moves: KanbanTask["moves"] = { in_progress: OK },
): KanbanTask => ({
  id,
  title: id,
  lane,
  milestone: "",
  labels: [],
  assignee,
  dependencies: [],
  openDeps: 0,
  prs: [],
  pauseReason: "",
  live: null,
  moves,
  entered: 0,
  created: null,
  workableSince: null,
  machines: [],
});
const HARNESSES = spelled<Harnesses>({
  tiers: ["fast", "standard", "deep"],
  harnesses: [
    {
      name: "claude-code",
      label: "Claude Code",
      sessions: true,
      reason: "",
      tiers: {
        fast: { model: "haiku", efforts: [] },
        standard: { model: "sonnet", efforts: ["medium", "high"] },
        deep: { model: "opus", efforts: ["medium", "high"], models: { medium: "opus-4-medium" } },
      },
    },
    {
      name: "other",
      label: "Other",
      sessions: false,
      reason: "Remote Control is Claude's",
      tiers: { standard: { model: "gpt-5", efforts: ["medium", "high"] } },
    },
  ],
});

/** A session-start the test settles by hand, so the card can be read while the start is in flight. */
const service = () => {
  let settle!: (r: StartReply) => void;
  const post = vi.fn<PostStart>(() => new Promise<StartReply>((resolve) => (settle = resolve)));
  return { post, settle: (r: StartReply) => settle(r) };
};
const stores = () => {
  const writer = vi.fn<Post>(() => Promise.resolve<Reply>({ ok: true }));
  const moves = new MoveStore(writer, () => 900);
  const { post, settle } = service();
  return { writer, moves, post, settle, starts: new StartStore(post, moves, HARNESSES) };
};
const flush = () => new Promise((r) => setTimeout(r));

describe("the start question", () => {
  it("is asked when a Ready card is dropped on In progress", () => {
    expect(dropAsks(task("TASK-D1", "ready"), "in_progress", LIFECYCLE_ROLES)).toBe(true);
  });

  it.each([
    ["waiting", LIFECYCLE_ROLES],
    ["needs_attention", LIFECYCLE_ROLES],
    ["parked", RENAMED_ROLES],
    ["on_me", RENAMED_ROLES],
  ] as const)("is never asked for a %s card, whose lane holds the waiting or the attention role", (lane, roles) => {
    const t = task("TASK-D1", lane, "", { [roles.working!]: OK });

    expect([startLane(t, roles), startable(t, roles), dropAsks(t, roles.working!, roles)]).toEqual([
      false,
      false,
      false,
    ]);
  });

  it("starts a listed card, whose moves the list leaves unjudged, and leaves the refusal to the start", () => {
    expect(startable(task("TASK-D1", "ready", "", {}), LIFECYCLE_ROLES)).toBe(true);
    expect(dropAsks(task("TASK-D1", "ready", "", {}), "in_progress", LIFECYCLE_ROLES)).toBe(true);
  });

  it("does not start a frozen card, whose claim the freeze refuses", () => {
    expect(
      startable(
        { ...task("TASK-D1", "ready", "", {}), frozen: { at: "2026-11-28T00:00:00Z", by: "operator", reason: "x" } },
        LIFECYCLE_ROLES,
      ),
    ).toBe(false);
  });

  it("is not asked for another column, for Review's send-back, or for a move a guard refuses", () => {
    expect(dropAsks(task("TASK-D1", "ready", "", { waiting: OK, in_progress: OK }), "waiting", LIFECYCLE_ROLES)).toBe(
      false,
    );
    expect(dropAsks(task("TASK-D1", "review"), "in_progress", LIFECYCLE_ROLES)).toBe(false);
    expect(dropAsks(task("TASK-D1", "ready", "", { in_progress: GUARD }), "in_progress", LIFECYCLE_ROLES)).toBe(false);
    expect(startable(task("TASK-D1", "ready", "", { in_progress: GUARD }), LIFECYCLE_ROLES)).toBe(false);
  });

  it.each(["drop", "modal", "play"] as const)("opens from a %s on the task with its pick", (via) => {
    const { starts } = stores();

    starts.ask({ ...task("TASK-D1", "ready"), model: "deep", effort: "medium" }, via, LIFECYCLE_ROLES);

    expect(starts.get().asking).toMatchObject({
      task: { id: "TASK-D1" },
      via,
      pick: { harness: "claude-code", tier: said("deep"), effort: said("medium") },
    });
  });

  it("opens on the task's model and effort when a session holds it", () => {
    const { starts } = stores();

    starts.ask(
      { ...task("TASK-D1", "ready", "https://claude.ai/code/session_x"), model: "deep", effort: "medium" },
      "play",
      LIFECYCLE_ROLES,
    );

    expect(starts.get().asking).toMatchObject({
      pick: { harness: "claude-code", tier: said("deep"), effort: said("medium") },
    });
  });

  it("key 1 starts a session on the picked model and effort and key 2 moves the task without one", async () => {
    const { starts, post, moves, writer } = stores();
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);
    starts.pick(spelled({ tier: "deep" }));

    expect(starts.key("1")).toBe(true);
    expect(post).toHaveBeenCalledWith("TASK-D1", spelled({ harness: "claude-code", tier: "deep", effort: "high" }));
    expect(starts.get().asking).toBeNull();

    starts.ask(task("TASK-D2", "ready"), "drop", LIFECYCLE_ROLES);
    expect(starts.key("2")).toBe(true);
    await flush();
    expect(writer).toHaveBeenCalledWith("TASK-D2", "in_progress", "ready");
    expect(moves.get().pending["TASK-D2"]).toMatchObject({ from: "ready", to: "in_progress" });
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("Esc returns the card and starts nothing", () => {
    const { starts, post, writer } = stores();
    starts.ask(task("TASK-D1", "ready"), "drop", LIFECYCLE_ROLES);

    expect(starts.key("Escape")).toBe(true);
    expect(starts.get().asking).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(writer).not.toHaveBeenCalled();
    expect(starts.key("1")).toBe(false); // nothing is asked now
  });

  it("starts no session when no harness can run one, and still works it manually", async () => {
    const writer = vi.fn<Post>(() => Promise.resolve<Reply>({ ok: true }));
    const { post } = service();
    const starts = new StartStore(post, new MoveStore(writer, () => 900));
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);

    expect(starts.canStart()).toBe(false);
    expect(starts.key("1")).toBe(false);
    expect(post).not.toHaveBeenCalled();
    expect(starts.key("2")).toBe(true);
    await flush();
    expect(writer).toHaveBeenCalledWith("TASK-D1", "in_progress", "ready");
  });

  it("offers the harnesses the server named once they load", () => {
    const { post } = service();
    const starts = new StartStore(post, new MoveStore(vi.fn<Post>(), () => 900));

    starts.load(HARNESSES);
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);

    expect([starts.get().harnesses, starts.canStart()]).toEqual([HARNESSES, true]);
  });

  it("answers no other key than 1, 2 and Escape, so key 3 leaves the question open", () => {
    const { post, starts } = stores();
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);

    expect(starts.key("3")).toBe(false);
    expect(post).not.toHaveBeenCalled();
    expect(starts.get().asking).not.toBeNull();
  });

  it("is not asked for a card already waiting for its claim", () => {
    const { starts } = stores();
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);
    starts.key("1");

    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);

    expect(starts.get().asking).toBeNull();
  });
});

describe("the pick", () => {
  const picked = (tier: string, effort: string) => spelled({ harness: "claude-code", tier, effort });

  it("offers the harness's tiers a task can be assigned", () => {
    expect(modelsOf(HARNESSES.harnesses[0], HARNESSES)).toEqual([said("standard"), said("deep")]);
  });

  it("defaults to the task's model and effort, or standard at high", () => {
    expect(defaultPick({ model: "deep", effort: "medium" }, HARNESSES)).toEqual(picked("deep", "medium"));
    expect(defaultPick({}, HARNESSES)).toEqual(picked("standard", "high"));
    expect(defaultPick({ model: "fast", effort: "" }, HARNESSES)).toEqual(picked("standard", "high"));
  });

  it("finds the task's model and effort however the task spells them, in the harness's spelling", () => {
    expect(defaultPick({ model: "DEEP", effort: "MEDIUM" }, HARNESSES)).toEqual(picked("deep", "medium"));
  });

  it("keeps the task's model when its effort is unset or not offered, restoring high", () => {
    expect(defaultPick({ model: "deep" }, HARNESSES)).toEqual(picked("deep", "high"));
    expect(defaultPick({ model: "deep", effort: "max" }, HARNESSES)).toEqual(picked("deep", "high"));
  });

  it("drops the effort for a tier that takes none and restores one for a tier that does", () => {
    const fast = choose(picked("standard", "medium"), HARNESSES, spelled({ tier: "fast" }));
    expect(fast).toEqual(picked("fast", ""));
    expect(choose(fast, HARNESSES, spelled({ tier: "deep" }))).toEqual(picked("deep", "high"));
  });

  it("names the model, effort and harness it runs on", () => {
    expect(runsOn(picked("standard", "medium"), HARNESSES)).toBe("runs sonnet at medium effort on Claude Code");
    expect(runsOn(picked("deep", "medium"), HARNESSES)).toBe("runs opus-4-medium at medium effort on Claude Code");
    expect(runsOn(picked("fast", ""), HARNESSES)).toBe("runs haiku on Claude Code");
  });

  it("names the tier when the harness names no model for it", () => {
    expect(runsOn(spelled({ harness: "other", tier: "deep", effort: "" }), HARNESSES)).toBe("runs deep on Other");
  });
});

describe("a started card", () => {
  it("moves to In progress at once, marked starting, then waiting for its claim", async () => {
    const { starts, settle } = stores();
    const t = task("TASK-D1", "ready");
    starts.ask(t, "play", LIFECYCLE_ROLES);
    starts.key("1");

    expect(starts.get().claiming["TASK-D1"]).toEqual({ from: "ready", phase: "starting" });
    expect(placeClaims([t], starts.get(), LIFECYCLE_ROLES)[0].lane).toBe("in_progress");
    expect(canDrag("TASK-D1", starts.get())).toBe(false);

    settle({ ok: true });
    await flush();

    expect(starts.get().claiming["TASK-D1"]).toEqual({ from: "ready", phase: "waiting" });
  });

  it("returns to its column with the reason when the start fails", async () => {
    const { starts, settle } = stores();
    const t = task("TASK-D1", "ready");
    starts.ask(t, "play", LIFECYCLE_ROLES);
    starts.key("1");

    settle({ ok: false, reason: "tmux could not start session task-1" });
    await flush();

    expect(starts.get().claiming).toEqual({});
    expect(starts.get().failed["TASK-D1"]).toEqual({ from: "ready", reason: "tmux could not start session task-1" });
    expect(placeClaims([t], starts.get(), LIFECYCLE_ROLES)[0].lane).toBe("ready");
    expect(canDrag("TASK-D1", starts.get())).toBe(true);
  });

  it("clears its mark once the projection reports the agent's claim", async () => {
    const { starts, settle } = stores();
    starts.ask(task("TASK-D1", "ready"), "play", LIFECYCLE_ROLES);
    starts.key("1");
    settle({ ok: true });
    await flush();

    starts.sync([task("TASK-D1", "in_progress")]);

    expect(starts.get().claiming).toEqual({});
    expect(starts.get().failed).toEqual({});
  });
});

describe("the requests", () => {
  it("POSTs the model, effort and harness to the task's start", async () => {
    const fetcher = vi.fn<typeof fetch>(() => Promise.resolve(new Response("{}", { status: 202 })));

    expect(await postStart("TASK-D1", { harness: "claude-code", tier: "deep", effort: "high" }, fetcher)).toEqual({
      ok: true,
    });
    expect(fetcher).toHaveBeenCalledWith("/api/v1/tasks/TASK-D1:start", {
      method: "POST",
      body: JSON.stringify({ model: "deep", effort: "high", harness: "claude-code" }),
    });
  });

  it("reads a refused or failed start's reason, and an unreachable server as one", async () => {
    const refused = vi.fn<typeof fetch>(() =>
      Promise.resolve(new Response(JSON.stringify(spelled({ error: { message: "tmux failed" } })), { status: 502 })),
    );
    const down = vi.fn<typeof fetch>(() => Promise.reject(new Error("offline")));

    expect(await postStart("TASK-D1", { harness: "claude-code", tier: "deep", effort: "high" }, refused)).toEqual({
      ok: false,
      reason: "tmux failed",
    });
    expect(await postStart("TASK-D1", { harness: "claude-code", tier: "deep", effort: "high" }, down)).toEqual({
      ok: false,
      reason: "the start did not reach the server",
    });
  });

  it("reads the harnesses, and none when the server cannot say", async () => {
    const served = vi.fn<typeof fetch>(() => Promise.resolve(new Response(JSON.stringify(HARNESSES))));
    const down = vi.fn<typeof fetch>(() => Promise.reject(new Error("offline")));

    expect(await fetchHarnesses(served)).toEqual(HARNESSES);
    expect(await fetchHarnesses(down)).toEqual({ tiers: [], harnesses: [] });
  });
});
