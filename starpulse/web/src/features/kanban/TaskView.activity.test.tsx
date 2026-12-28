// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { props, record, task, noRelations } from "../../tests/taskViewFixtures";
import { mount } from "../../tests/mount";
import { spelled } from "../../tests/spelled";

describe("the task view's Activity and Comments sections", () => {
  const taskView = (over: Partial<Parameters<typeof TaskView>[0]> = {}) => mount(<TaskView {...props(over)} />).host;
  const answering = (comments: { created: string; author: string; text: string }[]) =>
    vi.fn<typeof fetch>(async (url) => {
      if (String(url).startsWith("/api/v1/taskRelations?")) return Response.json(noRelations());
      const rows = comments.map((c, i) => ({
        n: i + 1,
        at: new Date(c.created).toISOString(),
        actor: c.author,
        text: c.text,
      }));
      return new Response(JSON.stringify(spelled({ comments: rows, nextPageToken: "", totalSize: rows.length })));
    });
  /** The view once its comments read has answered `comments`. */
  const commented = async (
    comments: Parameters<typeof answering>[0],
    over: Partial<Parameters<typeof TaskView>[0]> = {},
  ) => {
    vi.stubGlobal("fetch", answering(comments));
    let host!: HTMLElement;
    await act(async () => {
      host = taskView(over);
    });
    return host;
  };
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  const q = <T extends Element>(host: ParentNode, selector: string) => host.querySelector<T>(selector);
  const typeInto = (field: HTMLTextAreaElement, value: string) => {
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set?.call(field, value);
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
  };
  const checked = Date.parse("2026-10-26T10:28") / 1000;
  const machines = [
    {
      machine: "deliver",
      state: "pr_opened",
      at: checked + 60,
      trail: [
        { event: "AC_CHECKPOINTED", state: "start", at: checked },
        { event: "PR_OPENED", state: "pr_opened", at: checked + 60 },
      ],
    },
    {
      machine: "harness",
      state: "active",
      at: checked + 1,
      trail: [{ event: "TOOL_USED", state: "active", at: checked + 1 }],
    },
  ];
  const evidence = {
    created: "2026-10-26 10:28",
    author: "agent",
    text: "Verified AC #1: `vitest` failed, then passed",
  };

  it("activity draws checkpoint evidence flat and each machine's steps in its own collapsed group, with no checkbox, button or select inside it", async () => {
    const host = await commented([evidence], { task: { ...task, machines } });
    const activity = q<HTMLElement>(host, "#activity")!;
    const flat = [...activity.querySelectorAll<HTMLElement>(":scope > .acts2 > .ev")];
    const groups = [...activity.querySelectorAll<HTMLDetailsElement>("details.mgroup")];

    expect(flat.map((row) => row.dataset.kind)).toEqual(["checkpoint"]);
    expect(flat[0].querySelector(".tag")?.textContent).toBe("AC #1");
    expect(flat[0].querySelector(".bd code")?.textContent).toBe("vitest");
    expect(
      groups.map((g) => [
        g.open,
        g.querySelector("summary .who")?.textContent,
        g.querySelector("summary .n")?.textContent,
        g.querySelector("summary .st")?.textContent,
      ]),
    ).toEqual([[false, "deliver", "1", "pr opened"]]);
    expect(groups[0].querySelector(".ev")?.textContent).toContain("PR_OPENED");
    expect(activity.textContent).not.toContain("TOOL_USED");
    expect(activity.querySelectorAll("input, button, select")).toHaveLength(0);
  });

  it("clicking a machine group's summary expands it", () => {
    const host = taskView({ task: { ...task, machines } });
    const group = q<HTMLDetailsElement>(host, "#activity details.mgroup")!;

    act(() => group.querySelector<HTMLElement>("summary")!.click());

    expect(group.open).toBe(true);
  });

  it("activity folds a checkpoint's command output under its one-line evidence", async () => {
    const run = { ...evidence, text: "Verified AC #1: `vitest` exited 0\n\n```\nTests  3 passed\n```" };
    const host = await commented([run]);
    const row = q<HTMLElement>(host, "#activity .ev")!;

    expect(row.querySelector(".bd")?.textContent).toBe("vitest exited 0");
    expect(row.querySelector("details:not([open]) pre")?.textContent).toBe("Tests  3 passed");
  });

  it("a checkpoint's AC tag scrolls to its criterion and flashes it", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    const host = await commented([evidence]);

    act(() => {
      q<HTMLAnchorElement>(host, "#activity .tag")!.click();
    });

    const criterion = q<HTMLElement>(host, "#ac1")!;
    expect(scroll.mock.contexts[0]).toBe(criterion);
    expect(criterion.classList).toContain("flash");
  });

  it("requests the task's comments without waiting for the task, and draws them", async () => {
    const fetcher = answering([{ ...evidence, text: "looks good" }]);
    vi.stubGlobal("fetch", fetcher);
    let host!: HTMLElement;
    await act(async () => {
      host = taskView({ record: null });
    });

    const asked = fetcher.mock.calls.map(([url]) => String(url)).filter((url) => url.startsWith("/api/v1/tasks"));
    expect(asked).toEqual([`/api/v1/tasks/${task.id}/comments?pageSize=250`]);
    expect(q<HTMLElement>(host, "#comments")?.textContent).toContain("looks good");
  });

  it("says a failed comments read could not be read, and its Retry draws them", async () => {
    const read = answering([{ ...evidence, text: "looks good" }]);
    let up = false;
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async (url) => (up ? read(url) : new Response("{}", { status: 503 }))),
    );
    let host!: HTMLElement;
    await act(async () => {
      host = taskView();
    });

    expect(q<HTMLElement>(host, "[role=alert]")?.textContent).toContain("The full record could not be read.");
    expect(q<HTMLElement>(host, "#activity")?.textContent).not.toContain("No activity yet");

    up = true;
    await act(async () => {
      q<HTMLButtonElement>(host, "[role=alert] button")!.click();
    });

    expect(q<HTMLElement>(host, "[role=alert]")).toBeNull();
    expect(q<HTMLElement>(host, "#comments")?.textContent).toContain("looks good");
  });

  it("links the session a comment's Session Link line names", async () => {
    const url = "https://claude.ai/code/session_2";
    const host = await commented([{ ...evidence, text: `**Session Link:** ${url}` }], {
      record,
      task: { ...task, lane: "in_progress" },
    });

    expect(q<HTMLAnchorElement>(host, ".session a")?.href).toBe(url);
  });

  it("comment posts an edit carrying the comment, writes no field and draws the comment", async () => {
    const posted: Parameters<typeof answering>[0] = [];
    const fetcher = vi.fn<typeof fetch>(async (url, init) => {
      if (!init?.method)
        return String(url).includes("/comments?") ? answering(posted)(url) : new Response("{}", { status: 404 });
      posted.push({ ...evidence, text: "ship it" });
      return new Response(JSON.stringify(spelled({ task: "TASK-9" })));
    });
    vi.stubGlobal("fetch", fetcher);
    const host = taskView();
    typeInto(q<HTMLTextAreaElement>(host, "#comments textarea")!, "ship it");

    await act(async () => {
      q<HTMLButtonElement>(host, "#comments .compose button")!.click();
    });

    const [url, init] = fetcher.mock.calls.find(([, sent]) => sent?.method)!;
    expect(url).toBe(`/api/v1/tasks/${task.id}`);
    expect(JSON.parse(String(init?.body))).toEqual({ comment: "ship it", actor: "operator" });
    expect(q<HTMLElement>(host, "#comments .acts2")?.textContent).toContain("ship it");
  });

  it("comment draws the task's comments under Comments, never under Activity, and checkpoint evidence never under Comments", async () => {
    const host = await commented([evidence, { created: "2026-10-26 10:00", author: "Adin", text: "looks good" }]);

    expect(q<HTMLElement>(host, "#comments")?.textContent).toContain("looks good");
    expect(q<HTMLElement>(host, "#comments")?.textContent).not.toContain("failed, then passed");
    expect(q<HTMLElement>(host, "#activity")?.textContent).not.toContain("looks good");
  });
});
