// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Kept } from "../../shared/Kept";
import type { DagData } from "./dagsModel";
import { jobsData } from "../../tests/jobsFixtures";
import { Dags } from "./Dags";

const running = {
  id: "row",
  runId: "r1",
  status: "RUNNING" as const,
  startedOn: "1970-01-01T00:55:00Z",
  step: "fix",
  stepStartedOn: "",
  steps: { fix: "RUNNING" as const },
};
const data: DagData = jobsData({
  now: 3600,
  dags: [
    {
      id: "row",
      name: "runs/deploy",
      status: "SUCCEEDED",
      runId: "",
      startedOn: "",
      finishedOn: "",
      schedule: [],
      rerun: null,
      startUrl: "",
      steps: [{ name: "fix", depends: [], status: "SUCCEEDED", kind: null, precondition: null, lock: null, last: [] }],
      pool: "",
      active: [running],
    },
  ],
  domains: [{ name: "Ops", dags: [{ name: "runs/deploy" }] }],
});

let host: HTMLDivElement, root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
});

const last = () => host.querySelector(".num")?.textContent;

describe("the DAGs view when it is left", () => {
  it("stops counting a run's seconds, and counts them again once it is shown and live", async () => {
    const draw = (on: boolean) =>
      act(async () =>
        root.render(
          <Kept on={on}>
            <Dags data={data} />
          </Kept>,
        ),
      );
    await draw(true);
    const before = last();
    await act(async () => void vi.advanceTimersByTime(3_000));
    expect(last()).not.toBe(before);
    await draw(false);
    const left = last();
    await act(async () => void vi.advanceTimersByTime(10_000));
    expect(last()).toBe(left);
    await draw(true);
    await act(async () => void vi.advanceTimersByTime(50)); // the frames before a view shown again is live
    await act(async () => void vi.advanceTimersByTime(3_000));
    expect(last()).not.toBe(left);
  });
});
