import { TIME_FIELDS, TIME_MAPS } from "./times.gen";

/** A time on the wire is ISO 8601 text with its offset; the page holds it as epoch seconds, as `types.gen.ts` types it. The server writes `Z` and a microsecond fraction only when one is not zero. */
const INSTANT = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/;

const read = (value: unknown): unknown => (typeof value === "string" && INSTANT.test(value) ? Date.parse(value) / 1000 : value);

/** `value`, a decoded response, with each time under a name the schema types a time (`TIME_FIELDS`) as epoch seconds; any other value, a title that reads as a time included, as it was. */
export function epochs<T>(value: T): T {
  if (Array.isArray(value)) return value.map(epochs) as T;
  if (value === null || typeof value !== "object") return value;
  const entries = Object.entries(value).map(([key, item]): [string, unknown] => {
    if (TIME_FIELDS.has(key)) return [key, read(item)];
    if (TIME_MAPS.has(key) && item !== null && typeof item === "object" && !Array.isArray(item)) return [key, Object.fromEntries(Object.entries(item).map(([name, at]) => [name, read(at)]))];
    return [key, epochs(item)];
  });
  return Object.fromEntries(entries) as T;
}

/** An ISO 8601 time with a `Z`, as the server reads a time an argument holds, of epoch `seconds`. */
export const instant = (seconds: number): string => new Date(seconds * 1000).toISOString();

/** `response` whose `json` reads its times as epoch seconds. */
export function epochResponse<T extends Pick<Response, "json">>(response: T): T {
  const json = response.json.bind(response);
  return Object.defineProperty(response, "json", { value: () => json().then(epochs) });
}
