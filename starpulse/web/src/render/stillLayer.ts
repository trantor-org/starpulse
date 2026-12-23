// A drawing that holds between changes is pasted from a saved picture: in software raster, copying it costs a fraction of drawing it again.

/** `draw(key, paint)` puts `paint`'s drawing on `cx`. A `key` that differs from the last draw's paints straight onto it, so a moving camera pays no copy; the first draw that repeats a key saves the picture, and later ones paste it. */
export function stillLayer(
  cx: CanvasRenderingContext2D,
  blank: () => HTMLCanvasElement = () => document.createElement("canvas"),
) {
  let last: unknown[] = [],
    copy: HTMLCanvasElement | undefined,
    saved = false;
  return {
    draw(key: unknown[], paint: (into: CanvasRenderingContext2D) => void) {
      const held = key.length === last.length && key.every((v, i) => Object.is(v, last[i]));
      last = key;
      if (!held) {
        saved = false;
        return paint(cx);
      }
      copy ??= blank();
      if (!saved) {
        // setting the size clears the picture and its context state
        copy.width = cx.canvas.width;
        copy.height = cx.canvas.height;
        const into = copy.getContext("2d")!;
        into.setTransform(cx.getTransform());
        paint(into);
        saved = true;
      }
      cx.save();
      cx.setTransform(1, 0, 0, 1, 0, 0);
      cx.drawImage(copy, 0, 0);
      cx.restore();
    },
    forget() {
      last = [];
    },
  };
}
