// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { DagData } from "./dagsModel";
import { jobsData } from "../../tests/jobsFixtures";
import { Dags } from "./Dags";
import type { Dag, Machine } from "../../api";

const dag = (name: string): Dag => ({
  id: "row",
  name,
  status: "SUCCEEDED",
  runId: "",
  startedOn: "1970-01-01T00:09:00Z",
  finishedOn: "1970-01-01T00:10:00Z",
  schedule: [],
  rerun: null,
  startUrl: "",
  pool: "runs/main",
  steps: [{ name: "scan", depends: [], status: "SUCCEEDED", kind: null, precondition: null, lock: null, last: [] }],
});
const state = (id: string, name: string) => ({ id, name, initial: false, final: false });
const board: Machine = {
  states: [state("backlog", "Backlog"), state("ready", "Ready"), state("review", "Review")],
  transitions: [
    { source: "backlog", target: "ready", event: "task_ready" },
    { source: "ready", target: "review", event: "pr_opened" },
  ],
  writers: { pr_opened: [{ actor: "runs/pr-watch", trigger: "schedule" }] },
  dagActors: ["runs/pr-watch", "runs/reaper"],
  launches: { "runs/triage": { skill: "triaging", machine: "" } },
};
const data: DagData = jobsData({
  now: 3600,
  dags: [dag("runs/pr-watch"), dag("runs/reaper"), dag("runs/triage"), dag("runs/cued")],
  domains: [
    { name: "Board", dags: ["runs/pr-watch", "runs/reaper", "runs/triage", "runs/cued"].map((name) => ({ name })) },
  ],
  pools: [{ name: "runs/main", cap: 2, running: 0, queued: 0 }],
  cues: [
    { dag: "runs/pr-watch", event: "task_ready", state: "ready", on: "a push to main" },
    { dag: "runs/cued", event: "ghost", state: "ready", on: "never" },
  ],
  flows: [{ name: "board", machine: board }],
});

let host: HTMLDivElement, root: Root;
const q = <T extends Element>(sel: string) => host.querySelector<T>(sel);
const all = (sel: string) => [...host.querySelectorAll<HTMLElement>(sel)];
const row = (n: string) => all("#stage .drow").find((r) => r.querySelector(".nm")!.textContent === n)!;
const click = (el: Element) =>
  act(async () => {
    (el as HTMLElement).click();
  });
const draw = () => act(async () => root.render(<Dags data={data} />));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("a Board tie in a DAG's popup", () => {
  it("is a plain chip for every DAG, linking nowhere", async () => {
    await draw();
    for (const name of ["pr-watch", "triage", "reaper", "cued"]) {
      await click(row(name));
      expect(q(".dgm .tierow .tie")).not.toBeNull();
      expect(q(".dgm .tierow a")).toBeNull();
      await act(async () => {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      });
    }
  });
});
