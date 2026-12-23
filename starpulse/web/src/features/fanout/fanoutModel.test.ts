import { describe, expect, it } from "vitest";
import { poolRows } from "./fanoutModel";
import type { Pool } from "../../api";

const pool = (name: string, cap: number, running: number, queued = 0): Pool => ({ name, cap, running, queued });

describe("the navigator's pool rows", () => {
  it("writes each pool's running count against its cap", () => {
    const [row] = poolRows([pool("temporal/deliver", 32, 5)]);

    expect(row).toMatchObject({ label: "deliver", count: "5/32", queued: "", full: false, busy: true });
    expect(row.pct).toBeCloseTo(15.625);
  });

  it("adds the queued runs as +q and nothing when none wait", () => {
    const rows = poolRows([pool("temporal/deliver", 32, 32, 6), pool("temporal/default", 2, 1)]);

    expect(rows.map((r) => r.queued)).toEqual(["+6", ""]);
  });

  it("is full, and so red, once the pool runs its cap, and only then", () => {
    const rows = poolRows([
      pool("temporal/deliver", 32, 32),
      pool("temporal/models", 1, 1),
      pool("temporal/gpu-1", 1, 0),
      pool("temporal/default", 2, 1),
    ]);

    expect(rows.map((r) => r.full)).toEqual([true, true, false, false]);
    expect(rows.map((r) => r.pct)).toEqual([100, 100, 0, 50]);
  });

  it("is idle, with no colour, while nothing runs", () => {
    expect(poolRows([pool("temporal/models", 1, 0)])[0]).toMatchObject({ busy: false, full: false, count: "0/1" });
  });

  it("draws a pool with no cap as empty rather than dividing by zero", () => {
    expect(poolRows([pool("temporal/paused", 0, 0)])[0]).toMatchObject({ pct: 0, full: false });
  });

  it("names a pool by its bare name unless another instance runs one by it", () => {
    expect(poolRows([pool("temporal/deliver", 32, 0), pool("other/default", 2, 0)]).map((r) => r.label)).toEqual([
      "deliver",
      "default",
    ]);
    expect(poolRows([pool("temporal/default", 2, 0), pool("other/default", 2, 0)]).map((r) => r.label)).toEqual([
      "temporal/default",
      "other/default",
    ]);
  });

  it("lists no row when the adapter reports no pools", () => {
    expect(poolRows(undefined)).toEqual([]);
    expect(poolRows([])).toEqual([]);
  });
});
