// A page load sends one `GET /api/v1/admin`: the boot reads it for the stores, and the first card that needs a part of it takes that read.
let held: Promise<unknown> | null = null,
  answered: Promise<unknown> | null = null;

/** Keeps the boot's read of the settings, and hands it back to be followed. */
export const keepBootRead = <T>(read: Promise<T>) => (answered = held = read);

/** The boot's read, once: null after that or when it failed, so the caller asks the server itself. */
export async function takeBootRead(): Promise<unknown> {
  const read = held;
  held = null;
  return read && (await read);
}

/** The boot's read as often as asked, which takes it from no one; null when no boot read the settings. */
export const peekBootRead = () => answered;
