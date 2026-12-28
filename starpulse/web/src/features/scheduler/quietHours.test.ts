import { describe, expect, it, vi } from "vitest";
import { keepBootRead } from "../../shared/bootRead";
import { QuietHoursStore, type Window } from "./quietHours";
import { spelled } from "../../tests/spelled";

const NIGHT: Window = { start: "22:00", end: "07:00", timezone: "America/Denver" };

/** A server that keeps the window as `PATCH /api/v1/admin` does: a window or null, with an unreadable one refused. */
function server(opts: { window?: Window | null; status?: number } = {}) {
  let window = opts.window ?? null;
  const sent: unknown[] = [];
  const fetcher = vi.fn<typeof fetch>((_url, init) => {
    if (opts.status)
      return Promise.resolve(
        new Response(JSON.stringify(spelled({ error: { message: "this instance runs no scheduler" } })), {
          status: opts.status,
        }),
      );
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body)) as { quietHours: Window | null };
      sent.push(body);
      if (body.quietHours && body.quietHours.start === body.quietHours.end) {
        return Promise.resolve(
          new Response(JSON.stringify(spelled({ error: { message: "quiet hours start and end must differ" } })), {
            status: 400,
          }),
        );
      }
      window = body.quietHours;
    }
    return Promise.resolve(
      new Response(JSON.stringify(spelled({ enabled: true, quietHours: window, sampledOn: null, dimensions: [] }))),
    );
  });
  return { fetcher, sent };
}

describe("the Autopilot card's quiet hours", () => {
  it("takes the page load's read once, and a later load asks the server again", async () => {
    const { fetcher } = server({ window: NIGHT });
    const store = new QuietHoursStore(fetcher, () => "UTC");
    keepBootRead(Promise.resolve({ quietHours: NIGHT }));

    await store.load();
    expect(fetcher).not.toHaveBeenCalled();
    expect(store.get().current).toEqual(NIGHT);

    await store.load();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("reads the window the server keeps, and the controls start on it", async () => {
    const store = new QuietHoursStore(server({ window: NIGHT }).fetcher, () => "UTC");

    await store.load();

    expect(store.get()).toMatchObject({
      current: NIGHT,
      loaded: true,
      draft: { on: true, start: "22:00", end: "07:00" },
    });
    expect(store.zone()).toBe("America/Denver"); // the window's own zone, not the browser's
    expect(store.dirty()).toBe(false);
  });

  it("with no window offers one off, in the browser's zone", async () => {
    const store = new QuietHoursStore(server().fetcher, () => "America/Denver");

    await store.load();

    expect(store.get()).toMatchObject({ current: null, loaded: true, draft: { on: false } });
    expect(store.zone()).toBe("America/Denver");
  });

  it("names why it cannot be read, as on a server with no scheduler", async () => {
    const store = new QuietHoursStore(server({ status: 404 }).fetcher, () => "UTC");

    await store.load();

    expect(store.get()).toMatchObject({ loaded: false, unavailable: "this instance runs no scheduler" });
  });

  it("saves an edited window in the zone it is shown in, not the browser's", async () => {
    const { fetcher, sent } = server({ window: NIGHT });
    const store = new QuietHoursStore(fetcher, () => "Europe/Berlin");
    await store.load();

    store.edit({ start: "21:30" });
    await store.save();

    expect(sent).toEqual([{ quietHours: { start: "21:30", end: "07:00", timezone: "America/Denver" } }]);
  });

  it("saves a window turned on in the browser's zone, and the server's answer becomes the window", async () => {
    const { fetcher, sent } = server();
    const store = new QuietHoursStore(
      fetcher,
      () => "America/Denver",
      () => 1000,
    );
    await store.load();

    store.edit({ on: true, start: "21:30" });
    expect(store.dirty()).toBe(true);
    await store.save();

    expect(sent).toEqual([{ quietHours: { start: "21:30", end: "07:00", timezone: "America/Denver" } }]);
    expect(store.get()).toMatchObject({
      current: { start: "21:30", end: "07:00" },
      phase: { kind: "saved", at: 1000 },
    });
    expect(store.dirty()).toBe(false);
  });

  it("clears the window when turned off", async () => {
    const { fetcher, sent } = server({ window: NIGHT });
    const store = new QuietHoursStore(fetcher, () => "UTC");
    await store.load();

    store.edit({ on: false });
    await store.save();

    expect(sent).toEqual([{ quietHours: null }]);
    expect(store.get().current).toBeNull();
  });

  it("shows the server's refusal and keeps the window it had", async () => {
    const store = new QuietHoursStore(server({ window: NIGHT }).fetcher, () => "UTC");
    await store.load();

    store.edit({ end: "22:00" });
    await store.save();

    expect(store.get()).toMatchObject({
      current: NIGHT,
      phase: { kind: "refused", reason: "quiet hours start and end must differ" },
    });
    store.edit({ end: "06:00" });
    expect(store.get().phase).toEqual({ kind: "idle" }); // editing clears the last message
  });
});
