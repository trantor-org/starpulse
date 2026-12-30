// @vitest-environment jsdom
import { type ComponentProps, createElement, Suspense } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { warmMarkdown } from "./features/kanban/Markdown";
import { Kanban, prefetchViews } from "./lazyViews";

vi.mock("./templates/kanban/Kanban", () => ({ Kanban: () => "the cards" }));
vi.mock("./features/dags/Dags", () => ({}));
vi.mock("./features/clusters/Clusters", () => ({}));
vi.mock("./AdminPage", () => ({}));
vi.mock("./features/kanban/Markdown", () => ({ warmMarkdown: vi.fn() }));
vi.mock("./features/kanban/TaskView", () => ({ TaskView: () => null }));

afterEach(() => vi.restoreAllMocks());

it("lays the badge glyphs out off screen once the views prefetch, then removes the probe", async () => {
  vi.stubGlobal("requestIdleCallback", (go: () => void) => (go(), 1));
  const laidOut: string[] = [];
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    laidOut.push(this.textContent ?? "");
    return new DOMRect();
  });
  prefetchViews();
  expect(laidOut.some((t) => t.includes("⌁") && t.includes("⧗") && t.includes("⛓"))).toBe(true);
  expect(document.body.children).toHaveLength(0);
  await vi.dynamicImportSettled(); // a late warm-up would count against the next test
});

it("warms the Markdown parser once the views prefetch, so the first task open does not compile it", async () => {
  vi.stubGlobal("requestIdleCallback", (go: () => void) => (go(), 1));
  prefetchViews();
  await vi.waitFor(() => expect(warmMarkdown).toHaveBeenCalledTimes(1));
});

it("draws the Kanban in the commit that asks for it when its code is in, with no fallback React would hold", async () => {
  vi.stubGlobal("requestIdleCallback", (go: () => void) => (go(), 1));
  prefetchViews();
  await vi.dynamicImportSettled();
  const host = document.createElement("div"),
    root = createRoot(host);

  flushSync(() =>
    root.render(
      createElement(Suspense, { fallback: "waiting" }, createElement(Kanban, {} as ComponentProps<typeof Kanban>)),
    ),
  );

  expect(host.textContent).toBe("the cards");
  root.unmount();
});
