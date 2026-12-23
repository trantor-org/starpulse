/** The `geometry.ledger` the server sends with a machine, for the machines a test builds by hand: `views/model/machine_ledger.py` in test
 *  form, held to the fixture that file is checked against (`ledgerOf.test.ts`). The page itself works out no layout. */
import type { LedgerPlace } from "../api";

type State = { id: string; initial?: boolean; final?: boolean };
type Move = { source: string; target: string };

export function ledgerOf(states: State[], transitions: Move[]): Record<string, LedgerPlace> {
  if (!states.length) return {};
  const initial = (states.find((s) => s.initial) ?? states[0]).id,
    depth: Record<string, number> = { [initial]: 0 },
    parent: Record<string, string> = {},
    queue = [initial];
  for (const at of queue)
    for (const { source, target } of transitions)
      if (source === at && !(target in depth)) {
        [depth[target], parent[target]] = [depth[at] + 1, at];
        queue.push(target);
      }
  let deepest = Math.max(...Object.values(depth));
  for (const s of states) if (!(s.id in depth)) depth[s.id] = ++deepest;
  const finals = states.filter((s) => s.final),
    main = new Set([initial]);
  for (
    let at: string | undefined = (finals.length ? finals : states).reduce((a, b) =>
      depth[b.id] > depth[a.id] ? b : a,
    ).id;
    at !== undefined;
    at = parent[at]
  )
    main.add(at);
  const columns: string[][] = [],
    row: Record<string, number> = {};
  for (const s of states) (columns[depth[s.id]] ??= []).push(s.id);
  columns.forEach((column) => {
    const first = column.find((id) => main.has(id)) ?? column[0];
    row[first] = 0;
    column.filter((id) => id !== first).forEach((id, i) => (row[id] = (i % 2 ? 1 : -1) * (Math.floor(i / 2) + 1)));
  });
  return Object.fromEntries(
    states.map(({ id }) => {
      const column = depth[id],
        inColumn = columns[column].length;
      const sides: LedgerPlace["sides"] =
        inColumn >= 3
          ? ["right", "left", "above", "below"]
          : row[id] < 0
            ? ["above", "right", "left", "below"]
            : row[id] > 0
              ? ["below", "right", "left", "above"]
              : column % 2
                ? ["above", "below", "right", "left"]
                : ["below", "above", "right", "left"];
      return [id, { column, row: row[id], inColumn, sides }];
    }),
  );
}

/** A snapshot whose every flow's machine holds its ledger, as the machine reads give it. */
export function withLedgers<T>(snapshot: T): T {
  for (const { machine } of (
    snapshot as { flows: { machine: { states: State[]; transitions: Move[]; ledger?: object } }[] }
  ).flows)
    machine.ledger = ledgerOf(machine.states, machine.transitions);
  return snapshot;
}

/** A hand-built machine with its ledger beside its transitions, as a sky's flow holds it. */
export function held<T extends { states: State[]; transitions: Move[] }>(machine: T) {
  return { ...machine, ledger: ledgerOf(machine.states, machine.transitions) };
}
