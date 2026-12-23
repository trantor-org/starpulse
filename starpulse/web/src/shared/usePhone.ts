import { useCallback, useSyncExternalStore } from "react";
import { PHONE } from "./nav";

/** Whether the window matches a media query, following it as it resizes; false where the browser has no `matchMedia`. */
export const useMedia = (query: string) => {
  const watch = useCallback(
    (notify: () => void) => {
      const list = window.matchMedia?.(query);
      list?.addEventListener("change", notify);
      return () => list?.removeEventListener("change", notify);
    },
    [query],
  );
  return useSyncExternalStore(
    watch,
    () => window.matchMedia?.(query).matches ?? false,
    () => false,
  );
};

/** Whether the page is at phone width. */
export const usePhone = () => useMedia(PHONE);
