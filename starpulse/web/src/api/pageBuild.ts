// A page keeps running the build it loaded. Once the server serves another build, a call this one makes may reach a route the
// new build retired, so what the page reads can say a reload is the fix.

const listeners = new Set<() => void>();
let outdated = false;

export const pageBuild = {
  /** The server serves a page build other than this page's: it named a newer one, or a route this build calls is gone. */
  outdated: (): boolean => outdated,
  /** Record that this page's build is no longer the one served. */
  mark(): void {
    if (outdated) return;
    outdated = true;
    for (const fn of listeners) fn();
  },
  /** `fn` runs once the page's build is marked outdated; the function returned stops that. */
  subscribe(fn: () => void): () => void {
    listeners.add(fn);
    return () => void listeners.delete(fn);
  },
};
