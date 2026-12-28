// The page tests run twice over the same API fixtures: as written, and with `FIXTURE_CASE=upper`, every fixed value,
// lane and machine state in uppercase, as a server that moved them answers.
import { upper } from "../shared/upper";

export const UPPER = import.meta.env.FIXTURE_CASE === "upper";

/** The fields whose string, or list or map of strings, is a fixed value, a lane or a machine state. */
const VALUES = new Set(
  (
    "state status phase kind type priority impact urgency tier model effort proof gate role previous " +
    "previousLane taskState checks checksVerdict conflict conflictVerdict verdict outcome choice keep density " +
    "liftedBy lifted_by riskState stepStatus lensStates roles from to target abilities rests columns lanes main_line tiers"
  ).split(" "),
);
/** The maps whose keys are lanes. */
const KEYED = new Set(["stateTimes", "moves", "exits", "routes"]);
/** The maps whose values are states or statuses, under any name. */
const MAPS = new Set(["roles", "stepStatus", "lensStates"]);

/** `value` under the field `key`, its fixed values in uppercase. */
function spell(value: unknown, key: string): unknown {
  if (typeof value === "string") {
    // `source` also names a file or a dependency's origin, which stay as written
    // a `model` with spaces is a label composed for people, not a value
    if (key === "model" && value.includes(" ")) return value;
    return VALUES.has(key) || (key === "source" && value === "admin") ? upper(value) : value;
  }
  // a kind's path lists its phases; a view's is a URL
  if (Array.isArray(value))
    return value.map((item) => spell(item, key === "path" ? "phase" : KEYED.has(key) ? "" : key));
  if (value === null || typeof value !== "object" || Object.getPrototypeOf(value) !== Object.prototype) return value;
  // a harness's tier in `GET /api/v1/harnesses`: its efforts are fixed values, its model ids stay as written
  const harnessTier = "model" in value && "efforts" in value;
  // a machine's transition and its drawn path name their two states `source` and `target`
  const transition = "target" in value && ("event" in value || "bends" in value);
  return Object.fromEntries(
    Object.entries(value).map(([name, item]) => {
      if (harnessTier && name === "model") return [name, item];
      if (harnessTier && name === "efforts") return [name, spell(item, "effort")];
      if (harnessTier && name === "models")
        return [name, Object.fromEntries(Object.entries(item as object).map(([effort, id]) => [upper(effort), id]))];
      if (transition && name === "source" && typeof item === "string") return [name, upper(item)];
      // a job's `steps` is a list of step records, or the status of each step by its name
      if (name === "steps" && item && Object.getPrototypeOf(item) === Object.prototype)
        return [
          name,
          Object.fromEntries(Object.entries(item).map(([step, status]) => [step, spell(status, "status")])),
        ];
      // a state names itself by `id`, a task or a job by its own key
      const under = name === "id" && key === "states" ? "state" : MAPS.has(key) ? key : name;
      // a harness keys its tiers by tier; a machine layout's `tiers` is a list
      return [KEYED.has(key) || key === "tiers" ? upper(name) : name, spell(item, under)];
    }),
  );
}

/** `fixture` as the server under test spells it. */
export const spelled = <T>(fixture: T): T => (UPPER ? (spell(fixture, "") as T) : fixture);

/** A value the page hands on as read, as the server under test spells it: what a test expects of it. */
export const said = <T extends string>(value: T): T => (UPPER ? (upper(value) as string as T) : value);
