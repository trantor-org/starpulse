import { useEffect, useLayoutEffect, useState } from "react";
import { BOARD_DRAWN, NO_BOARD_MS, drawn, markDrawn, onDrawn } from "./boardMark";

export { BOARD_DRAWN };

/** Marks the frame that first shows the Board `ready` committed, once per page. Asked for before the browser paints that
 *  commit: a passive effect may run after the paint, which holds a Board hidden until its mark for one more frame. */
export function useMarkDrawn(ready: boolean) {
  useLayoutEffect(() => {
    if (ready && !drawn()) requestAnimationFrame(() => markDrawn());
  }, [ready]);
}

/** `useMarkDrawn`, and whether the Board has been drawn, or has failed to arrive for `NO_BOARD_MS`: the parts of the page
 *  the Board's first frame does not need mount then, so they are not in the way of it. */
export function useBoardDrawn(ready: boolean): boolean {
  const [done, setDone] = useState(drawn);
  useMarkDrawn(ready);
  useEffect(() => {
    onDrawn(() => setDone(true));
    const t = setTimeout(() => setDone(true), NO_BOARD_MS);
    return () => clearTimeout(t);
  }, []);
  return done;
}
