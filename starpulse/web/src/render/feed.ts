export const finished = (iso: string) => (iso ? Date.parse(iso) / 1000 : NaN);

/** A session or event id (a UUID, or a hex digest of 32 or more digits), which never names a feed line or a row. */
const SESSION_ID = /^([0-9a-f]{8}-[0-9a-f]{4}-|[0-9a-f]{32,}$)/i;

/** What a machine row is called on `machine`: its task, else its title, never a session id, which falls back to the machine. */
export const rowName = (a: { task?: string | null; title?: string | null }, machine: string) =>
  [a.task, a.title].find((n) => n && !SESSION_ID.test(n)) ?? machine;
