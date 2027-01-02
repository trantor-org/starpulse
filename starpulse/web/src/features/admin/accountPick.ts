// Which account takes the next session, as the server keeps it, and the writes that change it.
import { useEffect, useRef, useState } from "react";
import { apiFetch } from "../../api/apiFetch";
import { refusalOf } from "../../api/refusal";
import type { AccountPickV1 } from "../../api";
import { upper } from "../../shared/upper";
import type { Saved } from "./adminSettings";

const ROUTE = "/api/v1/accountPick";
/** How long a save may go unanswered: the next one waits for it, so one never answered would hold every later choice. */
const SAVE_TIMEOUT_MS = 30_000;

type Patch = Partial<Pick<AccountPickV1, "rule" | "highWaterPercent" | "target" | "outOfUsage">>;

/** The card's two rows, each of which says what its own saves came to. */
type Row = "next" | "usage";
const rowOf = (patch: Patch): Row => ("outOfUsage" in patch ? "usage" : "next");
const IDLE: Record<Row, Saved> = { next: { kind: "idle" }, usage: { kind: "idle" } };

/** The pick, read each time the view opens; null until the server has answered. */
export function useAccountPick(active: boolean) {
  const [kept, setKept] = useState<AccountPickV1 | null>(null);
  /** Manual target is chosen but no account yet: the server takes the rule only with its account. */
  const [choosing, setChoosing] = useState(false);
  const [outcomes, setOutcomes] = useState(IDLE);
  const say = (row: Row, saved: Saved) => setOutcomes((all) => ({ ...all, [row]: saved }));
  const [saving, setSaving] = useState(false);
  /** How many saves were made, so a read that one overtook is dropped. */
  const saves = useRef(0);
  /** The last save that chose a rule: only a later one takes Manual target back from an account being saved. */
  const lastRule = useRef(0);
  const last = useRef(Promise.resolve());

  useEffect(() => {
    if (!active) return;
    let left = false;
    const before = saves.current;
    void (async () => {
      try {
        const response = await apiFetch(ROUTE);
        const pick = response.ok ? ((await response.json()) as AccountPickV1) : null;
        if (pick && !left && saves.current === before) setKept(pick);
      } catch {
        // no choice is marked until a read answers
      }
    })();
    return () => {
      left = true;
    };
  }, [active]);

  const send = async (patch: Patch, made: number) => {
    try {
      const signal = AbortSignal.timeout(SAVE_TIMEOUT_MS);
      const response = await apiFetch(ROUTE, { method: "PATCH", body: JSON.stringify(patch), signal });
      if (response.ok) {
        setKept((await response.json()) as AccountPickV1);
        if (patch.target && lastRule.current === made) setChoosing(false);
      } else {
        const reason = (await refusalOf(response)).message ?? `the server answered ${response.status}`;
        say(rowOf(patch), { kind: "refused", reason });
      }
    } catch {
      say(rowOf(patch), { kind: "refused", reason: "the server did not answer" });
    }
  };

  /** Sends `patch` once every save before it is answered, so the server keeps the last choice made. */
  const save = (patch: Patch) => {
    const made = (saves.current += 1);
    if (patch.rule) lastRule.current = made;
    setSaving(true);
    say(rowOf(patch), { kind: "idle" });
    last.current = last.current
      .then(() => send(patch, made))
      .then(() => {
        if (saves.current === made) setSaving(false);
      });
  };

  return {
    rule: choosing ? "manualTarget" : (kept?.rule ?? ""),
    target: choosing ? "" : (kept?.target ?? ""),
    mark: kept?.highWaterPercent,
    outOfUsage: kept?.outOfUsage ?? "",
    outcomes,
    saving,
    /** Keeps `rule`; a manual target with none of `names` kept as its account waits for one to be picked. */
    pick: (rule: string, names: string[]) => {
      if (upper(rule) === "MANUALTARGET" && !names.includes(kept?.target ?? "")) {
        say("next", { kind: "idle" });
        setChoosing(true);
      } else {
        setChoosing(false);
        save({ rule: rule as Patch["rule"] });
      }
    },
    aim: (target: string) => save({ rule: "manualTarget" as Patch["rule"], target }),
    setMark: (highWaterPercent: number) => save({ highWaterPercent }),
    setOutOfUsage: (outOfUsage: string) => save({ outOfUsage: outOfUsage as Patch["outOfUsage"] }),
  };
}
