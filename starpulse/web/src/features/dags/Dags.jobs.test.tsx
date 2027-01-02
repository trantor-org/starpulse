// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { jobsData, serveJobs, type JobsSpec } from "../../tests/jobsFixtures";
import { Dags } from "./Dags";
import type { Dag, RunStatus } from "../../api";

const job = (name: string, status: RunStatus, over: Partial<Dag> = {}): Dag => ({
  id: "row",
  name,
  status,
  runId: "",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: [],
  ...over,
});
// the notes and runs below are what the server's job reads build from the jobs
const run = (key: string, status: RunStatus, line: string, startedOn: number, endedOn: number | null, url: string) => ({
  id: key,
  key,
  status,
  line,
  url,
  live: endedOn === null,
  startedOn,
  endedOn,
});
const spec: JobsSpec = {
  now: 3600,
  rows: {
    "temporal/task_lifecycle": { note: "TASK-9 · ci_head · attempt 2 · ci_head exited 2" },
    "temporal/task_phases": { note: "failed TASK-8 · park_task · attempt 3 · park exited 4" },
  },
  detail: {
    "temporal/task_phases": {
      runs: [run("r0", "FAILED", "TASK-8 · park_task · attempt 3 · park exited 4", 0, 1800, "http://t/r0")],
    },
    "woodpecker/pull_request": {
      runs: [
        run("31", "RUNNING", "TASK-13936 · #9052 · abcdef0 · tests", 3300, null, "http://ci/repos/1/pipeline/31"),
        run(
          "30",
          "FAILED",
          "TASK-12440 · #9050 · 1152cc2 · tests · step tests exited 2",
          1200,
          1800,
          "http://ci/repos/1/pipeline/30",
        ),
        run("29", "SUCCEEDED", "0000000", 600, 840, "http://ci/repos/1/pipeline/29"),
      ],
    },
    "woodpecker/push": { runs: [run("40", "SUCCEEDED", "1234567", 2400, 2520, "http://ci/repos/1/pipeline/40")] },
  },
  dags: [
    job("temporal/task_lifecycle", "RUNNING", {
      runId: "r1",
      startedOn: "1970-01-01T00:50:00Z",
      active: [
        {
          id: "row",
          runId: "r1",
          status: "RUNNING",
          startedOn: "1970-01-01T00:50:00Z",
          step: "ci_head",
          stepStartedOn: "",
          steps: { ci_head: "RUNNING" },
          taskId: "TASK-9",
          attempt: 2,
          failure: "ci_head exited 2",
        },
      ],
    }),
    job("temporal/task_phases", "SUCCEEDED", {
      failed: [
        {
          id: "row",
          runId: "r0",
          taskId: "TASK-8",
          url: "http://t/r0",
          status: "FAILED",
          startedOn: "",
          finishedOn: "1970-01-01T00:30:00Z",
          params: {},
          steps: { park_taskId: "FAILED" },
          attempt: 3,
          failure: "park exited 4",
        },
      ],
    }),
    job("temporal/AlertInvestigationWorkflow", "NOT_STARTED"),
    job("woodpecker/pull_request", "FAILED", {
      runId: "30",
      startedOn: "1970-01-01T00:20:00Z",
      finishedOn: "1970-01-01T00:30:00Z",
      active: [
        {
          id: "row",
          runId: "31",
          url: "http://ci/repos/1/pipeline/31",
          status: "RUNNING",
          startedOn: "1970-01-01T00:55:00Z",
          step: "tests",
          stepStartedOn: "",
          steps: { tests: "RUNNING" },
          taskId: "TASK-13936",
          pr: 9052,
          commit: "abcdef0123456789",
          attempt: null,
          failure: null,
        },
      ],
      closed: [
        {
          id: "row",
          runId: "30",
          url: "http://ci/repos/1/pipeline/30",
          status: "FAILED",
          startedOn: "1970-01-01T00:20:00Z",
          finishedOn: "1970-01-01T00:30:00Z",
          params: {},
          steps: { tests: "FAILED" },
          taskId: "TASK-12440",
          pr: 9050,
          commit: "1152cc200628",
          attempt: null,
          failure: "step tests exited 2",
        },
        {
          id: "row",
          runId: "29",
          url: "http://ci/repos/1/pipeline/29",
          status: "SUCCEEDED",
          startedOn: "1970-01-01T00:10:00Z",
          finishedOn: "1970-01-01T00:14:00Z",
          params: {},
          steps: {},
          taskId: null,
          pr: null,
          commit: "0000000ffff",
          attempt: null,
          failure: null,
        },
      ],
    }),
    job("woodpecker/push", "SUCCEEDED", {
      closed: [
        {
          id: "row",
          runId: "40",
          url: "http://ci/repos/1/pipeline/40",
          status: "SUCCEEDED",
          startedOn: "1970-01-01T00:40:00Z",
          finishedOn: "1970-01-01T00:42:00Z",
          params: {},
          steps: {},
          taskId: null,
          pr: null,
          commit: "1234567ffff",
          attempt: null,
          failure: null,
        },
      ],
    }),
  ],
};
const data = jobsData(spec);

let host: HTMLDivElement, root: Root;
const draw = async () => {
  await act(async () => root.render(<Dags data={data} />));
};
const row = (n: string) => [...host.querySelectorAll<HTMLElement>("#stage .drow")].find((r) => r.dataset.dag === n)!;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  vi.stubGlobal("fetch", serveJobs(spec));
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("a Temporal job in the Jobs view", () => {
  it("shows the running job's task, activity, attempt and last failure on its row", async () => {
    await draw();
    expect(row("temporal/task_lifecycle").querySelector(".sub")!.textContent).toBe(
      "TASK-9 · ci_head · attempt 2 · ci_head exited 2",
    );
  });

  it("shows a job's newest failed run on its row while it is not running, and the default line when it has none", async () => {
    await draw();
    expect(row("temporal/task_phases").querySelector(".sub")!.textContent).toBe(
      "failed TASK-8 · park_task · attempt 3 · park exited 4",
    );
    expect(row("temporal/AlertInvestigationWorkflow").querySelector(".sub")!.textContent).toBe("manual · no pool");
  });

  it("lists its running and failed runs in the modal", async () => {
    await draw();
    await act(async () => {
      row("temporal/task_phases").click();
    });
    const runs = host.querySelector(".dgm")!.textContent!;
    expect(runs).toContain("TASK-8 · park_task · attempt 3 · park exited 4");
    expect(host.querySelector(".dgm .bad")!.textContent).toBe("failed");
  });
});

describe("a Woodpecker job in the Jobs view", () => {
  const lines = () => [...host.querySelectorAll<HTMLElement>(".dgm .runs .k")].map((x) => x.textContent);
  const open = async () => {
    await draw();
    await act(async () => {
      row("woodpecker/pull_request").click();
    });
  };

  it("lists its running and closed pipelines in the modal with status, task, pull request, commit, duration and a link", async () => {
    await open();
    expect(lines()).toEqual([
      "running TASK-13936 · #9052 · abcdef0 · tests · 5m 0s · run ↗",
      "failed TASK-12440 · #9050 · 1152cc2 · tests · step tests exited 2 · 10m 0s · run ↗",
      "succeeded 0000000 · 4m 0s · run ↗",
    ]);
    expect([...host.querySelectorAll<HTMLAnchorElement>(".dgm .runs a")].map((a) => a.getAttribute("href"))).toEqual([
      "http://ci/repos/1/pipeline/31",
      "http://ci/repos/1/pipeline/30",
      "http://ci/repos/1/pipeline/29",
    ]);
  });

  it("lists the succeeded pipelines of a job that never failed, which the failed list leaves out", async () => {
    await draw();
    await act(async () => {
      row("woodpecker/push").click();
    });
    expect(lines()).toEqual(["succeeded 1234567 · 2m 0s · run ↗"]);
  });

  it("still draws the other jobs when a source reports no jobs", async () => {
    await act(async () =>
      root.render(
        <Dags data={jobsData({ ...spec, dags: spec.dags.filter((d) => !d.name.startsWith("woodpecker/")) })} />,
      ),
    );
    expect(row("temporal/task_lifecycle")).toBeDefined();
    expect(row("woodpecker/pull_request")).toBeUndefined();
  });
});
