// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import type { TaskWhole } from "./taskViewModel";
import { props, record } from "../../tests/taskViewFixtures";
import { mountAsync, type Mounted } from "../../tests/mount";
import { spelled } from "../../tests/spelled";

const bodies: Record<string, string> = {
  "doc-993":
    "# Task dialog redesign\n\n## Decisions\n\nD9 opens **docs** via `Md`.\n\n```mermaid\nflowchart LR\n  A --> B\n```",
  "doc-12": "## Notes\n\nPlain notes.",
};
const linked = {
  task: { milestone: "m-89" } as TaskWhole["task"],
  milestone: { title: "Task dialog", description: "## Goal\n\nOne dialog.", specs: ["doc-993 — Task dialog redesign"] },
  docs: [
    { key: "doc-993", title: "Task dialog redesign", type: "specification" },
    { key: "doc-12", title: "Working notes", type: "other" },
  ],
  faults: [],
};
const served: Record<string, unknown> = {
  "/api/v1/docs/doc-993": {
    key: "doc-993",
    title: "Task dialog redesign",
    type: "specification",
    body: bodies["doc-993"],
  },
  "/api/v1/docs/doc-12": { key: "doc-12", title: "Working notes", type: "other", body: bodies["doc-12"] },
};

describe("the task view's Docs", () => {
  let shown: Mounted;
  const view = async (over: Partial<Parameters<typeof TaskView>[0]> = {}) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url in served
          ? new Response(JSON.stringify(spelled(served[url])), { status: 200 })
          : new Response("{}", { status: 404 }),
      ),
    );
    shown = await mountAsync(
      <TaskView
        {...props({
          record: {
            ...record,
            documentation: ["docs/specs/doc-993 - Task dialog redesign.md", "docs/doc-12 - Working notes.md"],
          },
          linked,
          ...over,
        })}
      />,
    );
    return shown.host;
  };
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  const rows = (host: HTMLElement) => [...host.querySelectorAll<HTMLAnchorElement>(".tvrail .doc")];
  const press = async (el: Element) => {
    await act(async () => {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
  };

  it("drops the old milestone's rows when the milestone is cleared on a task that links no docs", async () => {
    const host = await view({ record: { ...record, documentation: [] } });
    expect(rows(host).map((r) => r.querySelector(".kd")?.textContent)).toEqual(["Milestone", "Spec"]);

    await act(async () =>
      shown.root.render(<TaskView {...props({ record: { ...record, milestone: "", documentation: [] }, linked })} />),
    );

    expect(rows(host)).toEqual([]);
  });

  it("draws no title or spec read for another milestone, as when the re-read after changing it failed", async () => {
    const host = await view({ record: { ...record, milestone: "m-90", documentation: [] } });
    expect(rows(host).map((r) => r.querySelector(".tt")?.textContent)).toEqual(["m-90"]);
  });

  it("lists the milestone, its spec and the linked doc from the record's read, sending no request", async () => {
    const host = await view();
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => /^\/api\/v1\/(docs|milestones)/.test(String(url)))).toEqual(
      [],
    );
    expect(rows(host).map((r) => [r.querySelector(".kd")?.textContent, r.querySelector(".tt")?.textContent])).toEqual([
      ["Milestone", "m-89Task dialog"],
      ["Spec", "doc-993Task dialog redesign"],
      ["Doc", "doc-12Working notes"],
    ]);
  });

  it("opens a spec in the dialog with its mermaid fence as a code block, and Back to task restores the task", async () => {
    const host = await view();
    await press(rows(host)[1]!);

    expect(host.querySelector(".docbar button")?.textContent).toContain("Back to task");
    expect(host.querySelector(".doctitle")?.textContent).toBe("Task dialog redesign");
    expect(host.querySelector(".tvleft h4")?.textContent).toBe("Decisions");
    expect(host.querySelector(".tvleft")?.textContent).not.toContain("# Task dialog redesign"); // the title bar already names it
    expect(host.querySelector(".tvleft strong")?.textContent).toBe("docs");
    expect(host.querySelector(".tvleft code")?.textContent).toBe("Md");
    expect(host.querySelector(".tvleft figure.fence .lang")?.textContent).toBe("mermaid");
    expect(host.querySelector(".tvleft figure.fence pre")?.textContent).toContain("flowchart LR\n  A --> B");
    expect(host.querySelector(".tvleft svg")).toBeNull();
    expect(rows(host)[1]!.getAttribute("aria-current")).toBe("true");

    await press(host.querySelector(".docbar button")!);
    expect(host.querySelector(".docbar")).toBeNull();
    expect(host.querySelector(".tvleft")?.textContent).toContain("Description");
  });

  it("reads the milestone's own description, and a linked doc's own body", async () => {
    const host = await view();
    await press(rows(host)[0]!);
    expect(host.querySelector(".tvleft h4")?.textContent).toBe("Goal");
    await press(host.querySelector(".docbar button")!);
    await press(rows(host)[2]!);
    expect(host.querySelector(".tvleft h4")?.textContent).toBe("Notes");
  });

  it("shows no Docs row for a task with no milestone and no linked doc", async () => {
    const host = await view({ record: { ...record, milestone: "", documentation: [] } });
    expect(rows(host)).toEqual([]);
    expect(host.textContent).not.toContain("Docs");
  });

  it("keeps a linked file the board does not serve as a row that does not open", async () => {
    const host = await view({ record: { ...record, milestone: "", documentation: ["docs/doc-404 - Gone.md"] } });
    const [row] = rows(host);
    expect(row?.textContent).toBe("Docdoc-404Gone");
    expect(row?.getAttribute("href")).toBeNull();
  });
});
