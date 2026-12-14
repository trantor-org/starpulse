// Machine-ledger drawing the Board's first paint does not need. Prefetch after
// starpulse:board-drawn so a drill finds them loaded; ensure* waits if a click races the prefetch.

type LedgerMod = typeof import("./machineLedgerDraw");

let ledgerP: Promise<LedgerMod> | undefined;

export const loadMachineLedger = (): Promise<LedgerMod> => (ledgerP ??= import("./machineLedgerDraw"));

/** Starts both loads when the browser is idle after the board has drawn. */
export function prefetchBoardExtras(): () => void {
  const go = () => {
    void loadMachineLedger();
  };
  if (typeof requestIdleCallback === "function") {
    const id = requestIdleCallback(go, { timeout: 2000 });
    return () => cancelIdleCallback(id);
  }
  const id = setTimeout(go, 200);
  return () => clearTimeout(id);
}

export type MachineLedgerDrawing = ReturnType<LedgerMod["machineLedger"]>;
