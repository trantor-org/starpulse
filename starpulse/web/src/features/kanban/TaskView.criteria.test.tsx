// @vitest-environment jsdom
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { saveTask, type Item } from "./taskViewModel";
import { detailOf, props, record, task } from "../../tests/taskViewFixtures";
import { v1Detail } from "../../tests/v1Answers";
import { mount } from "../../tests/mount";
import { spelled } from "../../tests/spelled";

const CHANGED = "Not approved: this criterion changed since you opened the task. Read it again, then approve.";
const NOW = 100_000;
const wire = (at: number) => new Date(at * 1000).toISOString();

const word: Item = { n: 1, text: "Every state is drawn", checked: true, proof: "word" };
const signOff: Item = {
  n: 2,
  text: "The checkout screen is designed [Checkout, frame 12](https://figma.com/design/checkout)",
  checked: false,
  proof: "sign-off",
};
const merge: Item = {
  n: 3,
  text: "The pull request is merged",
  checked: false,
  proof: "event",
  machine: "pull-request",
  event: "PR_MERGED",
};
const video: Item = { ...merge, text: "The video is published", machine: "video", event: "PUBLISHED" };
const met = (by: string, at: number) => ({ checked: true, evidence: { by, at } });

afterEach(() => vi.unstubAllGlobals());

const view = (...acceptanceCriteria: Item[]) =>
  mount(<TaskView {...props({ record: { ...record, acceptanceCriteria }, now: NOW })} />).host;
const row = (host: HTMLElement, n: number) => host.querySelector<HTMLElement>(`#ac${n}`)!;
const line = (host: HTMLElement, n: number) => row(host, n).querySelector(".how");
const approveButton = (host: HTMLElement, n: number) =>
  [...row(host, n).querySelectorAll("button")].find((b) => b.textContent === "Approve");
const count = (host: HTMLElement) =>
  [...host.querySelectorAll(".sh")].find((h) => h.textContent?.startsWith("Acceptance criteria"))!.querySelector(".n")!
    .textContent;
const atPhoneWidth = () =>
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.startsWith("(max-width"),
    addEventListener() {},
    removeEventListener() {},
  }));

describe("what proves a criterion", () => {
  it.each([
    ["an open merge", merge, "Waiting for the pull request to merge"],
    ["a merge that arrived", { ...merge, ...met("pull-request", NOW - 240) }, "Pull request merged · 4m ago"],
    ["an open event of a user's machine", video, "Waiting for the event"],
    ["an event of a user's machine that arrived", { ...video, ...met("studio", NOW - 10) }, "Event arrived · just now"],
    ["an approval", { ...signOff, text: "Designed", ...met("operator", NOW - 120) }, "Approved by operator · 2m ago"],
  ])("says in plain words what %s waits for or was met by", (_name, item: Item, said) => {
    const host = view(item);

    expect(line(host, item.n)?.textContent).toBe(said);
    expect(row(host, item.n).textContent).not.toMatch(/pull-request|PR_MERGED|PUBLISHED|studio/);
  });

  it("labels an event or a sign-off beside its text, and draws a word criterion with neither label nor line", () => {
    const host = view(word, signOff, merge);

    expect([...host.querySelectorAll(".ritem > .proof")].map((label) => label.textContent)).toEqual([
      "sign-off",
      "event",
    ]);
    expect(row(host, 1).querySelector(".proof, .how, button")).toBeNull();
  });

  it("starts the line under the text with the label on a phone", () => {
    atPhoneWidth();
    const host = view(signOff);

    expect(host.querySelector(".ritem > .proof")).toBeNull();
    expect(line(host, 2)?.firstElementChild?.textContent).toBe("sign-off");
  });

  it("draws the link a sign-off's text ends with on the line under it", () => {
    const host = view(signOff);

    const link = line(host, 2)?.querySelector("a");
    expect([link?.textContent, link?.href]).toEqual(["Checkout, frame 12 ↗", "https://figma.com/design/checkout"]);
    expect(row(host, 2).querySelectorAll("a")).toHaveLength(1);
  });

  const struck = (evidence: Partial<NonNullable<Item["evidence"]>>): Item => ({
    ...merge,
    text: "~~The pull request is merged~~ already on main, see TASK-9",
    evidence: { by: "agent", at: NOW, ...evidence },
  });

  it.each([
    ["dropped", {}, "Dropped", null],
    ["rewritten", { to: { task: null, n: 1 } }, "Rewritten as #1", "#ac1"],
    ["moved", { to: { task: "TASK-7", n: 2 } }, "Moved to TASK-7 #2", "?view=kanban&task=TASK-7"],
  ])("tags a %s criterion with where it went, over its reason and who struck it", (_name, evidence, tag, href) => {
    const host = view(word, struck(evidence));

    const [went, reason] = line(host, 3)!.firstElementChild!.children;
    const by = line(host, 3)!.lastElementChild!;
    expect([went.textContent, went.getAttribute("href")]).toEqual([tag, href]);
    expect(reason.textContent).toBe("Jan 1 · already on main, see TASK-9");
    expect(reason.querySelector("a")?.textContent).toBe("TASK-9");
    expect(by.textContent).toBe("by agent");
    expect(row(host, 3).querySelector(".tx > del")?.textContent).toBe("The pull request is merged");
  });

  it("opens the task a moved criterion went to", () => {
    const open = vi.fn();
    const moved = struck({ to: { task: "TASK-7", n: 2 } });
    const { host } = mount(
      <TaskView {...props({ record: { ...record, acceptanceCriteria: [moved] }, now: NOW, open })} />,
    );

    act(() => line(host, 3)!.querySelector<HTMLElement>("a")!.click());

    expect(open).toHaveBeenCalledWith("TASK-7");
  });

  it.each([
    [{ words: "yes, split it", citation: "msg 7" }, "by agent · approved: “yes, split it”"],
    [{ citation: "msg 7" }, "by agent · approved: msg 7"],
    [{ by: "operator" }, "by operator"],
  ])("says who struck a criterion and who approved it", (evidence, said) => {
    expect(line(view(struck(evidence)), 3)!.lastElementChild!.textContent).toBe(said);
  });

  it("tags a strike older than its evidence as dropped, with its reason alone", () => {
    const host = view({ ...word, checked: false, text: "~~Every state is drawn~~ no page left" });

    expect(line(host, 1)?.textContent).toBe("Dropped no page left");
  });

  it("draws a struck criterion's checkbox as struck and counts it apart from the met ones", () => {
    const host = view(
      word,
      { ...merge, n: 2, text: "~~The pull request is merged~~ already on main" },
      { ...word, n: 3, checked: false },
    );

    const boxes = [1, 2, 3].map((n) => row(host, n).querySelector<HTMLInputElement>("input")!);
    expect(boxes.map((box) => box.indeterminate)).toEqual([false, true, false]);
    expect(boxes[1].getAttribute("aria-label")).toBe("Acceptance criteria #2 struck");
    expect(count(host)).toBe("1 met · 1 struck");
    expect(count(view(word, signOff))).toBe("1/2");
  });
});

describe("approving a sign-off", () => {
  /** A board that answers each approval with `answers` in turn and reads the criterion as `now`, the rest of the task as `others` has it; with `others` null no read is answered. */
  const board = (answers: Response[], now: object, others: object | null = {}) => {
    const writes: object[] = [];
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method !== "PATCH")
        return others && url.startsWith("/api/v1/tasks/")
          ? new Response(
              JSON.stringify(spelled(v1Detail(detailOf({ ...record, ...others, acceptanceCriteria: [now] })))),
            )
          : new Response("{}", { status: 404 });
      writes.push(JSON.parse(String(init.body)));
      return answers.shift()!;
    });
    return writes;
  };
  const refused = (status: number, message: string, reason: string) =>
    new Response(JSON.stringify(spelled({ error: { message, details: [{ reason }] } })), { status });

  const presses = {
    pointer: (button: HTMLElement) => button.click(),
    // jsdom clicks no button on Enter, as a browser does unless the page took the key
    keyboard: (button: HTMLElement) => {
      button.focus();
      expect(document.activeElement).toBe(button);
      const enter = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
      if (button.dispatchEvent(enter)) button.click();
    },
  };
  const by = ["pointer", "keyboard"] as const;

  it.each(by)("sends the criterion as the page reads it by %s, then draws who approved it, no button", async (how) => {
    const writes = board([new Response("{}")], {
      ...signOff,
      checked: true,
      evidence: { by: "operator", at: wire(NOW) },
    });
    const host = view(signOff);
    // a screen reader hears only a region that was on the page before its words arrived
    const region = host.querySelector('.announce[role="status"]');
    expect(region?.textContent).toBe("");

    act(() => presses[how](approveButton(host, 2)!));

    await vi.waitFor(() => expect(region?.textContent).toBe("Approved by operator · just now"));
    expect(line(host, 2)?.textContent).toContain("Approved by operator · just now");
    expect(writes).toEqual([{ changes: { approve: { n: 2, text: signOff.text } }, actor: "operator" }]);
    expect(approveButton(host, 2)).toBeUndefined();
  });

  it.each(by)("draws a refusal by %s under the button, then approves the text as it reads now", async (how) => {
    const reworded = { ...signOff, text: "The checkout screen is drawn" };
    const writes = board([refused(409, "stale", "STALE_EDIT"), new Response("{}")], reworded);
    const host = view(signOff);

    act(() => presses[how](approveButton(host, 2)!));
    await vi.waitFor(() => expect(row(host, 2).querySelector('[role="alert"]')?.textContent).toBe(CHANGED));
    expect(row(host, 2).textContent).toContain(reworded.text);
    // the keyboard keeps its place on the button through the refusal
    if (how === "keyboard") expect(document.activeElement).toBe(approveButton(host, 2));
    act(() => presses[how](approveButton(host, 2)!));

    await vi.waitFor(() => expect(writes).toHaveLength(2));
    expect(writes[1]).toMatchObject({ changes: { approve: { n: 2, text: reworded.text } } });
    await vi.waitFor(() => expect(row(host, 2).querySelector('[role="alert"]')).toBeNull());
  });

  const pressMerge = (host: HTMLElement) =>
    act(() => [...host.querySelectorAll("button")].find((b) => b.textContent === "Merge when ready")!.click());
  const inReview = () =>
    mount(
      <TaskView
        {...props({
          ...{ lane: "review", task: { ...task, lane: "review" }, now: NOW },
          record: { ...record, acceptanceCriteria: [signOff] },
        })}
      />,
    ).host;

  it("draws a sign-off as approved once Merge when ready approved it, with no button left to press", async () => {
    const met = { ...signOff, checked: true, evidence: { by: "operator", at: wire(NOW) } };
    const writes = board([new Response(JSON.stringify(spelled({ etag: "e1" })))], met);
    const host = inReview();

    pressMerge(host);

    await vi.waitFor(() => expect(line(host, 2)?.textContent).toContain("Approved by operator · just now"));
    expect(host.querySelector('.announce[role="status"]')?.textContent).toBe("Approved by operator · just now");
    expect(approveButton(host, 2)).toBeUndefined();
    expect(writes).toHaveLength(1);
  });

  it("keeps a sign-off approved when the task cannot be read back after Merge when ready", async () => {
    board([new Response(JSON.stringify(spelled({ etag: "e1" })))], signOff, null);
    const host = inReview();

    pressMerge(host);

    await vi.waitFor(() => expect(host.textContent).toContain("✓ Merge when ready"));
    expect(approveButton(host, 2)).toBeUndefined();
  });

  it("keeps a label added elsewhere in the open Details edit that Merge when ready is pressed over", async () => {
    const approved = { ...signOff, ...met("operator", NOW) };
    board([new Response(JSON.stringify(spelled({ etag: "e1" })))], approved, { labels: ["urgent"] });
    const host = inReview();
    act(() => host.querySelector<HTMLElement>('[aria-label="Edit details"]')!.click());

    pressMerge(host);

    await vi.waitFor(() => expect(host.querySelector('[aria-label="Remove urgent"]')).not.toBeNull());
  });

  it("says to read a sign-off that changed before Merge when ready approves its new text", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    const reworded = { ...signOff, text: "The checkout screen is drawn" };
    const writes = board([refused(409, "stale", "STALE_EDIT"), new Response("{}")], reworded);
    const host = inReview();

    pressMerge(host);

    await vi.waitFor(() =>
      expect([...host.querySelectorAll(".editrefusal")].map((e) => e.textContent)).toContain(
        "Save refused. A sign-off changed since you opened the task. Read it again, then press again.",
      ),
    );
    expect(row(host, 2).textContent).toContain(reworded.text);

    pressMerge(host);

    await vi.waitFor(() => expect(writes).toHaveLength(2));
    expect(writes[1]).toMatchObject({ changes: { approvals: [{ n: 2, text: reworded.text }] } });
  });

  it("empties the announcement for the next approval, so the same words are heard again", async () => {
    const other = { ...signOff, n: 4 };
    const approved = { checked: true, evidence: { by: "operator", at: wire(NOW) } };
    let writes = 0;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method === "PATCH") {
        writes += 1;
        return new Response("{}");
      }
      const acceptanceCriteria = [{ ...signOff, ...approved }, writes > 1 ? { ...other, ...approved } : other];
      return url.startsWith("/api/v1/tasks/")
        ? new Response(JSON.stringify(spelled(v1Detail(detailOf({ ...record, acceptanceCriteria })))))
        : new Response("{}", { status: 404 });
    });
    const host = view(signOff, other);
    const region = host.querySelector('.announce[role="status"]')!;
    const line = "Approved by operator · just now";

    act(() => approveButton(host, 2)!.click());
    await vi.waitFor(() => expect(region.textContent).toBe(line));
    await vi.waitFor(() => expect(approveButton(host, 4)?.getAttribute("aria-disabled")).toBe("false"));

    act(() => approveButton(host, 4)!.click());
    expect(region.textContent).toBe("");
    await vi.waitFor(() => expect(region.textContent).toBe(line));
  });

  it("leaves an approval's evidence out of a later save, which the board keeps itself", async () => {
    const approved = { ...signOff, ...met("operator", NOW) };
    const base = { ...record, acceptanceCriteria: [word, approved] };
    const fetcher = vi.fn<typeof fetch>(async () => new Response("{}"));

    await saveTask("TASK-9", base, { ...base, acceptanceCriteria: [approved] }, {}, fetcher);

    const { evidence: _evidence, ...sent } = approved;
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body)).changes).toEqual({ acceptanceCriteria: [sent] });
  });

  it("draws any other refusal in the board's words", async () => {
    board([refused(422, "TASK-9 is frozen", "FROZEN")], signOff);
    const host = view(signOff);

    act(() => approveButton(host, 2)!.click());

    await vi.waitFor(() => expect(row(host, 2).querySelector('[role="alert"]')?.textContent).toBe("TASK-9 is frozen"));
    expect(host.querySelector('.announce[role="status"]')?.textContent).toBe("");
  });
});
