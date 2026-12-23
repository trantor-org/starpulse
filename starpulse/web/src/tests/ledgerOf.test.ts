// The hand-built machines' ledgers stand for the server's: the helper that lays them out answers as the server does on its own fixture.
import { describe, expect, it } from "vitest";
import cases from "../../../../tests/fixtures/board/machine_ledgers.json?raw";
import { ledgerOf } from "./ledgerOf";

type Case = {
  name: string;
  document: {
    states: Record<string, { initial?: boolean; final?: boolean } | null>;
    rests?: string[];
    events: Record<string, { from: string | string[]; to: string }[]>;
  };
  ledger: unknown;
};

describe("the test ledger", () => {
  it.each((JSON.parse(cases) as Case[]).map((c) => [c.name, c] as const))(
    "lays %s out as the server does",
    (_name, { document, ledger }) => {
      const states = Object.entries(document.states).map(([id, s]) => ({
        id,
        initial: s?.initial,
        final: s?.final || document.rests?.includes(id),
      }));
      const moves = Object.values(document.events)
        .flat()
        .flatMap((t) => [t.from].flat().map((source) => ({ source, target: t.to })));
      expect(ledgerOf(states, moves)).toEqual(ledger);
    },
  );
});
