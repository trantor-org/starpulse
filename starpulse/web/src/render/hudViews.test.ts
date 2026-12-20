import { expect, it, vi } from "vitest";
import { loadHudViews } from "./hudViews";

const needed = vi.hoisted(() => vi.fn((chunk: Promise<unknown>) => chunk));
vi.mock("../shared/needed", () => ({ needed }));

it("needs the chunks that fill the Star Map's task count and leaderboard, so a failed load reloads", async () => {
  await loadHudViews();

  expect(needed).toHaveBeenCalledTimes(1);
});
