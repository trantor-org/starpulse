// The keys a confirm box (`#efa`) keeps to itself while it is open.
import { useEffect } from "react";

/** What a key does in the box: Escape cancels it and Ctrl or Cmd with Enter confirms it; any other key is not the box's. */
export function boxKey(key: string, ctrl: boolean, meta: boolean): "cancel" | "confirm" | null {
  if (key === "Escape") return "cancel";
  if (key === "Enter" && (ctrl || meta)) return "confirm";
  return null;
}

/** Step Tab round the box's own stops, never to the ones behind it; with none, as in a busy box with nothing to scroll, the key does nothing. */
function keepTab(event: KeyboardEvent) {
  const stops = [
    ...document.querySelectorAll<HTMLElement>(
      '#efa a[href], #efa [tabindex="0"], #efa textarea:enabled, #efa button:enabled',
    ),
  ];
  const at = stops.indexOf(document.activeElement as HTMLElement);
  const step = event.shiftKey ? -1 : 1;
  event.preventDefault();
  stops.at(at < 0 ? Math.min(step, 0) : (at + step) % stops.length)?.focus();
}

/** Keeps Escape, Ctrl+Enter and Tab the box's own, even when it cannot act on them, so none reaches what is under it. */
export function useBoxKeys(cancel: () => void, confirm: () => void) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Tab") return keepTab(event);
      const action = boxKey(event.key, event.ctrlKey, event.metaKey);
      if (!action) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (action === "confirm") confirm();
      else cancel();
    };
    addEventListener("keydown", onKey, true);
    return () => removeEventListener("keydown", onKey, true);
  });
}
