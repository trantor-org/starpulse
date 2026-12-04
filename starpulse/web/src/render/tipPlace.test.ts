import { describe, expect, it } from "vitest";
import { placeTip } from "./tipPlace";

const win = { width: 360, height: 640 };

describe("hover card placement", () => {
  it("keeps a card flipped left of the pointer at or inside the left edge", () => {
    expect(placeTip({ x: 120, y: 100 }, { width: 340, height: 80 }, win, 0).left).toBe(0);
  });

  it("keeps a card flipped above the pointer at or inside the top edge", () => {
    expect(placeTip({ x: 10, y: 300 }, { width: 100, height: 400 }, win, 0).top).toBe(0);
  });
});
