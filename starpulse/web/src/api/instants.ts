import { TIME_FIELDS, TIME_MAPS } from "./times.gen";

/** A time on the wire is ISO 8601 text with its offset; the page holds it as epoch seconds, as `types.gen.ts` types it. The server writes `Z` and a microsecond fraction only when one is not zero. */
const INSTANT = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/;

/** The keys left unwalked: a drawing's `levels`, its largest part, and a record's deprecated copy of its drawing. They hold no time, and walking them was most of what an extra read cost the first paint. A drawing's other keys are walked, since a name as general as `steps` holds times on another body. */
const UNWALKED = new Set(["levels", "geometry"]);

const read = (value: unknown): unknown =>
  typeof value === "string" && INSTANT.test(value) ? Date.parse(value) / 1000 : value;

/** `value`, a decoded response, with each time under a name the schema types a time (`TIME_FIELDS`) as epoch seconds; any other value, a title that reads as a time included, as it was. */
export function epochs<T>(value: T): T {
  if (Array.isArray(value)) return value.map(epochs) as T;
  if (value === null || typeof value !== "object") return value;
  // A copy, then only the values that change: a pair a key made this the largest script cost of the first paint.
  const out: Record<string, unknown> = { ...(value as Record<string, unknown>) };
  for (const key in out) {
    const item = out[key];
    let next: unknown;
    if (UNWALKED.has(key)) continue;
    if (TIME_FIELDS.has(key)) next = read(item);
    else if (TIME_MAPS.has(key) && item !== null && typeof item === "object" && !Array.isArray(item))
      next = Object.fromEntries(Object.entries(item).map(([name, at]) => [name, read(at)]));
    else next = item !== null && typeof item === "object" ? epochs(item) : item;
    if (next !== item) out[key] = next;
  }
  return out as T;
}

/** An ISO 8601 time with a `Z`, as the server reads a time an argument holds, of epoch `seconds`. */
export const instant = (seconds: number): string => new Date(seconds * 1000).toISOString();

/** `response` whose `json` reads its times as epoch seconds. */
export function epochResponse<T extends Pick<Response, "json">>(response: T): T {
  const json = response.json.bind(response);
  return Object.defineProperty(response, "json", { value: () => json().then(epochs) });
}
