// A server-sent event stream: the `next` events of a GET that asks for `text/event-stream`, one per change.

import { apiFetch } from "./apiFetch";
import { frames, hush } from "./sse";

export type Post = (url: string, init?: RequestInit) => Promise<Response>;

/** Why a stream ended: the server closed it, the position it held is gone and the read must be taken again, or it refused this page as older than the release it serves. */
export type Ended = "closed" | "reread" | "outdated";

interface Stale {
  client_stale?: { served: string } | null;
  error?: { details?: { metadata?: { clientStale?: { served: string } } }[] } | string;
}

/** The release a 422 says is served when it calls this page stale: AIP-193's on `/api/v1`, flat on an unversioned route. */
const servedOf = (body: Stale | null): string | undefined =>
  body?.client_stale?.served ??
  (typeof body?.error === "object" ? body.error.details?.[0]?.metadata?.clientStale?.served : undefined);

/** Follow the event stream `url` answers (`GET`, `Accept: text/event-stream`): each `next` event's data goes to `change`, and `end` says why it stopped, unless `close` stopped it. */
export function followEvents<T>(
  url: string,
  on: { change(data: T): void; end(why: Ended, served?: string): void },
  post: Post = apiFetch,
): { close(): void } {
  const stop = new AbortController(),
    quiet = hush(stop.signal);
  let served: string | undefined;
  const run = async (): Promise<Ended> => {
    const resp = await post(url, { headers: { accept: "text/event-stream" }, signal: quiet.signal });
    if (resp.status === 410) return "reread";
    if (resp.status === 422) {
      // a key the route does not take, sent by a client on another commit than the served release (`UnknownField`)
      served = servedOf(await resp.json().catch(() => null));
      if (served) return "outdated";
    }
    if (!resp.ok || !resp.body) return "closed";
    for await (const frame of frames(resp.body, quiet.heard)) if (!stop.signal.aborted) on.change(frame as T);
    return "closed";
  };
  run()
    .finally(quiet.done)
    .then(
      (why) => stop.signal.aborted || on.end(why, served),
      () => stop.signal.aborted || on.end("closed"),
    );
  return { close: () => stop.abort() };
}
