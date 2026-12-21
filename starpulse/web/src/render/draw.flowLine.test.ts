import { describe, expect, it } from "vitest";
import { drawing } from "./draw";

/** A canvas that keeps the dash offset each flow line leaves behind. */
function recordingCanvas() {
  const ctx = { lineDashOffset: 0, setLineDash() {}, createLinearGradient: () => ({ addColorStop() {} }) };
  return ctx as unknown as CanvasRenderingContext2D;
}

const a = { x: 0, y: 0, color: "#4f9cff" };
const b = { x: 100, y: 40, color: "#ff8a4f" };

const offsets = (lit: boolean) =>
  [0, 1.3, 7.9].map((clock) => {
    const cx = recordingCanvas();
    cx.lineDashOffset = 3; // a dashed stroke drawn before it leaves its offset behind
    drawing({ cx, K: 1.4, ZS: 1, clock, scale: 100, hover: null }).flowLine(a, b, 0.5, 0.2, undefined, lit);
    return cx.lineDashOffset;
  });

describe("flowLine", () => {
  it("holds an unlit line's dashes in place as the ambient clock runs", () => {
    expect(offsets(false)).toEqual([0, 0, 0]);
  });

  it("moves a lit line's dashes toward its target as the ambient clock runs", () => {
    const [o0, o1, o2] = offsets(true);
    expect(o0).toBeCloseTo(0);
    expect(o1).toBeLessThan(o0); // a falling offset carries the dash pattern along the path, from `a` toward `b`
    expect(o2).toBeLessThan(o1);
  });
});
