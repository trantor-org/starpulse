// The links each task's latest card on the change stream carried. The task list carries none, so a screen that read a task's
// links by a request of their own draws a later change to them from here.
import type { IncidentPark } from ".";

export interface Links {
  dependencies: string[];
  parks?: IncidentPark[];
}

const listeners = new Set<() => void>();
const held = new Map<string, Links>();
const sent = new Map<string, number>();
let version = 0,
  reads = 0;
const tell = () => {
  version++;
  for (const fn of listeners) fn();
};

export const streamedLinks = {
  /** The links of task `id`'s latest card on the stream; undefined when none arrived since the page read its cards. */
  of: (id: string): Links | undefined => held.get(id),
  mark(id: string, links: Links): void {
    sent.set(id, (sent.get(id) ?? 0) + 1);
    if (JSON.stringify(held.get(id)) !== JSON.stringify(links)) {
      held.set(id, links);
      version++;
    }
    for (const fn of listeners) fn();
  },
  /** Moves each time the stream sends task `id`'s card. A card names no task it follows, so a screen showing one reads
   * its relations again then. */
  cards: (id: string): number => sent.get(id) ?? 0,
  /** The page read its cards again: what the stream carried is dropped, and a screen asks for its own links again. */
  clear(): void {
    held.clear();
    reads++;
    tell();
  },
  /** Moves as any task's links do. */
  version: () => version,
  /** Moves each time the page reads its cards again. */
  reads: () => reads,
  /** `fn` runs as `version` moves; the function returned stops that. */
  subscribe(fn: () => void): () => void {
    listeners.add(fn);
    return () => void listeners.delete(fn);
  },
};
