// @vitest-environment jsdom
import { act, useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaskView } from "./TaskView";
import { detailOf, props, record, stubWrites } from "../../tests/taskViewFixtures";
import { v1Detail } from "../../tests/v1Answers";
import { mount } from "../../tests/mount";
import { spelled } from "../../tests/spelled";

describe("editing one section at a time", () => {
  const taskView = (over: Partial<Parameters<typeof TaskView>[0]> = {}) => mount(<TaskView {...props(over)} />).host;
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  const stubWriter = () => {
    const fetcher = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(spelled({ task: "TASK-9" }))));
    stubWrites(fetcher);
    return fetcher;
  };
  const wrote = async (fetcher: ReturnType<typeof stubWriter>) => {
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalled());
    await act(async () => {
      await fetcher.mock.results[0].value;
    });
    return JSON.parse(String(fetcher.mock.calls[0][1]?.body));
  };
  const q = <T extends Element>(host: ParentNode, selector: string) => host.querySelector<T>(selector);
  const click = (el: Element | null) => {
    expect(el, "element to click").toBeTruthy();
    act(() => (el as HTMLElement).click());
  };
  const type = (el: Element | null, value: string) => {
    expect(el, "field to type into").toBeTruthy();
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    act(() => {
      setter.call(el, value);
      el!.dispatchEvent(new Event("input", { bubbles: true }));
    });
  };
  const key = async (name: string, init: KeyboardEventInit = {}) =>
    act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true, ...init }));
    });
  const open = (host: HTMLElement) => host.querySelectorAll(".sec.on, .tvhead .on");
  const pen = (host: HTMLElement, name: string) => q<HTMLButtonElement>(host, `button.pen[aria-label="Edit ${name}"]`);

  const strike = (host: HTMLElement, n: number) =>
    q<HTMLButtonElement>(host, `.sec.on button[aria-label="Strike Acceptance criteria #${n}"]`);
  const why = (host: HTMLElement, label: string) =>
    [...host.querySelectorAll(".sec.on .evidence")]
      .find((l) => l.textContent?.startsWith(label))
      ?.querySelector("textarea") ?? null;

  it("puts a ✎ Edit beside each section heading, the title and Details", () => {
    const host = taskView();

    for (const name of ["description", "acceptance criteria", "implementation plan", "notes", "title", "details"])
      expect(pen(host, name), name).toBeTruthy();
    expect(q(host, ".tvhead .editbtn")).toBeNull();
  });

  it("opens that section's editor in place with its own bar while the rest stays readable", () => {
    const host = taskView();

    click(pen(host, "description"));

    expect(open(host)).toHaveLength(1);
    const editor = q<HTMLTextAreaElement>(host, '.sec.on textarea[aria-label="Description"]');
    expect(editor?.readOnly).toBe(false);
    expect(q(host, ".sec.on")?.textContent).toContain("Ctrl+Enter saves · Esc cancels");
    expect([...host.querySelectorAll(".sec.on button")].map((b) => b.textContent)).toEqual(
      expect.arrayContaining(["Cancel", "Save"]),
    );
    expect(host.textContent).toContain("Write the test");
    expect(pen(host, "description")).toBeNull();
    expect(pen(host, "notes")).toBeTruthy();
    expect(host.textContent).not.toContain("fields changed");
  });

  it("replaces the open editor, and drops its draft, when a second ✎ is pressed", () => {
    const host = taskView();

    click(pen(host, "description"));
    type(q(host, '.sec.on textarea[aria-label="Description"]'), "a draft nobody saved");
    click(pen(host, "notes"));

    expect(open(host)).toHaveLength(1);
    expect(q(host, '.sec.on textarea[aria-label="Notes"]')).toBeTruthy();
    expect(host.textContent).not.toContain("a draft nobody saved");
    expect(host.textContent).toContain("the full description");
  });

  it("shows the description draft as Markdown on Preview and returns it on Write", () => {
    const host = taskView();

    click(pen(host, "description"));
    type(q(host, '.sec.on textarea[aria-label="Description"]'), "## Heading\n\nbody text");
    click([...host.querySelectorAll<HTMLElement>('[role="tab"]')].find((t) => t.textContent === "Preview") ?? null);

    expect(q(host, ".sec.on .md h4")?.textContent).toBe("Heading");
    expect(q(host, ".sec.on textarea")).toBeNull();
    click([...host.querySelectorAll<HTMLElement>('[role="tab"]')].find((t) => t.textContent === "Write") ?? null);
    expect(q<HTMLTextAreaElement>(host, '.sec.on textarea[aria-label="Description"]')?.value).toBe(
      "## Heading\n\nbody text",
    );
  });

  it("adds a checklist row, whose ✕ removes it at once with no reason, and Cancel restores the list", () => {
    const host = taskView();

    click(pen(host, "acceptance criteria"));
    const rows = () => host.querySelectorAll(".sec.on .item textarea");
    expect(rows()).toHaveLength(2);
    click(
      [...host.querySelectorAll<HTMLElement>(".sec.on button.add")].find((b) => b.textContent === "+ Add criterion") ??
        null,
    );
    expect(rows()).toHaveLength(3);
    type(rows()[2], "a third gate");
    click(q(host, '.sec.on button[aria-label="Remove Acceptance criteria #new"]'));
    expect(rows()).toHaveLength(2);
    expect(q(host, ".sec.on .evidence")).toBeNull();
    type(rows()[1], "a changed gate");
    click([...host.querySelectorAll<HTMLElement>(".sec.on button")].find((b) => b.textContent === "Cancel") ?? null);

    expect(open(host)).toHaveLength(0);
    expect(host.textContent).toContain("make lint-changed passes");
    expect(host.textContent).not.toContain("a changed gate");
  });

  it("removes a new row at once while a saved one still waits for its number", async () => {
    const fetcher = stubWriter();
    const host = taskView();
    const add = () =>
      click(
        [...host.querySelectorAll<HTMLElement>(".sec.on button.add")].find(
          (b) => b.textContent === "+ Add criterion",
        ) ?? null,
      );
    const rows = () => host.querySelectorAll(".sec.on .item textarea");

    // stubWrites answers the read back with "not found", so the row saved here keeps no number
    click(pen(host, "acceptance criteria"));
    add();
    type(rows()[2], "a third gate");
    await key("Enter", { ctrlKey: true });
    await wrote(fetcher);
    await vi.waitFor(() => expect(open(host)).toHaveLength(0));
    click(pen(host, "acceptance criteria"));
    add();
    expect(rows()).toHaveLength(4);
    expect(q(host, ".sec.on .evidence")).toBeNull();
    const removes = host.querySelectorAll('.sec.on button[aria-label="Remove Acceptance criteria #new"]');
    click(removes[removes.length - 1] ?? null);

    expect(rows()).toHaveLength(3);
    expect([...rows()].map((row) => (row as HTMLTextAreaElement).value)).toContain("a third gate");
  });

  it("saves only the open section on Ctrl+Enter, toasts it and reports it saved", async () => {
    const fetcher = stubWriter();
    const onSaved = vi.fn();
    const host = taskView({ onSaved });

    click(pen(host, "description"));
    type(q(host, '.sec.on textarea[aria-label="Description"]'), "a better description");
    await key("Enter", { ctrlKey: true });

    const sent = await wrote(fetcher);
    expect(fetcher).toHaveBeenCalledOnce();
    expect(Object.keys(sent.changes)).toEqual(["description"]);
    expect(open(host)).toHaveLength(0);
    expect(q(host, ".toast")?.textContent).toBe("✓ Saved description");
    expect(host.textContent).toContain("a better description");
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ description: "a better description" }), [
      "description",
    ]);
  });

  it("plan: rewriting an existing plan asks why and sends the reason with the plan; any other section asks nothing", async () => {
    const fetcher = stubWriter();
    const host = taskView();

    click(pen(host, "description"));
    expect(q(host, 'input[aria-label="Reason for revising the plan"]')).toBeNull();
    await key("Escape");
    click(pen(host, "implementation plan"));
    type(q(host, '.sec.on textarea[aria-label="Implementation plan"]'), "1. Write the test\n2. Ship it");
    const reason = q<HTMLInputElement>(host, 'input[aria-label="Reason for revising the plan"]');
    expect(reason).toBeTruthy();
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(reason, "scope grew");
      reason!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await key("Enter", { ctrlKey: true });

    expect((await wrote(fetcher)).changes).toEqual({ plan: "1. Write the test\n2. Ship it", planReason: "scope grew" });
  });

  it("edits the title and Details with their own bars, Details as kind, size, area, tier, model, effort and milestone selects", async () => {
    const fetcher = stubWriter();
    const host = taskView({ milestones: ["m-89", "m-90"] });

    click(pen(host, "title"));
    expect(q(host, '.tvhead textarea[aria-label="Title"]')?.hasAttribute("readonly")).toBe(false);
    expect(q(host, ".tvhead")?.textContent).toContain("Ctrl+Enter saves · Esc cancels");
    click(pen(host, "details"));
    expect(open(host)).toHaveLength(1);
    expect([...host.querySelectorAll(".sec.on select")].map((x) => x.getAttribute("aria-label"))).toEqual([
      "Kind",
      "Size",
      "Area",
      "Tier",
      "Model",
      "Effort",
      "Milestone",
    ]);
    const milestone = q<HTMLSelectElement>(host, '.sec.on select[aria-label="Milestone"]')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(milestone, "m-90");
      milestone.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await key("Enter", { ctrlKey: true });

    expect((await wrote(fetcher)).changes).toEqual({ milestone: "m-90" });
    expect(q(host, ".toast")?.textContent).toBe("✓ Saved details");
  });

  it("draws the derived tier in the slot priority had, and the Select offers only the regression override, saved like the other Details selects", async () => {
    const fetcher = stubWriter();
    const host = taskView({ record: { ...props().record!, tier: "bug" } });
    const rows = [...host.querySelectorAll(".tvrail .props tr")].map((tr) => tr.children[0].textContent);

    expect(rows).not.toContain("priority");
    expect(rows.indexOf("tier")).toBe(rows.indexOf("model") - 1);
    expect(inRail(host)).toContainEqual(["tier", "bug"]);

    click(pen(host, "details"));
    const tier = q<HTMLSelectElement>(host, '.sec.on select[aria-label="Tier"]')!;
    expect([...tier.options].map((o) => [o.value, o.textContent])).toEqual([
      ["", "derived"],
      ["regression", "regression"],
    ]);
    expect(tier.value).toBe("");
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(tier, "regression");
      tier.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await key("Enter", { ctrlKey: true });

    expect((await wrote(fetcher)).changes).toEqual({ tier: "regression" });
  });

  const inRail = (host: HTMLElement) =>
    [...host.querySelectorAll(".tvrail .props tr")].map((tr) => [
      tr.children[0].textContent,
      tr.children[1].textContent,
    ]);
  const typeLabel = (host: HTMLElement, value: string) => {
    const input = q<HTMLInputElement>(host, 'input[aria-label="Add label"]');
    expect(input, "Add label input").toBeTruthy();
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    return input!;
  };
  describe("a claimed task", () => {
    const SESSION = "https://claude.ai/code/session_01Jmhc2v6DBEqAVMUDLntcfT";
    const claimed = { ...props().task, assignee: SESSION, model: "deep", effort: "low" };
    const record = () => ({ ...props().record!, model: "deep" as const, effort: "low" as const });
    const select = (host: HTMLElement, label: string) =>
      q<HTMLSelectElement>(host, `.sec.on select[aria-label="${label}"]`)!;
    const choose = (host: HTMLElement, label: string, value: string) => {
      const field = select(host, label);
      act(() => {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(field, value);
        field.dispatchEvent(new Event("change", { bubbles: true }));
      });
    };

    it("draws the model and effort, not the session, before its record loads", () => {
      const host = taskView({ task: claimed, record: null });

      expect(q(host, ".tvrail .props")?.textContent).toContain("modeldeep");
      expect(q(host, ".tvrail .props")?.textContent).toContain("effortlow");
      expect(q(host, ".tvrail .props")?.textContent).not.toContain(SESSION);
    });

    it("opens Details on the model and effort, each offering its own values", () => {
      const host = taskView({ task: claimed, record: record() });

      click(pen(host, "details"));

      expect([select(host, "Model").value, select(host, "Effort").value]).toEqual(["deep", "low"]);
      expect([...select(host, "Model").options].map((o) => o.value)).toEqual(["", "standard", "deep"]);
      expect([...select(host, "Effort").options].map((o) => o.value)).toEqual([
        "",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
      ]);
    });

    it("saves the model and effort and nothing of the assignee", async () => {
      const fetcher = stubWriter();
      const host = taskView({ task: claimed, record: record() });

      click(pen(host, "details"));
      choose(host, "Model", "standard");
      choose(host, "Effort", "high");
      await key("Enter", { ctrlKey: true });

      expect((await wrote(fetcher)).changes).toEqual({ model: "standard", effort: "high" });
    });
  });

  const labelled = {
    ...props().record!,
    labels: ["area-starpulse", "follow-up", "needs-review"],
    kind: "execute" as const,
    size: 5 as const,
    type: "story",
  };

  it("details: a row per field, area from its label, and no area label among the chips", () => {
    const host = taskView({ record: labelled });

    expect(inRail(host)).toEqual([
      ["kind", "execute"],
      ["size", "5"],
      ["area", "starpulse"],
      ["tier", "bug"],
      ["model", "standard"],
      ["effort", "high"],
      ["type", "story"],
      ["labels", "follow-upneeds-review"],
      ["milestone", "m-89"],
      ["created", "15m ago"],
    ]);
    expect([...host.querySelectorAll(".tvrail .props .chip")].map((c) => c.textContent)).toEqual([
      "follow-up",
      "needs-review",
    ]);
  });

  it("details: editing a field saves that field, beside the labels", async () => {
    const fetcher = stubWriter();
    const host = taskView({ record: labelled });

    click(pen(host, "details"));
    const size = q<HTMLSelectElement>(host, '.sec.on select[aria-label="Size"]')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(size, "8");
      size.dispatchEvent(new Event("change", { bubbles: true }));
    });
    click(q(host, 'button[aria-label="Remove follow-up"]'));
    typeLabel(host, "audit");
    await key("Enter", { ctrlKey: true });

    expect((await wrote(fetcher)).changes).toEqual({ size: 8, labels: ["area-starpulse", "needs-review", "audit"] });
  });

  it("details: the label rule shows as the label is typed, and an invalid one is neither added nor saved", async () => {
    const fetcher = stubWriter();
    const host = taskView({ record: labelled });

    click(pen(host, "details"));
    expect(q(host, ".rule")?.textContent).toBe("kebab-case · 3 words · 24 chars · no dates or ids");
    typeLabel(host, "TASK-12");
    expect(q(host, ".rule.err")?.textContent).toContain("not kebab-case");
    await key("Enter", { ctrlKey: true });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("label refused: the board's refusal text draws under Add label, not in the banner", async () => {
    const fetcher = vi.fn<typeof fetch>(
      async () =>
        new Response(JSON.stringify(spelled({ error: { message: 'label "audit" is not on the board\'s list' } })), {
          status: 409,
        }),
    );
    stubWrites(fetcher);
    const host = taskView({ record: labelled });

    click(pen(host, "details"));
    typeLabel(host, "audit");
    await key("Enter", { ctrlKey: true });

    expect(q(host, ".rule.err")?.textContent).toBe('label "audit" is not on the board\'s list');
    expect(q(host, ".editrefusal")).toBeNull();
    expect(q(host, ".fv.chips")?.className).toContain("bad");
    typeLabel(host, "audit-2");
    expect(q(host, ".rule.err")).toBeNull();
  });

  it("reads the task again on a stale edit, so the next save keeps the draft and writes over the task as it is now", async () => {
    const writes: { etag?: string; changes: object }[] = [];
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method !== "PATCH")
        return url.startsWith("/api/v1/tasks/")
          ? new Response(JSON.stringify(spelled(v1Detail(detailOf({ ...record, title: "Theirs" }, { etag: "e2" })))))
          : new Response("{}", { status: 404 });
      writes.push(JSON.parse(String(init.body)));
      return writes.length > 1
        ? new Response(JSON.stringify(spelled({ etag: "e3" })))
        : new Response(JSON.stringify(spelled({ error: { message: "stale", details: [{ reason: "STALE_EDIT" }] } })), {
            status: 409,
          });
    });
    const onSaved = vi.fn();
    const host = taskView({ record: { ...record, etag: "e1" }, onSaved });

    click(pen(host, "description"));
    type(q(host, '.sec.on textarea[aria-label="Description"]'), "mine");
    await key("Enter", { ctrlKey: true });
    await vi.waitFor(() => expect(host.textContent).toContain("changed since it was opened"));
    // the page takes the task as read, so a Cancel or a later re-read does not bring the older record back
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ title: "Theirs", etag: "e2" }), []);
    await key("Enter", { ctrlKey: true });

    expect(writes).toMatchObject([
      { etag: "e1", changes: { description: "mine" } },
      { etag: "e2", changes: { description: "mine" } },
    ]);
    expect(Object.keys(writes[1]!.changes)).toEqual(["description"]);
  });

  it("keeps another writer's checks, rows and removals when a stale checklist is saved again", async () => {
    const item = (n: number, text: string, checked = false) => ({ n, text, checked });
    const opened = ["Approve me", "Reword me", "They remove me", "I remove me", "They replace me"].map((text, i) =>
      item(i + 1, text),
    );
    // the board numbers a new row after the highest, so theirs takes the number of the last one they removed
    const theirs = [item(1, "Approve me", true), item(2, "Reword me", true), item(4, "I remove me"), item(5, "Theirs")];
    const writes: { changes: { acceptanceCriteria: object[] } }[] = [];
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (init?.method !== "PATCH")
        return url.startsWith("/api/v1/tasks/")
          ? new Response(
              JSON.stringify(spelled(v1Detail(detailOf({ ...record, acceptanceCriteria: theirs }, { etag: "e2" })))),
            )
          : new Response("{}", { status: 404 });
      writes.push(JSON.parse(String(init.body)));
      return writes.length > 1
        ? new Response(JSON.stringify(spelled({ etag: "e3" })))
        : new Response(JSON.stringify(spelled({ error: { message: "stale", details: [{ reason: "STALE_EDIT" }] } })), {
            status: 409,
          });
    });
    const host = taskView({ record: { ...record, acceptanceCriteria: opened, etag: "e1" } });

    click(pen(host, "acceptance criteria"));
    type(q(host, '.sec.on textarea[aria-label="Acceptance criteria #2"]'), "Reworded");
    type(q(host, '.sec.on textarea[aria-label="Acceptance criteria #5"]'), "Mine");
    click(strike(host, 4));
    type(why(host, "Why rewrite #2"), "Too vague");
    type(why(host, "Why strike #4"), "Not needed");
    type(why(host, "Why rewrite #5"), "Too narrow");
    await key("Enter", { ctrlKey: true });
    await vi.waitFor(() => expect(host.textContent).toContain("changed since it was opened"));
    await key("Enter", { ctrlKey: true });

    await vi.waitFor(() => expect(writes).toHaveLength(3));
    // theirs checked #2, which the board strikes only once a write has unchecked it
    expect(writes[1]!.changes.acceptanceCriteria).toEqual([
      item(1, "Approve me", true),
      item(2, "Reword me"),
      item(4, "I remove me"),
      item(5, "Theirs"),
    ]);
    expect(writes[2]!.changes.acceptanceCriteria).toEqual([
      item(1, "Approve me", true),
      { ...item(2, "~~Reword me~~ Too vague"), evidence: { to: { n: 6 } } },
      item(4, "~~I remove me~~ Not needed"),
      item(5, "Theirs"),
      { text: "Reworded", checked: false },
      { text: "Mine", checked: false },
    ]);
  });

  it("label refused: Enter adds a valid label as a chip and clears the input", () => {
    const host = taskView({ record: labelled });

    click(pen(host, "details"));
    const input = typeLabel(host, "audit");
    act(() => {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });

    expect(input.value).toBe("");
    expect([...host.querySelectorAll(".sec.on .chip")].map((c) => c.textContent?.replace("×", ""))).toEqual([
      "follow-up",
      "needs-review",
      "audit",
    ]);
  });

  it("cancels the open editor on Escape, and a second Escape closes the modal", async () => {
    const close = vi.fn();
    const host = taskView({ close });

    click(pen(host, "notes"));
    await key("Escape");
    expect(open(host)).toHaveLength(0);
    expect(close).not.toHaveBeenCalled();
    await key("Escape");
    expect(close).toHaveBeenCalledOnce();
  });

  it("closes on Escape when an earlier key listener redraws its host, handing it a new close, before it hears the key", async () => {
    const close = vi.fn();
    let redraw = () => {};
    function Host() {
      const [n, setN] = useState(0);
      useEffect(() => {
        redraw = () => flushSync(() => setN((c) => c + 1));
      }, []);
      return <TaskView {...props({ close: () => close(n) })} />;
    }
    const redrawFirst = () => redraw();
    addEventListener("keydown", redrawFirst);
    try {
      mount(<Host />);

      await key("Escape");

      expect(close).toHaveBeenCalledOnce();
    } finally {
      removeEventListener("keydown", redrawFirst);
    }
  });

  const box = (host: HTMLElement, n: number) =>
    q<HTMLInputElement>(host, `input[aria-label="Acceptance criteria #${n} done"]`);

  it("changes and writes nothing when a criterion's row or box is clicked in the read view, the box still showing its state", () => {
    const fetcher = stubWriter();
    const host = taskView();

    click(box(host, 2));
    click(q(host, "#ac2 .tx"));
    click(q(host, "#ac1"));

    expect(fetcher).not.toHaveBeenCalled();
    expect(open(host)).toHaveLength(0);
    expect([box(host, 1)!.checked, box(host, 2)!.checked]).toEqual([true, false]);
  });

  it("opens an evidence field under a criterion checked in its editor, none when unchecking, and writes it all on Ctrl+Enter", async () => {
    const fetcher = stubWriter();
    const host = taskView();

    click(pen(host, "acceptance criteria"));
    expect(q(host, ".evidence")).toBeNull();
    click(box(host, 2));
    expect(q(host, ".sec.on .evidence textarea")).toBeTruthy();
    click(box(host, 1));
    expect(host.querySelectorAll(".evidence")).toHaveLength(1);
    expect(fetcher).not.toHaveBeenCalled();
    type(q(host, ".sec.on .evidence textarea"), "lint passed on the head commit");
    await key("Enter", { ctrlKey: true });

    const sent = await wrote(fetcher);
    expect(sent.comment).toBe("AC #2: lint passed on the head commit");
    expect(Object.keys(sent.changes)).toEqual(["acceptanceCriteria"]);
    expect(sent.changes.acceptanceCriteria.map((c: { checked: boolean }) => c.checked)).toEqual([false, true]);
  });

  it("gives a criterion added in the editor no checkbox until it is saved and numbered", () => {
    const host = taskView();

    click(pen(host, "acceptance criteria"));
    click(q(host, ".sec.on .add"));

    expect(host.querySelectorAll(".sec.on .item input[type=checkbox]")).toHaveLength(2);
    expect(host.querySelectorAll(".sec.on .item")).toHaveLength(3);
  });

  it("refuses a Save with a newly checked criterion lacking evidence, and a Cancel or Escape discards every change", async () => {
    const fetcher = stubWriter();
    const host = taskView();

    click(pen(host, "acceptance criteria"));
    click(box(host, 2));
    await key("Enter", { ctrlKey: true });
    expect(fetcher).not.toHaveBeenCalled();
    expect(q(host, ".sec.on .evidence.missing")).toBeTruthy();

    await key("Escape");
    expect(open(host)).toHaveLength(0);
    expect(box(host, 2)!.checked).toBe(false);

    click(pen(host, "acceptance criteria"));
    click(box(host, 1));
    click([...host.querySelectorAll(".sec.on button")].find((b) => b.textContent === "Cancel") ?? null);
    expect(box(host, 1)!.checked).toBe(true);
    expect(fetcher).not.toHaveBeenCalled();
  });

  const word = { n: 1, text: "Cards redraw", checked: false, proof: "word" as const };
  const signOff = { n: 2, text: "The fade is approved", checked: false, proof: "sign-off" as const };
  const cut = { n: 3, text: "~~An old gate~~ Out of scope", checked: false, proof: "word" as const };
  const criteria = () => taskView({ record: { ...record, acceptanceCriteria: [word, signOff, cut] } });

  it.each([word, signOff])(
    "strikes saved $proof criterion #$n with a reason, and a second ✕ takes it back",
    async (item) => {
      const fetcher = stubWriter();
      const host = criteria();
      click(pen(host, "acceptance criteria"));
      const field = () => q(host, `.sec.on textarea[aria-label="Acceptance criteria #${item.n}"]`);

      click(strike(host, item.n));
      expect(q(host, ".sec.on .tx.cut")?.textContent).toBe(item.text);
      expect(field()).toBeNull();
      expect(document.activeElement).toBe(why(host, `Why strike #${item.n}`));

      click(q(host, `.sec.on button[aria-label="Keep Acceptance criteria #${item.n}"]`));
      expect(field()).toBeTruthy();
      expect(q(host, ".sec.on .evidence")).toBeNull();

      click(strike(host, item.n));
      type(why(host, `Why strike #${item.n}`), "No longer wanted");
      await key("Enter", { ctrlKey: true });

      const sent = (await wrote(fetcher)).changes.acceptanceCriteria;
      expect(sent).toHaveLength(3);
      expect(sent[item.n - 1]).toEqual({ ...item, text: `~~${item.text}~~ No longer wanted` });
    },
  );

  it("asks why a saved criterion's text changed, and one save strikes the old wording and adds the new", async () => {
    const fetcher = stubWriter();
    const host = criteria();
    click(pen(host, "acceptance criteria"));

    type(q(host, '.sec.on textarea[aria-label="Acceptance criteria #2"]'), "The slide is approved");
    type(why(host, "Why rewrite #2"), "The fade was cut");
    await key("Enter", { ctrlKey: true });

    expect((await wrote(fetcher)).changes.acceptanceCriteria).toEqual([
      word,
      { ...signOff, text: "~~The fade is approved~~ The fade was cut", evidence: { to: { n: 4 } } },
      cut,
      { text: "The slide is approved", checked: false, proof: "sign-off" },
    ]);
  });

  it("marks only the reason left empty, and sends nothing", async () => {
    const fetcher = stubWriter();
    const host = criteria();
    click(pen(host, "acceptance criteria"));
    click(strike(host, 1));
    type(q(host, '.sec.on textarea[aria-label="Acceptance criteria #2"]'), "The slide is approved");
    type(why(host, "Why rewrite #2"), "The fade was cut");
    act(() => (document.activeElement as HTMLElement).blur());

    await key("Enter", { ctrlKey: true });

    expect(fetcher).not.toHaveBeenCalled();
    expect([...host.querySelectorAll(".sec.on .evidence.missing")].map((l) => l.textContent)).toEqual([
      "Why strike #1",
    ]);
    expect(q(host, ".sec.on .bad")).toBeNull();
    expect(document.activeElement).toBe(why(host, "Why strike #1"));
  });

  it("draws a criterion already struck as plain text with no ✕", () => {
    const host = criteria();
    click(pen(host, "acceptance criteria"));

    const row = host.querySelectorAll(".sec.on .item")[2];
    expect(row.querySelector(".tx.cut")?.textContent).toBe("An old gate");
    expect(row.querySelector("textarea, button")).toBeNull();
    const drawn = row.querySelector<HTMLInputElement>('input[aria-label="Acceptance criteria #3 struck"]')!;
    expect([drawn.disabled, drawn.indeterminate]).toEqual([true, true]);
  });
});
