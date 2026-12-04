/** Where the hover card goes: right of and below the pointer, flipped where it would leave the window. `rail` is the width taken on the right. */
export function placeTip(
  pointer: { x: number; y: number },
  card: { width: number; height: number },
  win: { width: number; height: number },
  rail: number,
) {
  let left = pointer.x + 16, top = pointer.y + 14;
  if (left + card.width > win.width - rail - 8) left = pointer.x - card.width - 16;
  if (top + card.height > win.height - 8) top = pointer.y - card.height - 14;
  // a flip is wider than the pointer's offset on a narrow window: never let it leave the left or top edge
  return { left: Math.max(0, left), top: Math.max(0, top) };
}
