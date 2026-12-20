// A chunk the page cannot draw without: a failed load is told to index.html's head, which reloads the page to ask for it again.
export const needed = <T>(chunk: Promise<T>): Promise<T> =>
  chunk.catch((error: unknown) => {
    window.dispatchEvent(new Event("starpulse:view-failed"));
    throw error;
  });
