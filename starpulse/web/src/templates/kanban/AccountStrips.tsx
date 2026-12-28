// One strip per down account that holds Tasks, between the filters and the lanes.
import {
  AccountButtons,
  downAccounts,
  downWords,
  taskCount,
  useAccountOffers,
  useViewActive,
  type ClockMode,
  type KanbanTask,
  type Roles,
} from "../../host/kanban";

const firstCard = () => document.querySelector<HTMLElement>("#cols .card");

interface Props {
  tasks: KanbanTask[];
  waiting: Roles["waiting"];
  clock: ClockMode;
}

export function AccountStrips({ tasks, waiting, clock }: Props) {
  const offers = useAccountOffers(clock, firstCard);
  const active = useViewActive();
  const down = downAccounts(tasks, waiting);
  return (
    <>
      {down.length > 0 && (
        <div id="strips">
          {down.map(({ account, tasks: movable, held }) => {
            const offer = offers.of(account);
            return (
              <div className="strip" role="alert" key={`${account.harness}/${account.name}`}>
                <span className="txt">
                  <b>Account {account.name} is down</b> · {downWords(account, clock)} · {taskCount(held)}
                </span>
                <AccountButtons
                  offer={offer}
                  ask={movable.length || offer.busy === "switch" ? () => offers.ask(account) : undefined}
                  reconnect={() => void offers.reconnect(account)}
                />
                {offer.note && (
                  <span className="dn-note" role="status">
                    {offer.note}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      )}
      {active && offers.box(down)}
    </>
  );
}
