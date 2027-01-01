// The Accounts card: which account takes the next session, and each account's state and usage, with what a down one offers.
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { apiFetch } from "../../api/apiFetch";
import type { AccountV1, Roles } from "../../api";
import {
  AccountButtons,
  RULES,
  accountKey,
  downAccounts,
  useAccountOffers,
  type Held,
} from "../../shared/accountSwitch";
import { clockHm, type ClockMode } from "../../shared/clock";
import { upper } from "../../shared/upper";
import { useViewActive } from "../../shared/Kept";
import { Outcome } from "./Outcome";
import { Seg } from "./Seg";
import { useAccountPick } from "./accountPick";

/** Each rule and what it does, in the order the card lists them. */
const CHOICES: readonly (readonly [string, string])[] = [
  ["highWater", "The first account listed until its usage reaches the mark, then the next"],
  ["closestRefresh", "Room first, then the weekly window that resets soonest"],
  ["roundRobin", "Each account in turn, skipping one that is full or down"],
  [
    "manualTarget",
    "New sessions always on the account you pick, none while it is full or down; a reopened conversation keeps its own account",
  ],
];
const OPTIONS = CHOICES.map(([rule]) => [rule, RULES[upper(rule)]] as const);
/** Each choice for a task whose account runs out, its button and what it does. */
const OUT_OF_USAGE = [
  ["SWITCH", "Switch account", "A task at work moves to the next account with room"],
  ["PAUSE", "Pause", "A task at work waits for its own account's usage to reset, even while another has room"],
] as const;
const OUT_OPTIONS = OUT_OF_USAGE.map(([choice, label]) => [choice, label] as const);

const WINDOWS = [
  ["five_hour", "5-hour"],
  ["seven_day", "Weekly"],
] as const;

const firstChoice = () => document.querySelector<HTMLElement>("#accounts .seg button");

/** High water's mark, saved once it is a whole percent other than the kept one. */
function Mark({ mark, saving, save }: { mark: number; saving: boolean; save: (percent: number) => void }) {
  const [text, setText] = useState(String(mark));
  const value = Number(text);
  const valid = Number.isInteger(value) && value >= 1 && value <= 100;
  return (
    <div className="hours pct">
      <span className="lb2">Mark</span>
      <input
        type="number"
        min={1}
        max={100}
        value={text}
        aria-label="High water mark"
        onChange={(e) => setText(e.target.value)}
      />
      <span className="lb2">% used</span>
      <button
        type="button"
        className="btn go"
        disabled={!valid || value === mark || saving}
        onClick={() => save(value)}
      >
        Save
      </button>
    </div>
  );
}

function NextAccount({ names, active }: { names: string[]; active: boolean }) {
  const { rule, target, mark, outOfUsage, outcomes, saving, pick, aim, setMark, setOutOfUsage } =
    useAccountPick(active);
  const chosen = CHOICES.find(([choice]) => upper(choice) === upper(rule));
  const out = OUT_OF_USAGE.find(([choice]) => choice === upper(outOfUsage));
  return (
    <>
      <div className="row pickrow">
        <div className="lb">Next session goes to</div>
        <div className="hint">{chosen?.[1]}</div>
        <Seg
          label="Next session goes to"
          value={chosen?.[0] ?? ""}
          options={OPTIONS}
          onPick={(choice) => pick(choice, names)}
        />
        {upper(rule) === "HIGHWATER" && mark !== undefined && (
          <Mark key={mark} mark={mark} saving={saving} save={setMark} />
        )}
        {upper(rule) === "MANUALTARGET" && (
          <div className="hours">
            <span className="lb2">{target ? "Account" : "Pick an account"}</span>
            <Seg label="Account" value={target} options={names.map((name) => [name, name] as const)} onPick={aim} />
          </div>
        )}
        <Outcome saved={outcomes.next} />
      </div>
      <div className="row pickrow">
        <div className="lb">When an account runs out</div>
        <div className="hint">{out?.[2]}</div>
        <Seg label="When an account runs out" value={out?.[0] ?? ""} options={OUT_OPTIONS} onPick={setOutOfUsage} />
        <Outcome saved={outcomes.usage} />
      </div>
    </>
  );
}

/** The session counts and usage as last read: the stream sends an account only when its state changes, so they are
 *  read when the view opens and after a switch or reconnect made here. Each is held by the record the stream had sent,
 *  so an account it sends again shows its own. The state is the stream's alone. */
function useFigures(accounts: AccountV1[], active: boolean) {
  const [figures, setFigures] = useState(new Map<AccountV1, Pick<AccountV1, "liveSessions" | "usage">>());
  const told = useRef(accounts);
  useEffect(() => {
    told.current = accounts;
  }, [accounts]);
  const read = useCallback(async () => {
    const asked = told.current; // an account sent while the server answers is newer than the answer
    try {
      const response = await apiFetch("/api/v1/accounts");
      if (!response.ok) return;
      const listed = (await response.json()) as { accounts: AccountV1[] };
      const now = new Map(listed.accounts.map((a) => [accountKey(a), a]));
      setFigures(new Map(asked.map((a) => [a, now.get(accountKey(a)) ?? a])));
    } catch {
      // the figures the stream sent stay
    }
  }, []);
  useEffect(() => {
    if (active) void read();
  }, [active, read]);
  return { figures, read };
}

interface Props {
  accounts: AccountV1[];
  tasks: Held[];
  waiting: Roles["waiting"];
  clock: ClockMode;
}

export function AccountsCard({ accounts, tasks, waiting, clock }: Props) {
  const active = useViewActive();
  const { figures, read } = useFigures(accounts, active);
  const offers = useAccountOffers(clock, firstChoice, read);
  const holding = downAccounts(tasks, waiting);
  return (
    <section className="card ap" id="accounts">
      <h2>
        Accounts <span className="c">where sessions run</span>
      </h2>
      <NextAccount names={accounts.map((a) => a.name)} active={active} />
      {accounts.map((account) => {
        const { name, harness, adapter, downReason, downSince } = account;
        const { liveSessions, usage } = figures.get(account) ?? account;
        const down = upper(account.state) === "DOWN";
        const offer = offers.of(account);
        const movable = holding.find((d) => accountKey(d.account) === accountKey(account))?.tasks.length;
        const since = downSince == null ? null : `Down since ${clockHm(downSince, clock)}`;
        return (
          <div className={`row acct${down ? " down" : ""}`} key={accountKey(account)}>
            <div>
              <div className="lb">
                <i aria-hidden="true" />
                {name}
              </div>
              <div className="hint">
                {[harness, upper(adapter ?? "") === "SSH" ? "SSH" : adapter].filter(Boolean).join(" · ")}
                <br />
                {liveSessions} session{liveSessions === 1 ? "" : "s"}
              </div>
            </div>
            <div>
              <div className="dims">
                {WINDOWS.map(([window, label]) => {
                  const used = (usage?.[window] as { used_percentage?: number } | undefined)?.used_percentage;
                  return (
                    typeof used === "number" && (
                      <div className="dm" key={window}>
                        <div className="r">
                          <span>{label}</span>
                          <b>{Math.round(used)}%</b>
                        </div>
                        <div className="m">
                          <i style={{ width: `${Math.min(100, used)}%` }} />
                        </div>
                      </div>
                    )
                  );
                })}
              </div>
              {down && (
                <div className="downed">
                  <span className="dn-why">{[since, downReason].filter(Boolean).join(" · ")}</span>
                  <AccountButtons
                    offer={offer}
                    ask={movable || offer.busy === "switch" ? () => offers.ask(account) : undefined}
                    reconnect={() => void offers.reconnect(account)}
                  />
                  {offer.note && (
                    <span className="dn-note" role="status">
                      {offer.note}
                    </span>
                  )}
                </div>
              )}
            </div>
          </div>
        );
      })}
      {/* outside #admin, whose row rules would restyle the box's own row */}
      {active && createPortal(offers.box(holding), document.body)}
    </section>
  );
}
