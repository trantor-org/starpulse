import { describe, expect, it, vi } from "vitest";
import { KEEP_DEFAULT, keptSince, loadKeeps } from "../../shared/boardKeep";
import { BoardKeepStore } from "./boardKeep";
import { spelled } from "../../tests/spelled";

const NOON = Date.UTC(2026, 10, 26, 19, 0) / 1000; // 12:00 America/Denver on 2026-11-26

const answering = (status: number, body: object = {}) =>
  vi.fn(async () => new Response(JSON.stringify(spelled(body)), { status })) as unknown as typeof fetch;

describe("keptSince", () => {
  // Each row is the start of a 2026 day in its zone, then of the next day, across a clock change for the last two
  it.each([
    ["Europe/Berlin", Date.UTC(2026, 10, 25, 23), Date.UTC(2026, 10, 26, 23)],
    ["America/Denver", Date.UTC(2026, 2, 8, 7), Date.UTC(2026, 2, 9, 6)],
    ["America/Santiago", Date.UTC(2026, 8, 6, 4), Date.UTC(2026, 8, 7, 3)],
  ])("is %s's midnight for Until midnight, and the next day's once the clock passes it", (zone, from, next) => {
    const midnight = { keep: "midnight", hours: 24 } as const;
    expect(keptSince(midnight, from / 1000 + 12 * 3600, zone)).toBe(from / 1000);
    expect(keptSince(midnight, next / 1000 - 1, zone)).toBe(from / 1000);
    expect(keptSince(midnight, next / 1000, zone)).toBe(next / 1000);
  });
  it("counts back the hours for For, and keeps nothing for Not kept", () => {
    expect(keptSince({ keep: "hours", hours: 6 }, NOON, "UTC")).toBe(NOON - 6 * 3600);
    expect(keptSince({ keep: "off", hours: 6 }, NOON, "UTC")).toBe(Infinity);
  });
});

describe("loadKeeps", () => {
  it("reads each view and falls back to the default for anything unreadable", () => {
    const raw = { starmap: { keep: "midnight", hours: 6 }, kanban: { keep: "x", hours: 0 } };
    expect(loadKeeps(raw, "Europe/Berlin")).toEqual({
      starmap: { keep: "midnight", hours: 6 },
      kanban: KEEP_DEFAULT,
      timezone: "Europe/Berlin",
    });
    expect(loadKeeps(undefined).starmap).toEqual(KEEP_DEFAULT);
    expect(loadKeeps(undefined).timezone).toBe("UTC");
  });

  it.each(["midnight", "MIDNIGHT"])("reads a saved keep of %s", (keep) => {
    expect(loadKeeps({ kanban: { keep, hours: 6 } }).kanban).toEqual({ keep: "midnight", hours: 6 });
  });
});

describe("BoardKeepStore", () => {
  it("sends only the view it changes, and holds what the server kept", async () => {
    const fetcher = answering(200);
    const store = new BoardKeepStore(fetcher);
    await store.pick("kanban", "midnight");
    expect(fetcher).toHaveBeenCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ board: { kanban: { keep: "midnight" } } }),
    });
    expect(store.keeps().kanban).toEqual({ keep: "midnight", hours: 24 });
    expect(store.keeps().starmap).toEqual(KEEP_DEFAULT);
    expect(store.get().outcome).toEqual({ kind: "saved" });
  });

  it("leaves a refused value in the field and the held keep unchanged, then clears the refusal on a valid value", async () => {
    const refusing = answering(422, {
      error: { message: "invalid request: board.kanban.hours: Input should be greater than or equal to 1" },
    });
    const store = new BoardKeepStore(refusing);
    store.edit("kanban", "0");
    await store.commit("kanban");
    expect(store.get().outcome).toEqual({
      kind: "refused",
      reason: 'board.kanban.hours must be a number of hours from 1 to 720; got "0".',
    });
    expect(store.get().drafts.kanban).toBe("0");
    expect(store.keeps().kanban.hours).toBe(24);

    const accepting = new BoardKeepStore(answering(200));
    accepting.edit("kanban", "0");
    accepting.edit("kanban", "48");
    await accepting.commit("kanban");
    expect(accepting.get().outcome).toEqual({ kind: "saved" });
    expect(accepting.keeps().kanban).toEqual({ keep: "hours", hours: 48 });
  });

  it("sends text that is no number as typed, so the server's refusal names it", async () => {
    const fetcher = answering(400, { error: { message: "bad" } });
    const store = new BoardKeepStore(fetcher);
    store.edit("starmap", "abc");
    await store.commit("starmap");
    expect(fetcher).toHaveBeenCalledWith("/api/v1/admin", {
      method: "PATCH",
      body: JSON.stringify({ board: { starmap: { keep: "hours", hours: "abc" } } }),
    });
  });

  it("sends nothing for a field left as the server holds it", async () => {
    const fetcher = answering(200);
    await new BoardKeepStore(fetcher).commit("kanban");
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("keeps what was typed while a save was in flight, and shows the server's value when nothing was", async () => {
    let answer: (r: Response) => void = () => {};
    const slow = vi.fn(() => new Promise<Response>((resolve) => (answer = resolve))) as unknown as typeof fetch;
    const store = new BoardKeepStore(slow);
    store.edit("kanban", "6");
    const saving = store.commit("kanban");
    store.edit("kanban", "12");
    answer(new Response("{}", { status: 200 }));
    await saving;
    expect(store.keeps().kanban.hours).toBe(6);
    expect(store.get().drafts.kanban).toBe("12");

    store.edit("kanban", " 8 ");
    const again = store.commit("kanban");
    answer(new Response("{}", { status: 200 }));
    await again;
    expect(store.get().drafts.kanban).toBe("8");
  });

  it("applies only the latest write of a view when an older one answers last, and leaves the other view's alone", async () => {
    const answers: ((r: Response) => void)[] = [];
    const slow = vi.fn(() => new Promise<Response>((resolve) => answers.push(resolve))) as unknown as typeof fetch;
    const store = new BoardKeepStore(slow);
    const first = store.pick("starmap", "off");
    const second = store.pick("starmap", "midnight");
    const other = store.pick("kanban", "off");
    answers[1](new Response("{}", { status: 200 }));
    answers[2](new Response("{}", { status: 200 }));
    answers[0](new Response("{}", { status: 200 }));
    await Promise.all([first, second, other]);
    expect(store.keeps().starmap.keep).toBe("midnight");
    expect(store.keeps().kanban.keep).toBe("off");
  });
});
