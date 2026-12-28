// @vitest-environment jsdom
import { act, type ComponentProps, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { Clusters, prefetchViews } from "./lazyViews";

const needed = vi.hoisted(() => vi.fn((chunk: Promise<unknown>) => chunk));
vi.mock("./shared/needed", () => ({ needed }));
vi.mock("./templates/kanban/Kanban", () => ({ Kanban: () => null }));
vi.mock("./features/dags/Dags", () => ({}));
vi.mock("./features/clusters/Clusters", () => ({ Clusters: () => null }));
vi.mock("./AdminPage", () => ({}));

it("needs the chunk of a view it is showing, so its failure reloads, and not of one only prefetched", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("requestIdleCallback", (go: () => void) => (go(), 1));

  prefetchViews();
  await vi.dynamicImportSettled();
  expect(needed).not.toHaveBeenCalled();

  const root = createRoot(document.createElement("div"));
  await act(async () =>
    root.render(
      <Suspense>
        <Clusters {...({} as ComponentProps<typeof Clusters>)} />
      </Suspense>,
    ),
  );

  expect(needed).toHaveBeenCalledTimes(1);
});
