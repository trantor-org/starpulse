// @vitest-environment jsdom
// @ts-expect-error Vitest runs this test in Node; production source stays browser-only.
import { readFileSync } from "node:fs";
// @ts-expect-error Same Node-only import: jsdom swaps the global URL for one readFileSync refuses.
import { URL as NodeURL } from "node:url";
import { act, Profiler } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { KanbanTask } from "./kanbanModel";
import type { Pull } from "../../api";
import { TaskView } from "./TaskView";
import { sessionNickname } from "./nickname";
import { board, detailOf, props, record, task } from "../../tests/taskViewFixtures";
import { closesOnKey, copyToClipboard, menuKey, onScrim, type StartCriterion } from "./taskViewModel";
import { card } from "../../tests/cards";
import { spelled } from "../../tests/spelled";
import { streamedLinks } from "../../api/streamedLinks";

const styles = readFileSync(new NodeURL("../../style.css", import.meta.url), "utf8");

const draw = (over: Partial<Parameters<typeof TaskView>[0]> = {}) =>
  renderToStaticMarkup(<TaskView {...props(over)} />);
const railOf = (html: string) => html.slice(html.indexOf('class="tvcol tvrail"'));
const headings = (html: string) => [...railOf(html).matchAll(/<span class="t">([^<]+)<\/span>/g)].map((m) => m[1]);

const headOf = (html: string) => html.slice(html.indexOf('class="tvhead"'), html.indexOf('class="tvbody"'));
const lanes = (lane: string, over: Partial<KanbanTask> = {}) => ({ task: { ...task, lane, ...over }, lane });

describe("the task view in read mode", () => {
  it("draws the plan, notes and checks the record carries", () => {
    const html = draw();

    expect(html).toContain("<li>Write the test</li>");
    expect(html).toContain("Checked against the live config");
    expect(html).toContain("A Vitest test failed first");
    expect(html).toContain("1/2");
  });

  it("frames the title, locked against input, draws the details as plain text and the long text unframed", () => {
    const html = draw();
    const framed = html.match(/class="fv[ "][^>]*>/g) ?? [];

    expect(framed).toHaveLength(1);
    expect(html.match(/<textarea[^>]*data-field="title"[^>]*>/)![0]).toContain('readOnly=""');
    expect(railOf(html)).not.toMatch(/<(select|textarea)/);
    expect(html).not.toMatch(/<textarea[^>]*data-field="(description|plan|notes)"/);
    expect(html).toMatch(/<input[^>]*disabled=""[^>]*aria-label="Acceptance criteria #1 done"/);
  });

  it("draws Edit and Archive", () => {
    const html = draw({ archive: () => {} });

    expect(html).toContain("Archive…");
    expect(html).toContain("Edit");
  });

  it("falls back to the snapshot's fields until the record arrives", () => {
    const html = draw({ record: null });

    expect(html).toContain('<section class="sec skel" aria-label="Description">');
    expect(html).toContain('<section class="sec skel" aria-label="Implementation plan">');
  });
});

describe("the task view's columns", () => {
  it("come in the document in the order drawn: the rail first once stacked, following the window", () => {
    let narrow = true;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return narrow && query === "(max-width: 1100px)";
      },
      addEventListener: (_: string, f: () => void) => listeners.add(f),
      removeEventListener: (_: string, f: () => void) => listeners.delete(f),
    }));
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.body.appendChild(document.createElement("div")),
      root = createRoot(host);
    const columns = () => [...host.querySelector(".tvbody")!.children];
    try {
      act(() => root.render(<TaskView {...props()} />));
      const [rail, left] = columns();
      expect([rail.className, left.className]).toEqual(["tvcol tvrail", "tvcol tvleft"]);

      narrow = false;
      act(() => listeners.forEach((changed) => changed()));
      expect(columns()).toEqual([left, rail]); // the same two nodes, moved: nothing typed in either is lost
    } finally {
      act(() => root.unmount());
      host.remove();
      vi.unstubAllGlobals();
    }
  });
});

describe("a rail list taller than its cap", () => {
  it("fades its lower edge until it is scrolled to the end", () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (f: FrameRequestCallback) => frames.push(f));
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(100);
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(300);
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.body.appendChild(document.createElement("div")),
      root = createRoot(host);
    const paint = () => frames.splice(0).forEach((f) => f(0));
    try {
      act(() => root.render(<TaskView {...props()} />));
      paint();
      const box = host.querySelector(".box")!;
      expect(box.classList.contains("end")).toBe(false);

      box.scrollTop = 200;
      act(() => void box.dispatchEvent(new Event("scroll")));
      paint();
      expect(box.classList.contains("end")).toBe(true);
    } finally {
      act(() => root.unmount());
      host.remove();
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
    }
  });
});

describe("the task view's header", () => {
  it("draws the id as its copy button, with the title below the row", () => {
    const head = headOf(draw());

    expect(head.indexOf('data-field="title"')).toBeGreaterThan(head.indexOf('aria-label="Close"'));
    expect(head).toMatch(/<button[^>]*class="tid"[^>]*aria-label="Copy TASK-9"[^>]*>TASK-9<\/button>/);
    expect(head).not.toContain("copybtn");
    expect(draw()).not.toContain('class="tvfoot"');
    // a <header> inside the board matches `#kb header`, which would centre the row and set the title in capitals
    expect(draw()).not.toMatch(/<header/);
  });

  it("offers Start session only from Ready while no start is in flight", () => {
    expect(headOf(draw(lanes("ready")))).toContain("▶ Start session");
    for (const lane of ["waiting", "needs_attention", "in_progress", "review", "done"])
      expect(headOf(draw(lanes(lane)))).not.toContain("▶ Start session");
    expect(headOf(draw({ claiming: true }))).not.toContain("▶ Start session");
  });

  it("draws the Move to menu with a row per column the task has a verdict for", () => {
    const rail = railOf(draw());

    expect(rail).toContain('aria-haspopup="menu"');
    expect(rail.match(/role="menuitem"/g)).toHaveLength(2);
    expect(rail).toContain("no review yet");
    expect(rail).toMatch(/class="mvmenu"[^>]*hidden=""/);
  });

  it("marks a lane the operator may override ⚠ with the count of rules the move breaks, and keeps ⊘ for a lane nobody may take", () => {
    const warns = {
      allowed: false,
      reason: "r",
      skill: "",
      actors: {
        operator: {
          allowed: true,
          reason: "",
          skill: "",
          warnings: [
            { reason: "a", skill: "" },
            { reason: "b", skill: "" },
          ],
        },
      },
    };
    const one = {
      ...warns,
      actors: { operator: { ...warns.actors.operator, warnings: [{ reason: "a", skill: "" }] } },
    };
    const rail = railOf(
      draw({
        task: {
          ...task,
          moves: { ready: warns, review: one, done: { allowed: false, reason: "no writer", skill: "" } },
        },
      }),
    );

    expect(rail).toMatch(/class="warn"[^>]*><span class="g">⚠<\/span>[^<]*<span class="n">· breaks 2 rules<\/span>/);
    expect(rail).toContain("· breaks 1 rule<");
    expect(rail).toMatch(/class="guard"[^>]*title="no writer"[^>]*><span class="g">⊘<\/span>/);
  });

  it("moves the task on the menu's Enter and closes the menu on Escape without closing the task", () => {
    expect(menuKey({ open: true, on: 1 }, "Enter", [true, true])).toEqual({
      state: { open: false, on: -1 },
      pick: 1,
      handled: true,
    });
    expect(menuKey({ open: true, on: 0 }, "Escape", [true, true])).toMatchObject({
      pick: null,
      handled: true,
      state: { open: false },
    });
  });

  it("reports whether the clipboard took the text", async () => {
    const writeText = vi.fn(async () => {});

    expect(await copyToClipboard("TASK-9", { writeText })).toBe(true);
    expect(writeText).toHaveBeenCalledWith("TASK-9");
    expect(
      await copyToClipboard("x", {
        writeText: async () => {
          throw new Error("refused");
        },
      }),
    ).toBe(false);
    expect(await copyToClipboard("x", undefined)).toBe(false);
  });

  it("closes on a click outside the dialog or Escape, but not while editing", () => {
    const scrim = {},
      dialog = {};

    expect(onScrim(scrim, scrim)).toBe(true);
    expect(onScrim(dialog, scrim)).toBe(false);
    expect(closesOnKey("Escape", false)).toBe(true);
    expect(closesOnKey("Escape", true)).toBe(false);
    expect(closesOnKey("Enter", false)).toBe(false);
  });
});

describe("the task view's body", () => {
  it("draws a struck criterion with its trailing note as struck text in a resolved row, and an unclosed ~~ as plain", () => {
    const text = "~~**Moved**: the check~~ moved to TASK-9";
    const html = draw({
      record: {
        ...record,
        acceptanceCriteria: [
          { n: 1, text, checked: false },
          { n: 2, text: "plain", checked: false },
        ],
      },
    });
    const [struck, plain] = html.split('<div class="ritem').slice(1);

    expect(struck).toMatch(/^ done"/);
    expect(struck).toContain("<del><strong>Moved</strong>: the check</del>");
    expect(struck).toContain("moved to <a");
    expect(struck).not.toContain("~~");
    expect(plain).not.toMatch(/^ done"/);
    expect(
      draw({ record: { ...record, acceptanceCriteria: [{ n: 1, text: "~~abc", checked: false }] } }),
    ).not.toContain("<del>");
  });

  it("draws two columns: the read view on the left, the fields and live state in the rail", () => {
    const html = draw();
    const left = html.slice(html.indexOf('class="tvcol tvleft"'), html.indexOf('class="tvcol tvrail"'));
    const rail = html.slice(html.indexOf('class="tvcol tvrail"'));

    for (const text of [
      "Description",
      "Acceptance criteria",
      "1/2",
      "Implementation plan",
      "<li>Write the test</li>",
      "Notes",
      "Checked against the live config",
    ])
      expect(left, text).toContain(text);
    expect(rail).toContain("Pull requests");
    expect(left).not.toContain("Pull requests");
  });

  it("draws the description as Markdown paragraphs, headings and code", () => {
    const html = draw({
      record: {
        ...record,
        description: "First para\n\n## Background\n\nSecond para\n\n```yaml\nstart_criteria: []\n```",
      },
    });

    expect(html).toContain("<p>First para</p>");
    expect(html).toContain('<span class="ht">Background</span>');
    expect(html).toContain("<p>Second para</p>");
    expect(html).toContain("<pre>start_criteria: []</pre>");
  });

  it("sizes the dialog and scrolls each column on its own, stacking rail-first below 1100px", () => {
    expect(styles).toMatch(
      /#kbm \.modal\.tv \{[^}]*width: clamp\(860px, 65vw, 1500px\)[^}]*height: min\(84vh, 980px\)/,
    );
    expect(styles).toMatch(/#kbm \.tvbody \{[^}]*grid-template-columns: minmax\(0, 1fr\) clamp\(320px, 31%, 440px\)/);
    // each column scrolls through the page's one scrolling rule (scroll.test.ts); below 1100px the body scrolls instead
    expect(styles).toMatch(/#kbm \.tvcol,[^{}]*\{[^}]*overflow-y: auto/);
    expect(styles).toMatch(/@media \(max-width: 1100px\) \{[^@]*#kbm \.tvbody \.tvcol \{[^}]*overflow: visible/);
    expect(styles).toMatch(/@media \(max-width: 1100px\) \{[^@]*#kbm \.tvbody \{[^}]*flex-direction: column;/);
    // the rail leads the stack because it leads the document, so no rule redraws it out of the order Tab follows
    expect(styles).not.toMatch(/#kbm \.tvrail \{[^}]*[ {;]order:/);
    expect(styles).not.toMatch(/column-reverse/);
  });
});

describe("the task view's right rail", () => {
  const holder = (n: number) => card(`TASK-${100 + n}`, n % 2 ? "waiting" : "ready", { dependencies: ["TASK-9"] });
  const many = [...board, ...Array.from({ length: 8 }, (_, i) => holder(i + 1))];
  const trail = Array.from({ length: 7 }, (_, i) => ({ state: `step_${i}`, event: `event_${i}`, at: 800 + i }));
  const rows = (html: string, section: string) =>
    railOf(html)
      .split("<section")
      .find((x) => x.includes(`<span class="t">${section}</span>`)) ?? "";

  it("draws Status, Pull requests, Dependencies, Docs and Details in that order, each heading with its count", () => {
    const html = draw({ tasks: many });

    expect(headings(html)).toEqual(["Status", "Session", "Pull requests", "Spend", "Dependencies", "Docs", "Details"]);
    expect(rows(html, "Pull requests")).toContain('<span class="n">1</span>');
    expect(rows(html, "Dependencies")).toContain('<span class="n">9</span>');
    expect(rows(html, "Status")).not.toContain('class="n"');
    expect(styles).toMatch(/#kbm \.tvrail \.sec \+ \.sec \{[^}]*border-top: 1px solid/);
    expect(styles).toMatch(/#kbm \.tvrail \.props td:first-child \{[^}]*width: calc\(74px \* var\(--fs\)\)/);
    expect(styles).toMatch(/#kbm \.tv \.sh \{[^}]*text-transform: uppercase/);
  });

  it("draws the lane and the time in it under Status, and leaves the time out when the board gave none", () => {
    expect(rows(draw(), "Status")).toMatch(
      /<button[^>]*data-lane="ready" data-role="ready"[^>]*><i><\/i>Ready<\/button>.*<\/div><span class="k">for 5m<\/span>/,
    );
    expect(rows(draw({ task: { ...task, entered: 0 } }), "Status")).not.toContain("for ");
  });

  describe("Session", () => {
    const link = "https://claude.ai/code/session_abc";
    const working = {
      ...task,
      lane: "in_progress",
      phase: { phase: "review_fix", entered: 900, at: 1000, track: [] },
    };
    const session = (over: Partial<Parameters<typeof TaskView>[0]> = {}) =>
      rows(draw({ record: { ...record, session: link }, ...over }), "Session");

    it("links the claiming session in a new tab, with the task's phase and its age under it", () => {
      const html = session({ task: working, lane: "In progress" });

      expect(html).toContain(
        `<a href="${link}" target="_blank" rel="noopener" class="big"><span class="p"></span>Open the claiming session ↗</a>`,
      );
      expect(html).toContain('<div class="k">review fix · 2m ago</div>');
      expect(html).not.toContain("No session");
    });

    it("names a session holder by its nickname under Assignee, not its raw UUID or URL", () => {
      const uuid = "1491aced-f6da-42b1-9303-9c19adfcc87d";
      const byUuid = session({ task: { ...working, assignee: uuid }, lane: "In progress" });
      const byUrl = session({ task: { ...working, assignee: link }, lane: "In progress" });

      expect(byUuid).toContain(`<dt>Assignee</dt><dd>${sessionNickname(uuid)}</dd>`);
      expect(byUrl).toContain(`<dt>Assignee</dt><dd>${sessionNickname(link)}</dd>`);
    });

    it("links the session alone when the task is in no phase", () => {
      const html = session({ task: { ...working, phase: null }, lane: "In progress" });

      expect(html).toContain("Open the claiming session ↗");
      expect(html).not.toContain('class="k"');
    });

    it("says no session holds the task, pointing a startable task to Start session and an In progress one to being worked by hand", () => {
      const none = (over: Partial<KanbanTask>, lane: string) =>
        rows(draw({ record: { ...record, session: "" }, ...lanes(lane, over) }), "Session");

      expect(none({}, "ready")).toContain("No session holds this task. ▶ Start session opens one.");
      expect(none({}, "review")).toContain("No session holds this task</");
      expect(none({}, "in_progress")).toContain("No session has claimed it: worked by hand");
      expect(none({}, "ready")).not.toContain("Open the claiming session");
    });

    it("ignores the link a task no session holds keeps from an earlier one, and a record that is not read yet", () => {
      expect(session({ ...lanes("ready") })).toContain("No session holds this task. ▶ Start session");
      for (const lane of ["waiting", "needs_attention"])
        expect(session({ ...lanes(lane) })).toContain("No session holds this task</");
      expect(rows(draw({ record: null, task: working }), "Session")).toContain("worked by hand");
    });
  });

  it("draws each pull request as a link with its checks, or merged, and no thread text", () => {
    const prs = [
      { ...task.prs[0], threads: 2 },
      { ...task.prs[0], number: 13, url: "http://pr/13", merged: true, checks: "pass" as const },
    ];
    const html = rows(draw({ task: { ...task, prs } }), "Pull requests");

    expect(html).toContain('<a href="http://pr/12" target="_blank" rel="noopener">o/r#12 ↗</a>');
    expect(html).toContain("checks pass");
    expect(html).not.toContain("open thread");
    expect(html).not.toContain("behind main");
    expect(html).toMatch(
      /<a href="http:\/\/pr\/13"[^>]*>o\/r#13 ↗<\/a><span class="chk merged"><i><\/i>merged<\/span>/,
    );
    expect(html).not.toContain("no open threads");
    expect(rows(draw({ task: { ...task, prs: [] } }), "Pull requests")).toContain("None yet");
  });

  it("lists what the task depends on and what it holds, each row its id, title and lane", () => {
    const html = rows(draw({ tasks: many }), "Dependencies");

    expect(html.indexOf("Depends on")).toBeLessThan(html.indexOf("Holds"));
    expect(html).toMatch(
      /<button class="dep"><span class="id">TASK-1<\/span><span class="tt">title TASK-1<\/span><span class="tvlane" data-lane="done" data-role="done"><i><\/i>Done<\/span><\/button>/,
    );
    expect(html).toContain("TASK-101");
  });

  describe("a dependency the snapshot leaves out", () => {
    const FAILED = { title: "An unread task", status: "done" };

    const mounted = async (answer: object | null) => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => {
          if (answer instanceof Error) throw answer;
          const named = answer && { key: "TASK-404", labels: [], state: (answer as { status: string }).status };
          const body = { nextPageToken: "", tasks: named ? [{ ...answer, ...named }] : [] };
          return Response.json(spelled(body), { status: answer === FAILED ? 500 : 200 });
        }),
      );
      const open = vi.fn();
      const host = document.body.appendChild(document.createElement("div"));
      const root = createRoot(host);
      await act(async () => {
        root.render(<TaskView {...props({ task: { ...task, dependencies: ["TASK-404"] }, open })} />);
        await new Promise((done) => setTimeout(done));
      });
      const dep = host.querySelector<HTMLElement>(".dep");
      const seen = { className: dep?.className, text: dep?.textContent };
      dep?.click();
      act(() => root.unmount());
      host.remove();
      vi.unstubAllGlobals();
      return { ...seen, open };
    };

    it("draws its title and Done lane once its record is read, and opens it", async () => {
      const { className, text, open } = await mounted({ title: "An older task", status: "done" });
      expect(className).toBe("dep");
      expect(text).toContain("An older task");
      expect(text).toContain("Done");
      expect(open).toHaveBeenCalledWith("TASK-404");
    });

    it("is not on the board when the board has no record of it", async () => {
      const { className, text, open } = await mounted(null);
      expect(className).toBe("dep off");
      expect(text).toContain("not on the board");
      expect(open).not.toHaveBeenCalled();
    });

    it.each([
      ["an error answer", FAILED],
      ["a rejected request", new TypeError("network")],
    ])("could not be read, never not on the board, when its lookup gets %s", async (_name, answer) => {
      const { className, text } = await mounted(answer);
      expect(className).toBe("dep off");
      expect(text).toContain("could not be read");
      expect(text).not.toContain("not on the board");
    });

    it("draws an archived task's title with an Archived label, and opens nothing", async () => {
      const { className, text, open } = await mounted({ title: "A dropped task", status: "archived" });
      expect(className).toBe("dep off");
      expect(text).toContain("A dropped task");
      expect(text).toContain("Archived");
      expect(text).not.toContain("not on the board");
      expect(open).not.toHaveBeenCalled();
    });

    it("is not on the board once a later lookup answers, after one that failed", async () => {
      let answered = false;
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => {
          if (!answered) throw new TypeError("network");
          return Response.json(spelled({ nextPageToken: "", tasks: [] }));
        }),
      );
      const host = document.body.appendChild(document.createElement("div"));
      const root = createRoot(host);
      const show = async (reading: boolean) => {
        await act(async () => {
          root.render(<TaskView {...props({ task: { ...task, dependencies: ["TASK-404"] }, reading })} />);
          await new Promise((done) => setTimeout(done));
        });
        return host.querySelector(".dep")?.textContent;
      };

      expect(await show(false)).toContain("could not be read");
      answered = true;
      await show(true);
      expect(await show(false)).toContain("not on the board");

      act(() => root.unmount());
      host.remove();
      vi.unstubAllGlobals();
    });

    it("claims nothing while its record is being read", () => {
      expect(rows(draw({ task: { ...task, dependencies: ["TASK-404"] } }), "Dependencies")).not.toContain(
        "not on the board",
      );
    });
  });

  it("leaves out Depends on when the task has none, and the whole section when it holds nothing either", () => {
    const free = { ...task, dependencies: [] };
    const html = rows(draw({ task: free, tasks: many }), "Dependencies");

    expect(html).not.toContain("Depends on");
    expect(html).not.toContain("—");
    expect(html).toContain("Holds");
    expect(headings(draw({ task: free }))).not.toContain("Dependencies");
  });

  it("caps Holds at six rows and counts the rest", () => {
    const html = rows(draw({ tasks: many }), "Dependencies");

    expect(html.match(/<button class="dep">/g)).toHaveLength(7);
    for (const n of [101, 106]) expect(html).toContain(`TASK-${n}`);
    for (const n of [107, 108]) expect(html).not.toContain(`TASK-${n}`);
    expect(html).toContain("+2 more");
    expect(rows(draw({ tasks: many.slice(0, 5) }), "Dependencies")).not.toContain("more");
  });

  describe("when no card carries a link", () => {
    const RELATIONS = `/api/v1/taskRelations?pageSize=1000&filter=${encodeURIComponent('taskId="TASK-9" OR relatedTaskId="TASK-9"')}`;
    const free = { ...task, dependencies: [] };
    const cards = [card("TASK-1", "done"), free, ...[101, 102, 103].map((n) => card(`TASK-${n}`, "waiting"))];
    const wait = (taskKey: string, over: object = {}) => ({
      type: "WAITS_ON",
      taskKey,
      relatedTaskKey: "TASK-9",
      criterion: null,
      source: null,
      done: false,
      ...over,
    });
    const own = (relatedTaskKey: string, over: object = {}) => wait("TASK-9", { relatedTaskKey, ...over });
    const held = [
      own("TASK-101", { type: "FOLLOWS", done: null }),
      own("TASK-1"),
      own("TASK-103", { source: { producer: "incident", key: "x" } }),
      wait("TASK-101", { done: true }),
      wait("TASK-102", { criterion: 2 }),
      wait("TASK-103", { type: "FOLLOWS", done: null }),
    ];
    const detail = detailOf(record);
    let calls: string[], refused: boolean, relations: object[], listed: object[];
    let host: HTMLElement, root: ReturnType<typeof createRoot>;

    beforeEach(() => {
      (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
      [calls, refused, relations, listed] = [[], false, held, []];
      vi.stubGlobal(
        "fetch",
        vi.fn(async (url: string) => {
          if (url.includes("/comments?")) return Response.json({ comments: [], nextPageToken: "" });
          calls.push(url);
          if (url.startsWith("/api/v1/tasks?"))
            return Response.json(spelled({ tasks: listed, nextPageToken: "", position: 1 }));
          return refused
            ? new Response("{}", { status: 503 })
            : Response.json({ taskRelations: relations, nextPageToken: "", position: 1 });
        }),
      );
      host = document.body.appendChild(document.createElement("div"));
      root = createRoot(host);
    });
    afterEach(() => {
      act(() => root.unmount());
      host.remove();
      vi.unstubAllGlobals();
      streamedLinks.clear();
    });

    const show = async (over: Partial<Parameters<typeof TaskView>[0]> = {}) => {
      await act(async () => {
        root.render(<TaskView {...props({ task: free, tasks: cards, detail, ...over })} />);
        await new Promise((done) => setTimeout(done));
      });
      await act(async () => {
        await new Promise((done) => setTimeout(done));
      });
    };
    const group = (name: string) => {
      const label = [...host.querySelectorAll(".deps .lb")].find((l) => l.textContent === name);
      return [...(label?.nextElementSibling?.querySelectorAll(".id") ?? [])].map((id) => id.textContent);
    };

    it("lists what it depends on and what it holds from its relations, in one read", async () => {
      await show();

      expect(group("Depends on")).toEqual(["TASK-1"]);
      expect(host.querySelector(".deps")!.textContent).toContain("incident.x");
      expect(group("Holds")).toEqual(["TASK-101"]);
      expect(calls).toEqual([RELATIONS]);
    });

    it("draws the task it follows from its relations, above what it holds, and no group when it follows none", async () => {
      await show();
      const drawn = host.querySelector(".deps")!.textContent!;
      const follows = group("Follows");

      relations = held.slice(1);
      await act(async () => {
        streamedLinks.clear();
        await new Promise((done) => setTimeout(done));
      });

      expect([follows, group("Follows")]).toEqual([["TASK-101"], []]);
      expect(drawn.indexOf("Follows")).toBeLessThan(drawn.indexOf("Holds"));
    });

    it("draws the title and lane of an open link, finished ones and an incident wait no card holds, from one list read", async () => {
      relations = [
        own("TASK-501", { criterion: 2 }),
        own("TASK-502", { done: true }),
        own("TASK-503", { source: { producer: "incident", key: "y" } }),
        own("TASK-504", { source: { producer: "incident", key: "z" }, done: true }),
      ];
      listed = [
        { key: "TASK-501", title: "Still open", state: "archived", labels: [] },
        { key: "TASK-502", title: "Long done", state: "done", labels: ["incident"] },
        { key: "TASK-503", title: "Unwedge CI", state: "done", labels: [] },
        { key: "TASK-504", title: "Unwedged", state: "done", labels: [] },
      ];
      await show();

      const drawn = [...host.querySelectorAll(".deps .dep")].map((dep) => dep.textContent);
      expect(drawn).toEqual([
        "TASK-503⚡ Unwedge CIDone",
        "TASK-501#2Still openArchived",
        "TASK-502Long doneDone",
        "TASK-504⚡ UnwedgedDone",
      ]);
      const ids = ["TASK-503", "TASK-501", "TASK-502", "TASK-504"].map((key) => `id = "${key}"`).join(" OR ");
      expect(calls).toHaveLength(2);
      expect(new URL(calls[1]!, "http://board").searchParams.get("filter")).toBe(ids);
    });

    it("takes what it holds from the relations, not from a listed card's link, once they answer", async () => {
      await show({ tasks: [...cards, card("TASK-104", "waiting", { dependencies: ["TASK-9"] })] });

      expect(group("Holds")).toEqual(["TASK-101"]);
    });

    it("reads what it holds only once its own read has answered, so the two never race", async () => {
      await show({ reading: true, detail: null });
      const before = [...calls];
      await show({ reading: false });

      expect([before, calls]).toEqual([[], [RELATIONS]]);
    });

    it("draws a link the change stream's card changed since", async () => {
      await show();

      await act(async () => {
        streamedLinks.mark("TASK-101", { dependencies: [] });
        streamedLinks.mark("TASK-102", { dependencies: ["TASK-9"] });
        streamedLinks.mark("TASK-9", { dependencies: ["TASK-103"] });
      });

      expect(group("Holds")).toEqual(["TASK-102"]);
      expect(group("Depends on")).toEqual(["TASK-103"]);
      expect(host.querySelector(".deps")!.textContent).not.toContain("incident.x");
    });

    it("reads them again when the change stream sends its card, which is how it learns what the task follows", async () => {
      await show();

      relations = held.slice(1);
      await act(async () => {
        streamedLinks.mark("TASK-102", { dependencies: [] });
        await new Promise((done) => setTimeout(done));
      });
      const afterAnother = group("Follows");
      await act(async () => {
        streamedLinks.mark("TASK-9", { dependencies: ["TASK-1"] });
        await new Promise((done) => setTimeout(done));
      });

      expect([afterAnother, group("Follows")]).toEqual([["TASK-101"], []]);
    });

    it("says it could not be read when the relations are refused, and reads them again on Retry", async () => {
      refused = true;
      // a Holds row the cards draw says nothing of the finished links they leave out
      await show({ tasks: [...cards, card("TASK-104", "waiting", { dependencies: ["TASK-9"] })] });
      expect(group("Holds")).toEqual(["TASK-104"]);
      expect(host.textContent).toContain("The full record could not be read.");

      refused = false;
      await act(async () => {
        [...host.querySelectorAll<HTMLButtonElement>(".editrefusal button")].at(-1)!.click();
        await new Promise((done) => setTimeout(done));
      });

      expect(group("Holds")).toEqual(["TASK-101"]);
      expect(host.textContent).not.toContain("could not be read");
    });

    it("keeps the rows an earlier read drew when a later one is refused, and says it could not be read", async () => {
      await show();

      refused = true;
      await act(async () => {
        streamedLinks.clear();
        await new Promise((done) => setTimeout(done));
      });

      expect([group("Depends on"), group("Holds")]).toEqual([["TASK-1"], ["TASK-101"]]);
      expect(host.querySelector(".editrefusal")?.textContent).toBe("The full record could not be read. Retry");
    });

    it("names only what is still unknown as unread once the change stream has carried its own links", async () => {
      refused = true;
      streamedLinks.mark("TASK-9", { dependencies: ["TASK-1"] });
      await show();
      expect(host.textContent).toContain("What this task holds could not be read.");

      await show({ tasks: [...cards, card("TASK-104", "waiting", { dependencies: ["TASK-9"] })] });
      expect(group("Holds")).toEqual(["TASK-104"]);
      expect(host.textContent).toContain("What this task follows could not be read.");
      expect(host.textContent).not.toContain("What this task holds");
    });

    it("reads them again once the page reads its cards again", async () => {
      await show();

      relations = [wait("TASK-102")];
      await act(async () => {
        streamedLinks.clear();
        await new Promise((done) => setTimeout(done));
      });

      expect(group("Holds")).toEqual(["TASK-102"]);
    });
  });

  it("opens that task's modal when a dependency row is clicked", () => {
    const open = vi.fn();
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    act(() => root.render(<TaskView {...props({ tasks: many, open })} />));

    const buttons = [...host.querySelectorAll<HTMLButtonElement>(".tvrail button.dep")];
    act(() => buttons.find((b) => b.textContent?.includes("TASK-1") && !b.textContent.includes("TASK-10"))!.click());
    act(() => buttons.find((b) => b.textContent?.includes("TASK-103"))!.click());
    act(() => root.unmount());
    host.remove();

    expect(open.mock.calls).toEqual([["TASK-1"], ["TASK-103"]]);
  });

  it("leaves the machines' transitions to Activity and draws no Machines rail section", () => {
    const machines = [{ machine: "in-progress", state: "pr_opened", at: 900, trail }];
    const html = draw({ task: { ...task, machines } });

    expect(railOf(html)).not.toContain("Machines");
    expect(railOf(html)).not.toContain('class="machs"');
    expect(html).toContain("event_6");
  });

  it("draws the details as a read table, and when the task was created", () => {
    const html = rows(draw({ task: { ...task, created: 400 } }), "Details");

    for (const text of ["model", "standard", "effort", "high", "labels", "milestone", "m-89", "created", "10m ago"])
      expect(html, text).toContain(text);
    expect(html).toContain('<span class="chip">needs-review</span>');
    expect(rows(draw({ task: { ...task, created: null } }), "Details")).toMatch(
      /created<\/td><td><span class="k">—<\/span>/,
    );
  });

  it("edits kind, size, area, model, effort and milestone in Details, and leaves Dependencies read-only", () => {
    const html = draw({ initialEditing: "details", tasks: many });

    expect(rows(html, "Details")).toMatch(/data-field="model"[\s\S]*data-field="effort"[\s\S]*data-field="milestone"/);
    expect(rows(html, "Dependencies")).not.toContain("data-field");
    expect(rows(html, "Dependencies")).toContain('<span class="id">TASK-1</span>');
  });
});

const at = (sec: number) => new Date(sec * 1000).toISOString();
const criterion = (over: Partial<StartCriterion>): StartCriterion => ({
  id: "rows",
  kind: "sql",
  expr: "select count(*) from runs",
  cmp: "equals",
  want: 3,
  status: "unmet",
  observed: 2,
  error: null,
  checked: at(700),
  ...over,
});
const criteria: StartCriterion[] = [
  criterion({
    id: "soak-24h",
    kind: "prom",
    expr: "time()",
    cmp: "at_least",
    want: 1791400000,
    status: "unmet",
    observed: 1791336841,
  }),
  criterion({ id: "rows", status: "met", observed: 3 }),
  criterion({
    id: "pin-moved",
    kind: "file_changed_since",
    expr: "starpulse",
    cmp: "since",
    want: "2026-10-05",
    status: "unmet",
    observed: 0,
  }),
  criterion({
    id: "queue",
    kind: "prom",
    expr: "up",
    cmp: "at_least",
    want: 1,
    status: "not evaluated",
    observed: null,
    checked: null,
  }),
  criterion({
    id: "gate",
    kind: "sql",
    expr: "select 1",
    status: "error",
    observed: null,
    error: "criteria: exit 2: prometheus is down",
    checked: null,
  }),
];
const sectionOf = (html: string, name: string) => {
  const rail = railOf(html);
  const from = rail.indexOf(`>${name}</span>`);
  return from < 0 ? "" : rail.slice(from, rail.indexOf("</section>", from));
};
const withCriteria = (list: StartCriterion[] | undefined) => draw({ record: { ...record, start_criteria: list } });

describe("the Start Criteria section", () => {
  it("draws each criterion's mark, kind, id, threshold and last value, with how long ago it was checked", () => {
    const html = sectionOf(withCriteria(criteria), "Start Criteria");

    expect(html).toContain("1/5 met");
    expect(html).toContain("○ unmet");
    expect(html).toContain("✓ met");
    for (const text of [
      "soak-24h",
      "prom",
      "rows",
      "sql",
      "select count(*) from runs",
      "equals 3 · last 3 · checked 5m ago",
      "since 2026-10-05 · last 0 · checked 5m ago",
    ])
      expect(html, text).toContain(text);
  });

  it("draws an event subject once, breaking only after . _ or /", () => {
    const subject = "starpulse.default.alert.StarPulse_Request_p95_Slow.resolved";
    const block = sectionOf(
      withCriteria([criterion({ id: subject, kind: "event", expr: subject, status: "pending" })]),
      "Start Criteria",
    );

    expect(block.split(subject).length - 1).toBe(1);
    expect(block).not.toContain('class="cid"');
    expect(block).toContain(`title="${subject}"`);
    expect(block).toContain(
      "starpulse.<wbr/>default.<wbr/>alert.<wbr/>StarPulse_<wbr/>Request_<wbr/>p95_<wbr/>Slow.<wbr/>resolved",
    );
  });

  it("shows a distinct id on its own line with the full id as a tooltip", () => {
    const block = sectionOf(
      withCriteria([criterion({ id: "soak-24h", kind: "prom", expr: "time()" })]),
      "Start Criteria",
    );

    expect(block).toContain('<code class="cid" title="soak-24h">soak-24h</code>');
  });

  it("reads a time() criterion as when it opens, in Arizona time", () => {
    const html = sectionOf(withCriteria(criteria), "Start Criteria");

    expect(html).toContain("opens Oct 7, 12:06 MST · checked 5m ago");
    expect(html).not.toContain("at least 1791400000");
  });

  it("draws a criterion that was not evaluated with no mark and a muted note", () => {
    const block = sectionOf(withCriteria([criteria[3]]), "Start Criteria");

    expect(block).toContain("not evaluated");
    expect(block).not.toMatch(/[✓○]/);
    expect(block).toContain('class="c pending"');
    expect(block).toContain("at least 1");
  });

  it("draws an evaluator error as its message, with no mark", () => {
    const block = sectionOf(withCriteria([criteria[4]]), "Start Criteria");

    expect(block).toContain('class="c error"');
    expect(block).toContain("criteria: exit 2: prometheus is down");
    expect(block).not.toMatch(/[✓○]/);
    expect(block).not.toContain("last ");
  });

  it("sits in the right rail after Status and Session and is absent when the task has no criteria", () => {
    expect(headings(withCriteria(criteria)).slice(0, 3)).toEqual(["Status", "Session", "Start Criteria"]);
    expect(headings(withCriteria([]))).not.toContain("Start Criteria");
    expect(headings(withCriteria(undefined))).not.toContain("Start Criteria");
    expect(html(withCriteria(criteria)).left).not.toContain("Start Criteria</span>");
  });
});

const html = (markup: string) => ({
  left: markup.slice(markup.indexOf('class="tvcol tvleft"'), markup.indexOf('class="tvcol tvrail"')),
});
const yaml = "```yaml\nstart_criteria:\n- id: rows\n  kind: sql\n```";

describe("the description's start_criteria block", () => {
  it("gives way to a pointer to the section when the record carries the criteria", () => {
    const { left } = html(
      draw({ record: { ...record, description: `Wait.\n\n## Start Criteria\n\n${yaml}`, start_criteria: criteria } }),
    );

    expect(left).toContain('<span class="ht">Start Criteria</span>');
    expect(left).toContain("Start Criteria are drawn in the side panel, each with its result");
    expect(left).not.toContain("start_criteria:");
  });

  it("keeps the raw block when there are no criteria to draw in its place", () => {
    const { left } = html(draw({ record: { ...record, description: `Wait.\n\n${yaml}` } }));

    expect(left).toContain("<pre>start_criteria:\n- id: rows\n  kind: sql</pre>");
  });
});

describe("the task view's Pull requests section carries each pull request's CI history", () => {
  const step = (event: string, state: string, at: number, number = at < 10 ? 12 : 15) => ({
    event,
    state,
    at,
    id: `ci:https://github.com/o/r/pull/${number}:${at}`,
  });
  const pull = (number: number) => ({
    number,
    repo: "o/r",
    url: `http://pr/${number}`,
    checks: "pass" as const,
    merged: false,
    merge_sha: null,
    merged_at: null,
    threads: 0,
    stale: false,
  });
  const trail = [
    step("PR_OPENED", "opened", 1),
    step("PUSHED", "running", 2),
    step("CHECKS_FAILED", "failing", 3),
    step("RERUN", "running", 4),
    step("CHECKS_PASSED", "passing", 5),
    step("CONFLICTED", "conflicting", 6),
    step("REBASED", "running", 7),
    step("CHECKS_PASSED", "passing", 8),
    step("MERGED", "merged", 9),
    step("PR_OPENED", "opened", 10),
    step("PUSHED", "running", 11),
    step("CHECKS_FAILED", "failing", 12),
  ];
  const ci = (source: string | null = "GitHub") => [{ machine: "ci", state: "failing", at: 12, source, trail }];
  const section = (html: string) =>
    railOf(html)
      .split("<section")
      .find((s) => s.includes('<span class="t">Pull requests</span>')) ?? "";
  const rowOf = (html: string, ref: string) =>
    section(html)
      .split('<div class="pull">')
      .find((r) => r.includes(`${ref} ↗`)) ?? "";
  const two = { prs: [pull(15), pull(12)], machines: ci() };

  it("draws a merged pull request as merged while its CI trail has not yet recorded the merge", () => {
    const behind = {
      prs: [{ ...pull(12), merged: true }],
      machines: [{ ...ci()[0], state: "passing", trail: trail.slice(0, 8) }],
    };
    const row = rowOf(draw({ task: { ...task, ...behind } }), "o/r#12");

    expect(row).toContain('class="chk merged"');
    expect(row).not.toContain("passing");
  });

  it("draws no CI history section, so each pull request is listed once", () => {
    const html = draw({ task: { ...task, ...two } });

    expect(railOf(html)).not.toContain("CI history");
    expect(railOf(html).split("o/r#12").length).toBe(2);
  });

  it("gives each pull request row one state, its CI state, and its counts, with none of conflicts", () => {
    const html = draw({ task: { ...task, ...two } });
    const merged = rowOf(html, "o/r#12");
    const open = rowOf(html, "o/r#15");

    expect(merged).toMatch(/merged[\s\S]*1 run[\s\S]*1 re-run[\s\S]*1 rebase/);
    expect(merged.split("<i>").length).toBe(2);
    expect(section(html)).not.toMatch(/\d conflict/); // the rows and the total
    expect(open).toMatch(/passing[\s\S]*1 run[\s\S]*0 re-runs[\s\S]*0 rebases/);
    expect(open).not.toContain("checks pass");
  });

  it.each([
    ["failing", "pass", "passing"],
    ["failing", "pending", "running"],
    ["failing", "failing", "failing"],
    ["conflicting", "pass", "passing"],
    ["conflicting", "failing", "failing"],
  ] as const)("draws a history ending %s with checks %s as %s, its counts unchanged", (ends, checks, drawn) => {
    const last = ends === "failing" ? trail.slice(9) : [...trail.slice(9), step("CONFLICTED", "conflicting", 13)];
    const row = rowOf(
      draw({ task: { ...task, prs: [{ ...pull(15), checks }], machines: [{ ...ci()[0], trail: last }] } }),
      "o/r#15",
    );

    expect(row).toContain(`<i></i>${drawn}</span>`);
    expect(row).toMatch(/1 run<[\s\S]*0 re-runs[\s\S]*0 rebases</);
  });

  const conflicted = "<i></i>conflicting</span>";

  it.each([
    ["passing", "pass"],
    ["failing", "failing"],
    ["running", "pending"],
  ] as const)("draws a conflicted pull request whose history ends %s as conflicting", (state, checks) => {
    const machines = [{ ...ci()[0], state, trail: [step("PR_OPENED", state, 1, 15)] }];
    const row = rowOf(
      draw({ task: { ...task, prs: [{ ...pull(15), checks, conflicting: true }], machines } }),
      "o/r#15",
    );

    expect(row).toMatch(/class="chk fail"[^>]*><i><\/i>conflicting<\/span>/);
  });

  it("draws a conflicted pull request with no CI history as conflicting", () => {
    const row = rowOf(draw({ task: { ...task, prs: [{ ...pull(15), conflicting: true }] } }), "o/r#15");

    expect(row).toContain('class="chk fail"><i></i>conflicting</span>');
  });

  it.each([
    ["merged", { merged: true }, 'class="chk merged"><i></i>merged<'],
    ["closed", { closed: true }, 'class="chk closed"><i></i>closed<'],
    ["unread", { stale: true }, "not read yet"],
  ] as const)("draws a %s pull request marked conflicted as it did", (_, marks, drawn) => {
    const row = rowOf(draw({ task: { ...task, prs: [{ ...pull(15), ...marks, conflicting: true }] } }), "o/r#15");

    expect(row).toContain(drawn);
    expect(row).not.toContain(conflicted);
  });

  it("totals the task's counts at the top of the section, only when there are two pull requests to total", () => {
    const one = { prs: [pull(12)], machines: [{ ...ci()[0], trail: trail.slice(0, 9) }] };
    const html = section(draw({ task: { ...task, ...two } }));

    expect(html).toContain('class="tot"');
    expect(html.indexOf('class="tot"')).toBeLessThan(html.indexOf("o/r#"));
    expect(html).toMatch(/class="tot"[\s\S]*2 runs[\s\S]*1 re-run[\s\S]*1 rebase/);
    expect(section(draw({ task: { ...task, ...one } }))).not.toContain('class="tot"');
    expect(rowOf(draw({ task: { ...task, ...one } }), "o/r#12")).toContain("merged");
  });

  it("draws one linked row for a pull request whose PR_OPENED the trail repeats, with the log's counts and no unlinked row", () => {
    const repeated = [trail[0], trail[1], trail[0], trail[1], trail[2], trail[6]];
    const html = draw({ task: { ...task, prs: [pull(12)], machines: [{ ...ci()[0], trail: repeated }] } });

    expect(section(html).split('<div class="pull">').length).toBe(2);
    expect(section(html)).not.toContain("pull request</span>");
    expect(rowOf(html, "o/r#12")).toMatch(/2 runs[\s\S]*0 re-runs[\s\S]*1 rebase/);
  });

  it("draws a pull request the task no longer lists as its own linked row and counts it in the header, leaving the others' counts alone", () => {
    const html = draw({ task: { ...task, prs: [pull(15)], machines: ci() } });

    expect(section(html)).toContain('<span class="n">2</span>');
    expect(section(html)).not.toContain("pull request</span>");
    expect(rowOf(html, "o/r#12")).toContain('href="https://github.com/o/r/pull/12"');
    expect(rowOf(html, "o/r#12")).toMatch(/merged[\s\S]*1 run[\s\S]*1 re-run[\s\S]*1 rebase/);
    expect(rowOf(html, "o/r#15")).toMatch(/passing[\s\S]*1 run[\s\S]*0 re-runs/);
  });

  it("draws the CI state on the pull request's own line, its counts on the line below", () => {
    const merged = rowOf(draw({ task: { ...task, ...two } }), "o/r#12");

    expect(merged).toMatch(/↗<\/a><span class="chk merged"[^>]*><i><\/i>merged<\/span>/);
    expect(merged.slice(merged.indexOf('class="ci"'))).not.toContain("<i>");
  });

  it("colours the CI state as the checks dots do, and every other phase blue", () => {
    const at = (state: string, checks: "pass" | "pending" | "failing" = "pass") =>
      rowOf(
        draw({
          task: {
            ...task,
            prs: [{ ...pull(15), checks }],
            machines: [{ ...ci()[0], state, trail: [step("PR_OPENED", state, 1, 15)] }],
          },
        }),
        "o/r#15",
      );

    expect(at("merged")).toContain('class="chk merged"');
    expect(at("failing", "failing")).toContain('class="chk fail"');
    expect(at("passing")).toContain('class="chk pass"');
    expect(at("running", "pending")).toContain('class="chk phase"');
    expect(at("opened")).toContain('class="chk phase"');
    expect(styles).toMatch(/#kbm \.chk\.phase i[^{]*\{[^}]*var\(--mapped\)/);
  });

  it("names the third party that moves the machine on the state", () => {
    expect(section(draw({ task: { ...task, ...two } }))).toContain('title="mapped from GitHub"');
    expect(section(draw({ task: { ...task, prs: two.prs, machines: ci(null) } }))).not.toContain("mapped from");
  });

  it("draws a CI entry that matches no listed pull request as its own row, linked by the url its id holds", () => {
    const html = section(draw({ task: { ...task, prs: [], machines: ci() } }));

    expect(html).not.toContain("None yet");
    expect(html).toContain('<a href="https://github.com/o/r/pull/15" target="_blank" rel="noopener">o/r#15 ↗</a>');
    expect(html).toMatch(/o\/r#15[\s\S]*1 run/);
  });

  it("says None yet with no pull request and no CI, and draws a pull request alone when no CI is recorded", () => {
    expect(section(draw({ task: { ...task, prs: [], machines: [] } }))).toContain("None yet");
    const html = section(draw({ task: { ...task, prs: [pull(12)], machines: [] } }));
    expect(html).toContain("o/r#12");
    expect(html).toContain("checks pass");
    expect(html).not.toContain("run");
  });
});

describe("opening the task view stays off the layout engine", () => {
  it("sizes its textareas in CSS, so a mount reads no scrollHeight and sets no height", () => {
    const read = vi.spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get").mockReturnValue(0);
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    act(() => root.render(<TaskView {...props()} />));
    const title = host.querySelector<HTMLTextAreaElement>('textarea[data-field="title"]')!;

    expect(read).not.toHaveBeenCalled();
    expect(title.style.height).toBe("");
    expect(styles).toMatch(/#kbm \.tv textarea\.fv:not\(\.long\)\s*\{[^}]*field-sizing:\s*content/);
    act(() => root.unmount());
    host.remove();
    read.mockRestore();
  });

  it("dims the board with a flat scrim: a backdrop blur makes every frame under it repaint the whole board", () => {
    const scrim = styles.match(/^#kbm \{[^}]*\}/m)![0];

    expect(scrim).toContain("background:");
    expect(scrim).not.toContain("backdrop-filter");
  });
});

describe("the Move to menu under a moving pointer", () => {
  it("commits nothing while the pointer moves within the row already lit, and lights the row it moves onto", () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.body.appendChild(document.createElement("div")),
      root = createRoot(host);
    let commits = 0;
    act(() =>
      root.render(
        <Profiler id="tv" onRender={() => commits++}>
          <TaskView {...props()} />
        </Profiler>,
      ),
    );
    try {
      act(() => host.querySelector<HTMLButtonElement>(".lanebtn")!.click());
      const rows = [...host.querySelectorAll<HTMLElement>('.mvmenu [role="menuitem"]')];
      const move = (row: HTMLElement) =>
        act(() => void row.dispatchEvent(new MouseEvent("mousemove", { bubbles: true })));
      move(rows[0]);
      const before = commits;
      for (let i = 0; i < 5; i++) move(rows[0]);
      expect(commits).toBe(before);
      move(rows[1]);
      expect(rows[1].classList.contains("on")).toBe(true);
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  });
});

describe("the task view's Pull requests rail", () => {
  const pull = (number: number, over: Partial<Pull> = {}): Pull => ({
    number,
    repo: "o/r",
    url: `http://pr/${number}`,
    checks: "pass",
    merged: false,
    merge_sha: null,
    merged_at: null,
    threads: 0,
    stale: false,
    ...over,
  });
  const section = (html: string) =>
    railOf(html)
      .split('<section class="sec rs">')
      .find((s) => s.includes(">Pull requests<")) ?? "";

  it("draws an unread citation as not read yet with its reason, never last read failed or checks none", () => {
    const html = section(draw({ task: { ...task, prs: [pull(7, { stale: true, checks: "none" })] } }));

    expect(html).toContain('<span class="chk unread"><i></i>not read yet</span>');
    expect(html).toContain('<span class="rd">no read since it was cited</span>');
    expect(html).not.toMatch(/last read failed|checks none/);
  });

  it("draws a read pull request's check result and its unread reviews", () => {
    const html = section(draw({ task: { ...task, prs: [pull(8, { checks: "failing", threads: 2 })] } }));

    expect(html).toContain('<span class="chk fail"><i></i>checks failing</span>');
    expect(html).toContain('<span class="rd">2 unread reviews</span>');
  });

  it("scrolls the list inside a box so the rail keeps every row visible", () => {
    expect(section(draw({ task: { ...task, prs: [pull(8)] } }))).toContain('class="box"');
  });

  it("draws Reading spend for a task opened over another instead of the first task's rows", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const phase = { phase: "implement", steps: 3, wte: 1000, models: [], backgroundModels: [], compactions: 0 };
    const spend = { wte: 1000, normWte: null, normRatio: null, sessions: 1, phases: [phase] };
    const host = document.body.appendChild(document.createElement("div")),
      root = createRoot(host);
    try {
      await act(async () => root.render(<TaskView {...props({ spend: spend as never })} />));
      expect(host.querySelector(".tvrail")!.textContent).toContain("1.0K WTE");
      await act(async () => root.render(<TaskView {...props({ task: { ...task, id: "TASK-404" } })} />));
      expect(host.querySelector(".tvrail")!.textContent).toContain("Reading spend…");
      expect(host.querySelector(".tvrail")!.textContent).not.toContain("1.0K");
    } finally {
      act(() => root.unmount());
      host.remove();
      vi.unstubAllGlobals();
    }
  });
});
