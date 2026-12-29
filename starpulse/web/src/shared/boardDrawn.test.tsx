// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOARD_DRAWN, useBoardDrawn, useMarkDrawn } from "./boardDrawn";
import { markDrawn, whenDrawn } from "./boardMark";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Probe({ ready }: { ready: boolean }) {
  useBoardDrawn(ready);
  return null;
}

let root: Root, frames: FrameRequestCallback[];
beforeEach(() => {
  frames = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
  performance.clearMarks(BOARD_DRAWN);
  root = createRoot(document.createElement("div"));
});
afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
});
const marks = () => performance.getEntriesByName(BOARD_DRAWN).length;

describe("the board-drawn mark", () => {
  it("is not set while the page holds no board", () => {
    act(() => root.render(<Probe ready={false} />));
    for (const f of frames) f(0);

    expect(marks()).toBe(0);
  });

  it("is set in the frame after the board first reaches the page, not at the commit that shows it", () => {
    act(() => root.render(<Probe ready={false} />));
    act(() => root.render(<Probe ready />));
    expect(marks()).toBe(0);

    for (const f of frames) f(0);

    expect(marks()).toBe(1);
  });

  it("asks for that frame in the commit that shows the cards, so the Kanban is revealed by the next paint", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = false;
    const Cards = () => {
      useMarkDrawn(true);
      return <p />;
    };
    const host = document.body.appendChild(document.createElement("div"));
    const shown = createRoot(host);
    // a mutation is observed before the commit's passive effects run, as the browser may paint before they do
    const askedAtCommit = new Promise<number>((resolve) =>
      new MutationObserver(() => resolve(frames.length)).observe(host, { childList: true }),
    );
    shown.render(<Cards />);

    expect(await askedAtCommit).toBe(1);
    shown.unmount();
    host.remove();
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  it("starts what waits for it one task later, not in the frame that sets it", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      const behind = vi.fn();
      void whenDrawn().then(behind);
      markDrawn();
      for (let i = 0; i < 5; i++) await Promise.resolve();
      expect(behind).not.toHaveBeenCalled();

      await vi.advanceTimersByTimeAsync(0);
      expect(behind).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("is set once: later boards leave the first frame's time", () => {
    act(() => root.render(<Probe ready />));
    act(() => root.render(<Probe ready={false} />));
    act(() => root.render(<Probe ready />));
    for (const f of frames) f(0);

    expect(marks()).toBe(1);
  });
});
