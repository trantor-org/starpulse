// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyTaskRecord, type KanbanTask } from "./kanbanModel";
import { TaskView } from "./TaskView";
import { card, props, record, task } from "../../tests/taskViewFixtures";

const SOURCE = "incident.ci.wedged";
const PARK = { kind: "incident" as const, source: SOURCE };
const PARKED = "Waiting on TASK-7: incident.ci.wedged reaches this task; it is released when TASK-7 is Done.";

afterEach(() => vi.unstubAllGlobals());

/** The dialog once every read it starts has answered, with `reads` answering each task's query. */
async function mounted(over: Partial<Parameters<typeof TaskView>[0]>, reads: Record<string, object>): Promise<HTMLElement> {
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: { body?: string }) => {
    const { query, variables } = JSON.parse(init?.body ?? "{}");
    const answer = reads[variables?.id];
    const field = /\{ (record|incident) /.exec(`${query} `)?.[1];
    return { ok: Boolean(answer && field), json: async () => ({ data: { task: field ? { [field]: (answer as Record<string, unknown>)[field] ?? null } : null } }) };
  }));
  const host = document.createElement("div"), root = createRoot(host);
  await act(async () => {
    root.render(<TaskView {...props(over)} />);
    await new Promise((done) => setTimeout(done));
  });
  await act(async () => { await new Promise((done) => setTimeout(done)); });
  const drawn = host.cloneNode(true) as HTMLElement;
  act(() => root.unmount());
  return drawn;
}

const section = (host: HTMLElement, name: string) => [...host.querySelectorAll(".tvrail .sec")].find((s) => s.querySelector(".sh .t")?.textContent === name);

describe("a task record's incident parks", () => {
  it("reach the card from the record, so a task off the snapshot keeps them", () => {
    const applied = applyTaskRecord(task, { ...record, dependencyKinds: { "TASK-7": PARK } });

    expect(applied.parks).toEqual([{ id: "TASK-7", source: SOURCE }]);
    expect(applyTaskRecord(applied, record).parks).toEqual([]);
  });
});

describe("a parked task's dialog after its incident's owner is Done", () => {
  const owner = card("TASK-7", "done", { title: "Unwedge CI", labels: ["incident"] });
  const parked: KanbanTask = { ...task, dependencies: [], parks: [{ id: "TASK-7", source: SOURCE }] };

  it("names the incident and its owner apart from what it depends on, and keeps the park in its history", () => {
    const comments = [{ author: "task-actor", created: "2026-12-12 09:00", text: PARKED }];
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<TaskView {...props({ task: parked, tasks: [owner, parked], record: { ...record, dependencies: [], comments, dependencyKinds: { "TASK-7": PARK } } })} />);

    const deps = section(host, "Dependencies")!;
    expect(deps.textContent).toContain(`⚡ Parked by ${SOURCE}`);
    expect(deps.textContent).not.toContain("Depends on");
    expect(deps.querySelector("button.dep")!.textContent).toBe("TASK-7⚡ Unwedge CIDone");
    expect(host.querySelector("#comments")!.textContent).toContain(PARKED);
  });

  it("reads an archived owner from its record", async () => {
    const host = await mounted({ task: parked, tasks: [parked] }, { "TASK-7": { record: { ...record, title: "Unwedge CI", status: "Done", labels: ["incident"] } } });

    expect(section(host, "Dependencies")!.querySelector("button.dep")!.textContent).toBe("TASK-7⚡ Unwedge CIDone");
  });
});

describe("an incident owner's dialog", () => {
  const owner: KanbanTask = { ...task, id: "TASK-7", labels: ["incident"], dependencies: [] };
  const parked = Array.from({ length: 8 }, (_, i) => card(`TASK-${101 + i}`, "waiting", { dependencies: ["TASK-7"], labels: i === 0 ? ["incident"] : [] }));
  const incident = {
    source: SOURCE, openedAt: 500, finders: ["claude:0a1b2c3d-0000", "codex:9f8e"], kinds: ["execute"], areas: ["ci"], failingPull: true,
    fixPulls: ["https://github.com/o/r/pull/31"], parked: [...parked, card("TASK-200", "done")].map((t) => ({ key: t.id })),
  };

  it("lists the incident and every task it parked, nested incident owners marked", async () => {
    const reads = { "TASK-7": { incident, record }, "TASK-200": { record: { ...record, title: "Long done", status: "Done", labels: [] } } };
    const host = await mounted({ task: owner, tasks: [owner, ...parked] }, reads);

    const found = section(host, "Incident")!;
    for (const text of [SOURCE, "claude:0a1b2c3d-0000", "codex:9f8e", "execute", "ci", "failing pull requests only"]) expect(found.textContent).toContain(text);
    expect(found.querySelector('a[href="https://github.com/o/r/pull/31"]')!.textContent).toContain("o/r#31");
    expect([...found.querySelectorAll(".dep .id")].map((id) => id.textContent)).toEqual(incident.parked.map((ref) => ref.key));
    expect([...found.querySelectorAll(".dep .tt")].slice(0, 2).map((t) => t.textContent)).toEqual(["⚡ title TASK-101", "title TASK-102"]);
    expect(found.textContent).toContain("Long done");
  });

  it("draws no Incident section on a task that owns none", async () => {
    const host = await mounted({ task: { ...owner, labels: [] } }, { "TASK-7": { incident } });

    expect(section(host, "Incident")).toBeUndefined();
  });
});
