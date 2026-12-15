import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach } from "vitest";

/** A tree mounted for a test: the `host` it sits in and its `root`, which `root.render` draws into again for a later state. */
export type Mounted = { host: HTMLDivElement; root: Root };

const live = new Set<Mounted>();
afterEach(() => {
  for (const { host, root } of live) {
    act(() => root.unmount());
    host.remove();
  }
  live.clear();
});

const open = (host = document.body.appendChild(document.createElement("div"))): Mounted => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const mounted = { host, root: createRoot(host) };
  live.add(mounted);
  return mounted;
};

/** Draws `ui` into a new host on the page (or into `host`, once its last root is unmounted); the test's end unmounts it. */
export const mount = (ui: ReactNode, host?: HTMLDivElement): Mounted => {
  const mounted = open(host);
  act(() => mounted.root.render(ui));
  return mounted;
};

/** `mount`, then lets the effects and the promises they start settle. */
export const mountAsync = async (ui: ReactNode, host?: HTMLDivElement): Promise<Mounted> => {
  const mounted = open(host);
  await act(async () => mounted.root.render(ui));
  return mounted;
};
