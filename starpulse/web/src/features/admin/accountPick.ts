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

type Patch = Partial<Pick<AccountPickV1, "rule" | "highWaterPercent" | "target">>;

/** The pick, read each time the view opens; null until the server has answered. */
export function useAccountPick(active: boolean) {
  const [kept, setKept] = useState<AccountPickV1 | null>(null);
  /** Manual target is chosen but no account yet: the server takes the rule only with its account. */
  const [choosing, setChoosing] = useState(false);
  const [outcome, setOutcome] = useState<Saved>({ kind: "idle" });
  const [saving, setSaving] = useState(false);
  /** How many saves were made, so a read that one overtook is dropped. */
  const saves = useRef(0);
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
        if (patch.target && saves.current === made) setChoosing(false);
      } else {
        const reason = (await refusalOf(response)).message ?? `the server answered ${response.status}`;
        setOutcome({ kind: "refused", reason });
      }
    } catch {
      setOutcome({ kind: "refused", reason: "the server did not answer" });
    }
  };

  /** Sends `patch` once every save before it is answered, so the server keeps the last choice made. */
  const save = (patch: Patch) => {
    const made = (saves.current += 1);
    setSaving(true);
    setOutcome({ kind: "idle" });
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
    outcome,
    saving,
    /** Keeps `rule`; a manual target with none of `names` kept as its account waits for one to be picked. */
    pick: (rule: string, names: string[]) => {
      if (upper(rule) === "MANUALTARGET" && !names.includes(kept?.target ?? "")) {
        setOutcome({ kind: "idle" });
        setChoosing(true);
      } else {
        setChoosing(false);
        save({ rule: rule as Patch["rule"] });
      }
    },
    aim: (target: string) => save({ rule: "manualTarget" as Patch["rule"], target }),
    setMark: (highWaterPercent: number) => save({ highWaterPercent }),
  };
}
