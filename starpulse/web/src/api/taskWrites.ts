// When each listed task was last written. No card draws it, so it is held beside the cards rather than on them, where a
// write that moves nothing drawn would redraw the board. An open task page reads its record again as its task's moves.

const listeners = new Set<() => void>();
const at = new Map<string, number>();

export const taskWrites = {
  /** When the task `id` was last written; undefined before the page has read it. */
  at: (id: string): number | undefined => at.get(id),
  /** Record that the server answered the task `id` as last written at `updated`, epoch seconds. */
  mark(id: string, updated: number | undefined): void {
    if (!updated || at.get(id) === updated) return;
    at.set(id, updated);
    for (const fn of listeners) fn();
  },
  /** `fn` runs as any task's last write moves; the function returned stops that. */
  subscribe(fn: () => void): () => void {
    listeners.add(fn);
    return () => void listeners.delete(fn);
  },
};
