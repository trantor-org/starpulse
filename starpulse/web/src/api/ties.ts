// How each lifecycle machine is entered and where it nests. The In Progress machine is the Board's first submachine.

import type { FlowSnapshot, GraphMachine, Tie } from ".";
import { upper } from "../shared/upper";

interface Derived {
  ties: Tie[];
  parent: string | null;
  chain: string[];
}

type Flow = Pick<FlowSnapshot, "name" | "machine">;

/**
 * The machines that only hold a step inside a phase: those the In Progress machine's links open, directly or through
 * another's. The page draws the phase alone, so none has a screen, a search result or a place on a task. The one whose
 * lenses the In Progress level draws is not among them, nor is one a third party moves.
 */
export function stepMachines(machines: GraphMachine[]): string[] {
  const named = new Map(machines.map((m) => [m.name, m]));
  const inner = named.get("board")?.submachines?.[0]?.machine;
  const under = new Set(inner ? [inner] : []);
  // a set's walk takes in what is added to it on the way
  for (const name of under) for (const link of named.get(name)?.submachines ?? []) under.add(link.machine);
  return [...under].filter((name) => name !== inner && !named.get(name)?.lenses && !named.get(name)?.source);
}

/**
 * Each machine but the Board's `ties` (where it is entered from: declared by a `Submachine` on another machine's state, or a DAG launch,
 * declared ones first), `parent` (the machine its leading declared tie enters it from, the In Progress machine for one that only a machine
 * of `all` missing from `flows` declares, null for one none does) and `chain` (the machines above it, outermost first), by machine name.
 * With no In Progress machine nothing nests.
 */
export function deriveTies(flows: Flow[], all: Pick<GraphMachine, "name" | "submachines">[]): Record<string, Derived> {
  const machines = new Map(flows.filter((f) => f.name !== "board").map((f) => [f.name, f]));
  const board = flows.find((f) => f.name === "board")?.machine;
  const first = board?.submachines?.[0]?.machine;
  const ip = first && machines.has(first) ? first : null;

  const found: { child: string; tie: Tie }[] = [];
  const add = (
    child: string,
    machine: string | null,
    state: string | null,
    kind: Tie["kind"],
    dag: string | null,
    when = "",
  ) => {
    if (
      !found.some(
        (t) =>
          t.child === child &&
          t.tie.kind === kind &&
          t.tie.machine === machine &&
          t.tie.state === state &&
          t.tie.dag === dag,
      )
    )
      found.push({ child, tie: { kind, machine, state, dag, when } });
  };
  for (const [name, f] of machines)
    for (const link of f.machine.submachines ?? [])
      if (machines.has(link.machine) && link.machine !== ip)
        add(link.machine, name, link.state, "declared", null, link.when ?? "");
  for (const [dag, launch] of Object.entries(board?.launches ?? {})) {
    const child = [launch.machine, launch.skill].find((n): n is string => !!n && machines.has(n));
    if (child) add(child, null, null, "dag", dag);
  }
  const of = (child: string) => {
    const mine = found.filter((t) => t.child === child).map((t) => t.tie);
    return [...mine.filter((t) => upper(t.kind) !== "DAG"), ...mine.filter((t) => upper(t.kind) === "DAG")];
  };

  const up = new Map<string, string | null>([...machines.keys()].map((n) => [n, null]));
  if (ip !== null) {
    const linked = new Set(
      all.filter((m) => m.name !== "board").flatMap((m) => (m.submachines ?? []).map((l) => l.machine)),
    );
    for (const name of machines.keys()) {
      if (!linked.has(name)) continue;
      const origin = of(name).find((t) => upper(t.kind) !== "DAG")?.machine;
      up.set(name, origin && origin !== name && machines.has(origin) && origin !== ip ? origin : ip);
    }
    for (const name of machines.keys()) {
      if (name === ip) continue;
      let [seen, parent]: [number, string | null] = [0, up.get(name) ?? null];
      while (parent !== null && parent !== ip && parent !== name && seen < machines.size)
        [parent, seen] = [up.get(parent) ?? null, seen + 1];
      if (parent === name) up.set(name, ip); // a loop breaks to the In Progress machine
    }
  }
  const chain = (name: string): string[] => {
    const parent = up.get(name) ?? null;
    return parent === null || parent === ip ? [] : [...chain(parent), parent];
  };

  return Object.fromEntries(
    [...machines.keys()].map((name) => [
      name,
      {
        ties: of(name),
        parent: name === ip ? null : (up.get(name) ?? null),
        chain: name === ip ? [] : chain(name),
      },
    ]),
  );
}
