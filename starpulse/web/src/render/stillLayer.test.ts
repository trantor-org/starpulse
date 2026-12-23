// A picture that holds is drawn once and pasted: what lands on the canvas at each draw is either the paint itself or the saved copy.
import { describe, expect, it } from "vitest";
import { stillLayer } from "./stillLayer";

function rig() {
  const log: string[] = [];
  const ctx = (name: string, canvas: { width: number; height: number }) =>
    ({
      canvas,
      save() {},
      restore() {},
      setTransform() {},
      getTransform: () => ({}),
      drawImage: () => log.push(`paste on ${name}`),
      name,
    }) as unknown as CanvasRenderingContext2D & { name: string };
  const main = ctx("screen", { width: 800, height: 600 });
  const copy = { width: 0, height: 0, getContext: () => saved };
  const saved = ctx("copy", copy);
  const layer = stillLayer(main, () => copy as unknown as HTMLCanvasElement);
  const draw = (...key: unknown[]) => {
    log.length = 0;
    layer.draw(key, (into) => log.push(`paint on ${(into as typeof main).name}`));
    return [...log];
  };
  return { layer, draw, copy, main };
}

describe("stillLayer", () => {
  it("saves a picture on the first repeat of a key and only pastes it after", () => {
    const { draw, copy } = rig();
    expect(draw("a", 1)).toEqual(["paint on screen"]);
    expect(draw("a", 1)).toEqual(["paint on copy", "paste on screen"]);
    expect(draw("a", 1)).toEqual(["paste on screen"]);
    expect([copy.width, copy.height]).toEqual([800, 600]);
  });

  it("paints straight onto the screen while the key keeps changing, as in a moving flight", () => {
    const { draw } = rig();
    expect([1, 2, 3].map((x) => draw("a", x))).toEqual([["paint on screen"], ["paint on screen"], ["paint on screen"]]);
  });

  it("saves the picture again once a changed key holds", () => {
    const { draw } = rig();
    draw("a");
    draw("a");
    expect(draw("b")).toEqual(["paint on screen"]);
    expect(draw("b")).toEqual(["paint on copy", "paste on screen"]);
  });

  it("drops the picture when told to forget, as for a new theme or font", () => {
    const { layer, draw } = rig();
    draw("a");
    draw("a");
    layer.forget();
    expect(draw("a")).toEqual(["paint on screen"]);
    expect(draw("a")).toEqual(["paint on copy", "paste on screen"]);
  });
});
