import { afterEach, expect, test, vi } from "vitest";
import { apiFetch } from "./apiFetch";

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

test.each(["POST", "PUT", "PATCH", "DELETE"])("a %s names the operator as its writer", async (method) => {
  const fetcher = stubbedFetch();
  await apiFetch("/api/v1/milestones", { method });
  expect(new Headers(fetcher.mock.calls[0][1]?.headers).get("X-StarPulse-Writer")).toBe("operator");
});
