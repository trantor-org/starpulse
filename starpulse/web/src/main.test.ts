import { expect, it, vi } from "vitest";
import type { ViewName } from "./shared/nav";

const loaded: string[] = [];
const boot = vi.fn<(mount: () => void, preload: (view: ViewName) => void) => void>();
vi.mock("./boot", () => ({ boot }));
vi.mock("./render/fonts", () => ({ loadFonts: vi.fn() }));
vi.mock("./features/clusters/Clusters", () => (loaded.push("clusters"), {}));
vi.mock("./templates/kanban/Kanban", () => (loaded.push("kanban"), {}));

it("fetches the chunk of the view the page opens on beside the page's, so it does not wait for the page to mount", async () => {
  await import("./main");
  const preload = boot.mock.calls[0]![1];

  preload("clusters");
  await vi.waitFor(() => expect(loaded).toEqual(["clusters"]));
  preload("kanban");
  await vi.waitFor(() => expect(loaded).toEqual(["clusters", "kanban"]));
});
