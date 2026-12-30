// The views the Board does not draw first, each loaded the first time it is shown. The entry chunk then evaluates only what the
// Board draws; `prefetchViews` fetches the rest once the Board is on screen, so the first switch to a view finds it loaded.
import { type ComponentProps, createElement, lazy, useEffect, useState } from "react";
import { kanbanView, loadKanban } from "./kanbanView";
import { needed } from "./shared/needed";

const load = {
  kanban: loadKanban,
  dags: () => import("./features/dags/Dags"),
  clusters: () => import("./features/clusters/Clusters"),
  admin: () => import("./AdminPage"),
};

/** The Kanban, drawn in the commit that asks for it when its code is in (`kanbanView.ts`), else once it arrives. */
export function Kanban(props: ComponentProps<NonNullable<ReturnType<typeof kanbanView>>>) {
  const [View, setView] = useState(() => kanbanView());
  useEffect(() => {
    if (!View) void needed(load.kanban()).then((loaded) => setView(() => loaded));
  }, [View]);
  return View ? createElement(View, props) : null;
}
export const Dags = lazy(async () => ({ default: (await needed(load.dags())).Dags }));
export const Clusters = lazy(async () => ({ default: (await needed(load.clusters())).Clusters }));
export const AdminPage = lazy(async () => ({ default: (await needed(load.admin())).AdminPage }));

/** Starts loading every view not loaded yet, when the browser has nothing else to do. Returns the cancel. */
export function prefetchViews(): () => void {
  const go = () => {
    Object.values(load).forEach((l) => void l());
    warmBadgeGlyphs();
    void import("./features/kanban/taskDialog").then((m) => m.warmTaskDialog());
  };
  if (typeof requestIdleCallback === "function") {
    const id = requestIdleCallback(go, { timeout: 2000 });
    return () => cancelIdleCallback(id);
  }
  const id = setTimeout(go, 200);
  return () => clearTimeout(id);
}

/** The Kanban badges (⌁ ⧗ ⛓) are in none of the bundled fonts, and the first text to use one pays the system's fallback-font lookup. Lay them out once here, off screen, so the Kanban first open does not. */
function warmBadgeGlyphs(): void {
  const probe = document.createElement("div");
  probe.setAttribute("aria-hidden", "true");
  probe.style.cssText = "position:fixed;left:-9999px;visibility:hidden;pointer-events:none";
  probe.innerHTML = "<span>⌁ ⧗ ⛓</span><span style=\"font-family:'JetBrains Mono',monospace\">⌁ ⧗ ⛓</span>";
  document.body.append(probe);
  probe.getBoundingClientRect();
  probe.remove();
}
