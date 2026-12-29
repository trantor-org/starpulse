import { epochResponse } from "./instants";

/** Names the page to the server, so its latency metric's `caller` label splits the page from the CLI and other readers. */
const CLIENT_HEADER = "X-StarPulse-Client";
/** Names the commit the page was built from, so a client on old code can be told apart. */
const COMMIT_HEADER = "X-StarPulse-Client-Commit";
/** Set by vite.config.ts at build time; "" when the build found no commit. A release's `window.__boot.commit` wins. */
declare const __BUILT_FROM__: string;
/** Names who writes the record a doc, milestone, machine or policy write changes. */
const WRITER_HEADER = "X-StarPulse-Writer";

/** Every request names the page; a write also says it is JSON, body or none: starpulse.runtime.serving.server refuses any other, which a web page on another site cannot send without asking first. */
const named = (init?: RequestInit): RequestInit => {
  const headers = new Headers(init?.headers);
  headers.set(CLIENT_HEADER, "web");
  const commit = (globalThis as { __boot?: { commit?: string } }).__boot?.commit || __BUILT_FROM__;
  if (commit) headers.set(COMMIT_HEADER, commit);
  headers.set(WRITER_HEADER, PAGE_ACTOR);
  if (init?.method && init.method !== "GET" && !headers.has("content-type"))
    headers.set("content-type", "application/json");
  return { ...init, headers };
};

/** Who the page's writes name as their actor: a write that names none is recorded as anonymous, never as the operator. */
export const PAGE_ACTOR = "operator";

/**
 * `fetch` for the page's /api requests, answered by starpulse.runtime.serving.server (the public demo's recording on a replay
 * page).
 */
export const apiFetch = (url: string, init?: RequestInit): Promise<Response> =>
  fetch(url, named(init)).then(epochResponse);

/** The most reads a page's load waits on at once: the server answers them in one process, so more only wait there. */
const AT_ONCE = 3;
let inFlight = 0;
/** The reads not yet sent, in the order asked: a load asks what it draws first ahead of the rest. */
const turns: (() => void)[] = [];

const free = () => {
  inFlight--;
  if (inFlight < AT_ONCE && turns.length) {
    inFlight++;
    turns.shift()!();
  }
};

/** Counts a read already sent against the limit until `answered` settles. */
export function holdPlace(answered: Promise<unknown>) {
  inFlight++;
  void answered.then(free, free);
}

/**
 * `post` for the reads of a page's load or reconnect, each sent once fewer than `AT_ONCE` wait for an answer. Its
 * signal or `ended` gives a read up: one still waiting its turn is never sent. A read someone asks for later is sent by
 * `post` itself, ahead of none; an event stream never ends, so it takes no turn.
 */
export const inTurn =
  (post: (url: string, init?: RequestInit) => Promise<Response>, ended?: AbortSignal) =>
  (url: string, init?: RequestInit): Promise<Response> => {
    const signal = AbortSignal.any([init?.signal, ended].filter((s) => !!s));
    const sent = () => {
      const answer = post(url, init);
      // a read given up frees its place at once, whether or not its answer ever settles
      const given = new Promise<unknown>((done) => signal.addEventListener("abort", done, { once: true }));
      void Promise.race([answer, given]).then(free, free);
      return answer;
    };
    if (signal.aborted) return Promise.reject(signal.reason);
    if (inFlight < AT_ONCE) {
      inFlight++;
      return sent();
    }
    return new Promise((answer, fail) => {
      const go = () => {
        signal.removeEventListener("abort", giveUp);
        answer(sent());
      };
      const giveUp = () => {
        turns.splice(turns.indexOf(go), 1);
        fail(signal.reason);
      };
      turns.push(go);
      signal.addEventListener("abort", giveUp, { once: true });
    });
  };
