// The owner's task kinds (`GET /api/v1/taskKinds`), as the Kind selects offer them.
import { useEffect, useState } from "react";
import type { TaskKindListV1 } from "../../api";
import { apiFetch } from "../../api/apiFetch";

/**
 * Each listed kind as `[key, label]`, read once `wanted`; none until the read answers. `retry` reads again, and is set only
 * while the last read has failed.
 */
export function useKinds(wanted = true): { kinds: [string, string][]; retry: (() => void) | null } {
  const [kinds, setKinds] = useState<[string, string][]>([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!wanted) return;
    let current = true;
    void apiFetch("/api/v1/taskKinds")
      .then(async (answer) => {
        if (!answer.ok) throw new Error(`${answer.status}`);
        const list = (await answer.json()) as TaskKindListV1;
        if (!current) return;
        setKinds(list.taskKinds.filter((k) => !k.retired).map((k) => [k.key, k.label]));
        setFailed(false);
      })
      .catch(() => current && setFailed(true));
    return () => {
      current = false;
    };
  }, [wanted, attempt]);
  const retry = () => {
    setFailed(false);
    setAttempt((n) => n + 1);
  };
  return { kinds, retry: failed ? retry : null };
}
