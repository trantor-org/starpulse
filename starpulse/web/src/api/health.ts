// The server's health: the event stream of GET /api/v1/health, sent when it opens and again on each change of the components, the build or the restart.

import { apiFetch } from "./apiFetch";
import { followEvents, type Post } from "./subscribe";

export interface Health {
  /** Each readiness component of `GET /api/v1/health`: `store`, `board`, `writer`, `contexts`. */
  components: { name: string; ready: boolean; detail: string }[];
  /** The page build the server serves, or null when it names none. */
  build: string | null;
  /** The server announced it is restarting. */
  restarting: boolean;
  /** The server's clock, in epoch seconds, when it made this event. */
  at: number;
}

export interface HealthHandlers {
  health(h: Health): void;
  /** The stream ended, unless `close` stopped it: the server closed it, refused it or could not be reached. */
  end(): void;
}

/** What opens the health stream; `openStream` takes it as a seam. */
export type Watch = (on: HealthHandlers) => { close(): void };

export const openHealth = (on: HealthHandlers, post: Post = apiFetch): { close(): void } =>
  followEvents<Health>("/api/v1/health", { change: on.health, end: () => on.end() }, post);
