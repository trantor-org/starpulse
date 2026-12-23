import { afterEach, expect, it, vi } from "vitest";
import { needed } from "./needed";

afterEach(() => vi.unstubAllGlobals());

it("tells index.html's head when a chunk the page cannot draw without fails, and still fails it", async () => {
  const page = new EventTarget(),
    heard = vi.fn();
  page.addEventListener("starpulse:view-failed", heard);
  vi.stubGlobal("window", page);

  await needed(Promise.resolve("loaded"));
  expect(heard).not.toHaveBeenCalled();
  await expect(needed(Promise.reject(new Error("aborted")))).rejects.toThrow("aborted");

  expect(heard).toHaveBeenCalledTimes(1);
});
