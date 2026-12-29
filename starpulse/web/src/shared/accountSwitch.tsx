// What a down account offers: switch its Tasks to another account, asked first and made one Task at a time, and try to
// reconnect it. The board's strip draws it; the task view and Admin's Accounts card use the same.
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { apiFetch } from "../api/apiFetch";
import { refusalOf } from "../api/refusal";
import type { AccountPickV1, AccountV1, Roles } from "../api";
import { useBoxKeys } from "./boxKeys";
import { clockHm, type ClockMode } from "./clock";
import { upper } from "./upper";

/** The rules Admin picks the next account by, in its words. */
export const RULES: Record<string, string> = {
  CLOSESTREFRESH: "Closest refresh",
  HIGHWATER: "High water",
  ROUNDROBIN: "Round robin",
  MANUALTARGET: "Manual target",
};

export const taskCount = (n: number) => `${n} Task${n === 1 ? "" : "s"}`;

const sinceWords = ({ downSince }: AccountV1, clock: ClockMode) =>
  downSince == null ? "" : `since ${clockHm(downSince, clock)}`;

/** Why the account is down and since when. */
export const downWords = (account: AccountV1, clock: ClockMode) =>
  [account.downReason, sinceWords(account, clock)].filter(Boolean).join(" · ");

/** What a held Task tells of the account it is on. */
export interface Held {
  id: string;
  lane: string;
  frozen?: unknown;
  downAccount?: AccountV1 | null;
}

/** What tells an account from the rest: two harnesses may each have one of a name. */
export const accountKey = (a: AccountV1) => `${a.harness}/${a.name}`;

/** The down accounts holding any of `tasks`, the longest down first. A switch moves neither a Task in the `waiting`
 *  lane nor a frozen one, so those are only counted. */
export function downAccounts(tasks: Held[], waiting: Roles["waiting"]) {
  const found = new Map<string, Down & { held: number }>();
  for (const { id, lane, frozen, downAccount: account } of tasks) {
    if (!account) continue;
    const key = accountKey(account);
    const down = found.get(key) ?? { account, tasks: [], held: 0 };
    down.held += 1;
    if (lane !== waiting && !frozen) down.tasks.push(id);
    found.set(key, down);
  }
  return [...found.values()].sort((a, b) => (a.account.downSince ?? 0) - (b.account.downSince ?? 0));
}

/** One outage of one account, so what was said of an earlier one is not said of the next. */
const outage = (a: AccountV1) => `${accountKey(a)}/${a.downSince}`;

/** Asks for `task`'s session to move to another account; "" when it moved, else why not. */
async function postSwitch(task: string): Promise<string> {
  try {
    const url = `/api/v1/tasks/${encodeURIComponent(task)}:switchAccount`;
    const response = await apiFetch(url, { method: "POST", body: "{}" });
    if (response.ok) return "";
    return (await refusalOf(response)).message ?? `the server answered ${response.status}`;
  } catch {
    return "the server could not be reached";
  }
}

/** Tries the account's route again; whether that brought it up. */
async function postReconnect(name: string): Promise<boolean> {
  try {
    const response = await apiFetch(`/api/v1/accounts/${encodeURIComponent(name)}:reconnect`, { method: "POST" });
    return response.ok && upper(((await response.json()) as AccountV1).state) === "UP";
  } catch {
    return false;
  }
}

/** The rule's words, with its target for a manual one; "" when it cannot be read. */
async function readRule(): Promise<string> {
  try {
    const response = await apiFetch("/api/v1/accountPick");
    if (!response.ok) return "";
    const { rule = "", target } = (await response.json()) as AccountPickV1;
    const words = RULES[upper(rule)] ?? "";
    return words && upper(rule) === "MANUALTARGET" && target ? `${words}, ${target}` : words;
  } catch {
    return "";
  }
}

export interface Offer {
  busy?: "switch" | "reconnect";
  note?: string;
}

/** A down account and the Tasks a switch of it moves. */
export interface Down {
  account: AccountV1;
  tasks: string[];
}

/** `clock` writes the times. `home` is what takes the focus once the pressed button is gone, its Tasks all moved. `done`
 *  is called once a switch or reconnect has ended, however it ended. `lone` words the offers for the one Task they are
 *  drawn on, not for however many the account holds. */
export function useAccountOffers(clock: ClockMode, home?: () => HTMLElement | null, done?: () => void, lone = false) {
  const [offers, setOffers] = useState<Record<string, Offer>>({});
  const [asking, setAsking] = useState<string | null>(null);
  const [rule, setRule] = useState("");
  /** The button pressed, until it is gone or the focus moves on; `owed` while it has yet to take the focus back. */
  const pressed = useRef<{ button: HTMLButtonElement; owed: boolean } | null>(null);
  // after every render, as the button can go long after its offer last changed
  useEffect(() => {
    const held = pressed.current;
    if (!held || (asking !== null && held.button.isConnected)) return;
    const { button } = held;
    const lost = document.activeElement === document.body;
    if (!button.isConnected) {
      if (lost) home?.()?.focus();
    } else if (button.disabled) return;
    else if (held.owed) {
      held.owed = false;
      if (lost) button.focus();
      return;
    } else if (document.activeElement === button) return;
    pressed.current = null;
  });
  const press = () => (pressed.current = { button: document.activeElement as HTMLButtonElement, owed: true });
  const set = (account: AccountV1, offer: Offer) => setOffers((o) => ({ ...o, [outage(account)]: offer }));

  const move = async ({ account, tasks }: Down) => {
    setAsking(null);
    set(account, { busy: "switch" });
    let moved = 0,
      why = "";
    // one call per Task: each that moves turns bright as the board hears of it, and the first refusal stops the rest
    for (const task of tasks) {
      why = await postSwitch(task);
      if (why) break;
      moved += 1;
    }
    const said = moved
      ? `Switched ${moved} of ${taskCount(tasks.length)}. ${tasks.length - moved} not switched: ${why}`
      : `${lone ? "Not" : "No Task"} switched: ${why}`;
    set(account, { note: why ? said : "" });
    done?.();
  };

  return {
    of: (account: AccountV1): Offer => offers[outage(account)] ?? {},
    /** Opens the confirm box; nothing moves until it is confirmed. */
    ask: (account: AccountV1) => {
      press();
      setRule("");
      setAsking(outage(account));
      void readRule().then(setRule);
    },
    reconnect: async (account: AccountV1) => {
      press();
      set(account, { busy: "reconnect" });
      const up = await postReconnect(account.name);
      set(account, { note: up ? "" : "Tried just now: still down" });
      done?.();
    },
    /** The confirm box of the account asked about, over the Tasks `down` holds for it now. */
    box: (down: Down[]) => {
      const asked = down.find((d) => outage(d.account) === asking);
      const cancel = () => setAsking(null);
      return (
        asked &&
        asked.tasks.length > 0 && (
          <SwitchConfirm {...asked} {...{ clock, rule, lone, cancel }} confirm={() => move(asked)} />
        )
      );
    },
  };
}

/** The buttons a down account offers; with no `ask`, as when it holds no Task a switch moves, only the reconnect. */
export function AccountButtons({ offer, ask, reconnect }: { offer: Offer; ask?: () => void; reconnect: () => void }) {
  return (
    <span className="offer">
      {ask && (
        <button type="button" disabled={!!offer.busy} onClick={ask}>
          {offer.busy === "switch" ? "Switching…" : "Switch to another account"}
        </button>
      )}
      <button type="button" disabled={!!offer.busy} onClick={reconnect}>
        {offer.busy === "reconnect" ? "Reconnecting…" : "Try to reconnect"}
      </button>
    </span>
  );
}

/** Why a held Task's account is down, and the offers for that Task alone; nothing while the account is up. Stays mounted
 *  then, to hand the focus to `home`. The confirm box is drawn on the page's body, clear of the styles around it. */
export function TaskAccountOffer({
  task,
  waiting,
  clock,
  home,
}: {
  task: Held;
  waiting: Roles["waiting"];
  clock: ClockMode;
  home: () => HTMLElement | null;
}) {
  const offers = useAccountOffers(clock, home, undefined, true);
  const down = downAccounts([task], waiting);
  if (!down[0]) return null;
  const { account, tasks } = down[0];
  const offer = offers.of(account);
  const lead = [`Account ${account.name} is down`, sinceWords(account, clock)].filter(Boolean).join(" ");
  return (
    <div className="tdown">
      <div className="txt">{[lead, account.downReason].filter(Boolean).join(" · ")}</div>
      <AccountButtons
        offer={offer}
        ask={tasks.length || offer.busy === "switch" ? () => offers.ask(account) : undefined}
        reconnect={() => void offers.reconnect(account)}
      />
      {offer.note && <div role="status">{offer.note}</div>}
      {createPortal(offers.box(down), document.body)}
    </div>
  );
}

function SwitchConfirm({
  account,
  tasks,
  clock,
  rule,
  lone,
  cancel,
  confirm,
}: Down & { clock: ClockMode; rule: string; lone: boolean; cancel: () => void; confirm: () => void }) {
  useBoxKeys(cancel, confirm);
  const one = tasks.length === 1;
  const what = lone ? "this Task" : taskCount(tasks.length);
  return (
    <div id="efa" onClick={(event) => event.target === event.currentTarget && cancel()}>
      <div className="box" role="alertdialog" aria-modal="true" aria-label={`Switch ${what} to another account`}>
        <h3>Switch {what} to another account?</h3>
        <div className="k">
          Account {account.name} is down · {downWords(account, clock)}
        </div>
        <div className="lead">
          {one ? "It restarts" : "They restart, one at a time,"} on the account Admin's rule picks
          {rule && `: ${rule}`}.
        </div>
        <div className="rules" role="list" aria-label="What is left behind">
          <div className="warn" role="listitem">
            <span className="g" aria-hidden="true">
              ⚠
            </span>
            <div>
              Work {one ? "its session" : "their sessions"} had not pushed stays on {account.name}'s machine, which
              cannot be reached.
            </div>
          </div>
        </div>
        <div className="row">
          <span className="hint">Esc cancels · Ctrl+Enter confirms</span>
          <span className="sp" />
          <button type="button" autoFocus onClick={cancel}>
            Cancel
          </button>
          <button type="button" className="danger" onClick={confirm}>
            Switch {lone ? "Task" : what}
          </button>
        </div>
      </div>
    </div>
  );
}
