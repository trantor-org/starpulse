// A fixed value, a lane or a machine state reaches the page in lowercase or in uppercase: every comparison, object key
// and style name uses the form `upper` answers. What the page writes back and prints is not this form.

type Upper<S extends string> = S extends `${infer A}-${infer B}` ? Upper<`${A}_${B}`> : Uppercase<S>;
type Spelled<T> = T extends string ? (string extends T ? string : Upper<T>) : T;

/** `value` in uppercase, any character but a letter or digit as `_`; a missing value as it was. */
export const upper = <T extends string | null | undefined>(value: T) =>
  (typeof value === "string" ? value.toUpperCase().replace(/[^A-Z0-9]/g, "_") : value) as Spelled<T>;

/** The values the server hyphenates, whose uppercase form cannot say so. */
const HYPHENATED = new Map(["one-off", "sign-off", "start-limit"].map((word) => [upper(word) as string, word]));

/** A fixed value as the page prints it, and as it names one in a request. */
export const lower = <T extends string | null | undefined>(value: T) =>
  (typeof value === "string" ? (HYPHENATED.get(upper(value)) ?? value.toLowerCase()) : value) as T extends string
    ? string
    : T;
