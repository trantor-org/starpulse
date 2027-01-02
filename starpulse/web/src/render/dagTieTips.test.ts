import { describe, expect, it } from "vitest";
import { lastRunText, pivotTip, tieStatus, tieTip, type TipSky } from "./dagTieTips";
import type { Anchor, Orbiter } from "./dagTies";
import type { Dag } from "../api";

const dag = (name: string, status: Dag["status"]): Dag => ({
  id: "row",
  name,
  status,
  runId: "r",
  startedOn: "",
  finishedOn: "",
  schedule: [],
  rerun: null,
  startUrl: "",
  steps: [],
});
const sky = {
  dagBy: {
    "temporal/main-follow": { ...dag("temporal/main-follow", "RUNNING"), finishedOn: "2026-10-07T16:12:00Z" },
    "temporal/apply-on-merge": dag("temporal/apply-on-merge", "FAILED"),
    "temporal/backlog-sweep": dag("temporal/backlog-sweep", "SUCCEEDED"),
  },
  cues: [{ dag: "temporal/apply-on-merge", event: "MERGED", on: "each merge", resolves: "forced", state: "done" }],
  board: { machine: { transitions: [{ source: "review", target: "done", event: "MERGED" }] } },
} as unknown as TipSky;
const anchor = (kind: Anchor["kind"], event: string) => ({ kind, event, state: "done" }) as Anchor;
const orb = (name: string, ...anchors: Anchor[]) =>
  ({ dag: `temporal/${name}`, label: name, anchors, primary: anchors[0], subs: [] }) as unknown as Orbiter;
const stateName = (id: string) => ({ done: "Done" })[id as "done"] ?? id;
const plain = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

describe("a tied DAG's status", () => {
  it("is running while it runs, failed · unresolved after a failed run, and its status otherwise", () => {
    expect(
      [
        sky.dagBy["temporal/main-follow"],
        sky.dagBy["temporal/apply-on-merge"],
        sky.dagBy["temporal/backlog-sweep"],
      ].map(tieStatus),
    ).toEqual(["running", "failed · unresolved", "succeeded"]);
    expect(tieStatus(undefined)).toBe("");
  });
});

describe("a hangar's tooltip", () => {
  const html = pivotTip(
    {
      state: "done",
      orbs: [orb("main-follow", anchor("write", "MERGED")), orb("apply-on-merge", anchor("cue", "MERGED"))],
    },
    { sky, stateName },
  );

  it("heads the card with the state its DAGs act on and offers no click", () => {
    expect(plain(html)).toContain("DAGs that act on Done DAGs · Done");
    expect(plain(html)).not.toContain("click");
  });

  it("names each DAG with its status and whether it writes or is cued", () => {
    expect(plain(html)).toContain("main-follow writes MERGED · running");
    expect(plain(html)).toContain("apply-on-merge cued by MERGED · failed · unresolved");
  });
});

describe("an orbiter's tooltip", () => {
  const ctx = { sky, stateName, last: () => "" };

  it("names its DAG's status and the transitions it writes", () => {
    const html = plain(tieTip(orb("main-follow", anchor("write", "MERGED")), ctx));
    expect(html).toContain("DAG tied to the Board · running");
    expect(html).toContain("writes MERGED review → Done");
  });

  it("names the event a cued DAG runs on and claims no clearing rule", () => {
    const html = plain(tieTip(orb("apply-on-merge", anchor("cue", "MERGED")), ctx));
    expect(html).toContain("failed · unresolved");
    expect(html).toContain("cued by MERGED");
    expect(html).not.toContain("clears");
  });

  it("names the machine it writes the states of and its last run", () => {
    const o = {
      ...orb("main-follow", anchor("write", "MERGED")),
      subs: [{ flow: "investigating", x: 0, y: 0 }],
    } as Orbiter;
    const html = plain(tieTip(o, { ...ctx, last: () => "last run 09:12 MST" }));
    expect(html).toContain("writes the states of investigating");
    expect(html).toContain("last run 09:12 MST");
  });

  it("names the date of a last run older than today, in Arizona days, and only the time of today's", () => {
    const at = (iso: string) => Date.parse(iso) / 1000,
      now = at("2026-10-07T20:00:00Z");
    const card = (ran: string) =>
      plain(
        tieTip(orb("main-follow", anchor("write", "MERGED")), { ...ctx, last: () => lastRunText(at(ran), now, "24") }),
      );
    expect(card("2026-10-07T16:12:00Z")).toContain("last run 09:12 MST");
    expect(card("2026-10-04T16:12:00Z")).toContain("last run Oct 4, 09:12 MST");
    expect(card("2026-10-07T06:59:00Z")).toContain("last run Oct 6, 23:59 MST"); // the same UTC day as now
  });

  it("escapes a DAG name", () => {
    expect(tieTip({ ...orb("x", anchor("write", "MERGED")), dag: "temporal/<b>" } as Orbiter, ctx)).toContain(
      "temporal/&lt;b&gt;",
    );
  });
});
