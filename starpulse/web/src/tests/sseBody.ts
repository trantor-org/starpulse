import { spelled } from "./spelled";
/** A response for an event stream the test writes into: jsdom has no ReadableStream, and the page reads a body only through `getReader`. `send` writes one `next` event and `close` ends the body. */
export function sseBody() {
  const chunks: Uint8Array[] = [];
  let wake: (() => void) | undefined,
    over = false;
  const reader = {
    read: async () => {
      while (chunks.length === 0) {
        if (over) return { done: true, value: undefined };
        await new Promise<void>((go) => {
          wake = go;
        });
      }
      return { done: false, value: chunks.shift() };
    },
    cancel: async () => {
      over = true;
      wake?.();
    },
    releaseLock: () => undefined,
  };
  const response = {
    ok: true,
    status: 200,
    body: { getReader: () => reader },
    json: async () => spelled({}),
  } as unknown as Response;
  const send = (change: unknown) => {
    chunks.push(new TextEncoder().encode(`event: next\ndata: ${JSON.stringify(spelled(change))}\n\n`));
    wake?.();
  };
  return {
    response,
    send,
    close: () => {
      over = true;
      wake?.();
    },
  };
}
