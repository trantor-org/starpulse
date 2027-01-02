// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Dag } from "../../api";
import { jobsData, type JobsSpec } from "../../tests/jobsFixtures";
import { Dags } from "./Dags";

const dag = (name: string, status: Dag["status"] = "SUCCEEDED"): Dag => ({
  id: "row",
  name,
  status,
  runId: "",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: [{ name: "scan", depends: [], status: "SUCCEEDED", kind: null, precondition: null, lock: null, last: [] }],
  pool: "",
});
const dags = [dag("runs/job-0", "RUNNING"), dag("runs/job-1"), dag("runs/job-2")];
const spec: JobsSpec = { now: 3600, dags, domains: [{ name: "Ops", dags: dags.map((d) => ({ name: d.name })) }] };

let host: HTMLDivElement, root: Root;
const phone = (narrow: boolean) =>
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: narrow && query === "(max-width: 900px)",
    addEventListener() {},
    removeEventListener() {},
  }));
const place = (name: string) => {
  const el = host.querySelector<HTMLElement>(`.drow[data-dag="${name}"]`)!;
  return ["--c", "--hs", "--s"].map((k) => el.style.getPropertyValue(k)).join(" ");
};
const draw = () => act(async () => root.render(<Dags data={jobsData(spec)} />));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  document.documentElement.style.removeProperty("--fs");
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

describe("the DAGs view's panes by width", () => {
  it("sets Idle beside Processing above 900px, both from the top", async () => {
    phone(false);
    await draw();
    expect(place("runs/job-0")).toBe("0 1 0");
    expect(place("runs/job-1")).toBe("1 1 0");
    expect(host.querySelector("#stage .dstage")!.classList.contains("stack")).toBe(false);
  });

  it("stacks Idle under Processing at 900px and narrower, one header slot lower", async () => {
    phone(true);
    await draw();
    expect(place("runs/job-0")).toBe("0 1 0");
    expect(place("runs/job-1")).toBe("0 2 1");
    expect(place("runs/job-2")).toBe("0 2 2");
    expect(host.querySelector("#stage .dstage")!.classList.contains("stack")).toBe(true);
  });

  it("stacks them too when the page is too narrow for both panes' columns at the text size, and reads the size again when it changes", async () => {
    phone(false);
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get");
    const stacked = () => host.querySelector("#stage .dstage")!.classList.contains("stack");
    width.mockReturnValue(1200);
    await draw();
    expect(stacked()).toBe(true);
    // a 1920px window's page: side by side there, the Steps column would shrink its graphs past reading
    width.mockReturnValue(1630);
    await act(async () => window.dispatchEvent(new Event("resize")));
    await act(async () => void document.documentElement.style.setProperty("--fs", "1"));
    expect(stacked()).toBe(true);
    width.mockReturnValue(1900);
    await act(async () => window.dispatchEvent(new Event("resize")));
    await act(async () => void document.documentElement.style.setProperty("--fs", "1.5"));
    expect(stacked()).toBe(true);
    await act(async () => void document.documentElement.style.setProperty("--fs", "1"));
    expect(stacked()).toBe(false);
    width.mockRestore();
    document.documentElement.style.removeProperty("--fs");
  });

  it("sets the rows two lines high when the stacked stage is narrower than one pane's columns, and not when it holds them", async () => {
    phone(false);
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get");
    const compact = () => host.querySelector("#stage .dstage")!.classList.contains("compact");
    const widths = (page: number, stage: number) =>
      width.mockImplementation(function (this: HTMLElement) {
        return this.id === "dg" ? page : stage;
      });
    widths(1024, 484);
    await draw();
    expect(compact()).toBe(true);
    widths(1024, 1000);
    await act(async () => window.dispatchEvent(new Event("resize")));
    await act(async () => void document.documentElement.style.setProperty("--fs", "1.01"));
    expect(compact()).toBe(false);
    widths(1900, 484);
    await act(async () => void document.documentElement.style.setProperty("--fs", "1"));
    expect(compact()).toBe(false);
    width.mockRestore();
    document.documentElement.style.removeProperty("--fs");
  });

  it("sets the rows two lines high on a phone", async () => {
    phone(true);
    await draw();
    expect(host.querySelector("#stage .dstage")!.classList.contains("compact")).toBe(true);
  });

  it("keeps a slot for the empty Processing pane's hint, so Idle starts below it", async () => {
    phone(true);
    await act(async () => root.render(<Dags data={jobsData({ ...spec, dags: [dag("runs/job-0")] })} />));
    expect(host.querySelector(".phint")!.textContent).toBe("Nothing is running");
    expect(place("runs/job-0")).toBe("0 2 1");
  });
});
