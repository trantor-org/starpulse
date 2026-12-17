// A server-sent event stream: the `next` events of a GET that asks for `text/event-stream`, one per change.

import { apiFetch } from "./apiFetch";
import { frames, hush } from "./sse";

export type Post = (url: string, init?: RequestInit) => Promise<Response>;

/** Why a stream ended: the server closed it, or the position it held is gone and the read must be taken again. */
export type Ended = "closed" | "reread";

/** Follow the event stream `url` answers (`GET`, `Accept: text/event-stream`): each `next` event's data goes to `change`, and `end` says why it stopped, unless `close` stopped it. */
export function followEvents<T>(url: string, on: { change(data: T): void; end(why: Ended): void }, post: Post = apiFetch): { close(): void } {
  const stop = new AbortController(), quiet = hush(stop.signal);
  const run = async (): Promise<Ended> => {
    const resp = await post(url, { headers: { accept: "text/event-stream" }, signal: quiet.signal });
    if (resp.status === 410) return "reread";
    if (!resp.ok || !resp.body) return "closed";
    for await (const frame of frames(resp.body, quiet.heard)) if (!stop.signal.aborted) on.change(frame as T);
    return "closed";
  };
  run().finally(quiet.done).then(
    (why) => stop.signal.aborted || on.end(why),
    () => stop.signal.aborted || on.end("closed"),
  );
  return { close: () => stop.abort() };
}
