import { afterEach, expect, test, vi } from "vitest";
import { apiFetch, holdPlace, inTurn } from "./apiFetch";

afterEach(() => vi.unstubAllGlobals());

function stubbedFetch() {
  const fetcher = vi.fn<typeof fetch>(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

const sentType = (fetcher: ReturnType<typeof stubbedFetch>) =>
  new Headers(fetcher.mock.calls[0][1]?.headers).get("content-type");

test.each(["POST", "PUT", "PATCH", "DELETE"])(
  "a %s with no body still says it is JSON, which the server requires of every write",
  async (method) => {
    const fetcher = stubbedFetch();
    await apiFetch("/api/v1/tasks/TASK-1/start", { method });
    expect(sentType(fetcher)).toBe("application/json");
  },
);

test("a write's own content type is kept", async () => {
  const fetcher = stubbedFetch();
  await apiFetch("/api/v1/tasks", {
    method: "POST",
    headers: { "content-type": "application/json; charset=utf-8" },
    body: "{}",
  });
  expect(sentType(fetcher)).toBe("application/json; charset=utf-8");
});

test("a read is sent with no content type", async () => {
  const fetcher = stubbedFetch();
  await apiFetch("/api/v1/harnesses");
  expect(sentType(fetcher)).toBeNull();
});

test.each([undefined, "GET", "POST"])(
  "a %s request names the page and the commit it was built from",
  async (method) => {
    const fetcher = stubbedFetch();
    await apiFetch("/api/v1/harnesses", { method });
    const sent = new Headers(fetcher.mock.calls[0][1]?.headers);
    expect(sent.get("X-StarPulse-Client")).toBe("web");
    expect(sent.get("X-StarPulse-Client-Commit")).toMatch(/^[0-9a-f]{40}$/);
  },
);

// A release can serve a page an earlier one built, so the release the server filled in wins over the build's.
test("a page the server filled names the served release's commit", async () => {
  const fetcher = stubbedFetch();
  vi.stubGlobal("__boot", { commit: "abc1234def" });
  await apiFetch("/api/v1/harnesses");
  expect(new Headers(fetcher.mock.calls[0][1]?.headers).get("X-StarPulse-Client-Commit")).toBe("abc1234def");
});

/** A server that answers nothing until told to: `answer` and `fail` settle the read of that URL. */
function heldFetch() {
  const sent: string[] = [];
  const held = new Map<string, { answer(): void; fail(): void }>();
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push(url);
    return new Promise<Response>((answer, fail) => {
      init?.signal?.addEventListener("abort", () => fail(init.signal!.reason));
      held.set(url, { answer: () => answer(new Response("{}")), fail: () => fail(new TypeError("unreachable")) });
    });
  });
  return { sent, held };
}
const settle = () => new Promise((done) => setTimeout(done, 0));

const load = inTurn(apiFetch);

test("a fourth read of a load waits until one of three answers or fails, and a read asked for on its own waits for none", async () => {
  const { sent, held } = heldFetch();
  const reads = ["/1", "/2", "/3", "/4", "/5"].map((url) =>
    load(url).then(
      () => url,
      () => `${url} failed`,
    ),
  );
  void apiFetch("/asked");
  expect(sent).toEqual(["/1", "/2", "/3", "/asked"]);

  held.get("/2")!.fail();
  await settle();
  expect(sent.slice(4)).toEqual(["/4"]);
  held.get("/1")!.answer();
  await settle();
  expect(sent.slice(4)).toEqual(["/4", "/5"]);

  ["/3", "/4", "/5"].forEach((url) => held.get(url)!.answer());
  expect(await Promise.all(reads)).toEqual(["/1", "/2 failed", "/3", "/4", "/5"]);
});

test.each(["its own", "its load's"])(
  "a read %s signal gives up while it waits its turn is never sent, and takes no place",
  async (whose) => {
    const { sent, held } = heldFetch();
    const busy = ["/1", "/2", "/3"].map((url) => load(url));
    const gone = new AbortController();
    const waiting =
      whose === "its own" ? load("/given-up", { signal: gone.signal }) : inTurn(apiFetch, gone.signal)("/given-up");
    const next = load("/next");
    gone.abort(new Error("given up"));
    await expect(waiting).rejects.toThrow("given up");

    held.get("/1")!.answer();
    await settle();
    expect(sent).toEqual(["/1", "/2", "/3", "/next"]);
    ["/2", "/3", "/next"].forEach((url) => held.get(url)!.answer());
    await Promise.all([...busy, next]);
  },
);

test("a read the page's head sent counts against the three until it is answered", async () => {
  const { sent, held } = heldFetch();
  let answered!: () => void;
  holdPlace(new Promise<void>((done) => (answered = done)));
  const reads = ["/1", "/2", "/3"].map((url) => load(url));
  expect(sent).toEqual(["/1", "/2"]);

  answered();
  await settle();
  expect(sent).toEqual(["/1", "/2", "/3"]);
  ["/1", "/2", "/3"].forEach((url) => held.get(url)!.answer());
  await Promise.all(reads);
});

test.each(["POST", "PUT", "PATCH", "DELETE"])("a %s names the operator as its writer", async (method) => {
  const fetcher = stubbedFetch();
  await apiFetch("/api/v1/milestones", { method });
  expect(new Headers(fetcher.mock.calls[0][1]?.headers).get("X-StarPulse-Writer")).toBe("operator");
});
