import { expect, it, vi } from "vitest";
import type { ViewName } from "./shared/nav";

const loaded: string[] = [];
const boot = vi.fn<(mount: () => void, preload: (view: ViewName) => void) => void>();
vi.mock("./boot", () => ({ boot }));
vi.mock("./render/fonts", () => ({ loadFonts: vi.fn() }));
vi.mock("./features/clusters/Clusters", () => (loaded.push("clusters"), {}));
vi.mock("./templates/kanban/Kanban", () => (loaded.push("kanban"), { Kanban: () => null }));
vi.mock("./mount", () => ({}));
const needed = vi.hoisted(() => vi.fn((chunk: Promise<unknown>) => chunk));
vi.mock("./shared/needed", () => ({ needed }));

it("fetches the chunk of the view the page opens on beside the page's, so it does not wait for the page to mount", async () => {
  await import("./main");
  const preload = boot.mock.calls[0]![1];

  preload("clusters");
  await vi.waitFor(() => expect(loaded).toEqual(["clusters"]));
  preload("kanban");
  await vi.waitFor(() => expect(loaded).toEqual(["clusters", "kanban"]));
  // the page's own chunk is one it cannot draw without; a view fetched ahead is not
  expect(needed).not.toHaveBeenCalled();
  boot.mock.calls[0]![0]();
  expect(needed).toHaveBeenCalledTimes(1);
});
