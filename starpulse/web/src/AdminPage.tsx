// The Admin view with the Scheduler, Accounts and Theme cards it hosts: one module, so the page loads them as one chunk when Admin first opens.
import { useState } from "react";
import { AccountsCard } from "./features/admin/AccountsCard";
import { Admin } from "./features/admin/Admin";
import type { AdminStore } from "./features/admin/adminPrefs";
import type { BoardKeepStore } from "./features/admin/boardKeep";
import { ThemeCard } from "./features/admin/theme/ThemeCard";
import type { ThemeStore } from "./features/admin/theme/themeStore";
import { QuietHoursStore } from "./features/scheduler/quietHours";
import { SchedulerCard } from "./features/scheduler/SchedulerCard";
import { SchedulerStore } from "./features/scheduler/scheduler";
import type { HudState } from "./render/hud";

interface Props {
  store: AdminStore;
  theme: ThemeStore;
  board: BoardKeepStore;
  /** The accounts, and the Tasks a down one holds. */
  hud: Pick<HudState, "accounts" | "cards" | "roles">;
}

export function AdminPage({ store, theme, board, hud }: Props) {
  const [quiet] = useState(() => new QuietHoursStore());
  const [scheduler] = useState(() => new SchedulerStore());
  return (
    <Admin
      store={store}
      board={board}
      theme={<ThemeCard theme={theme} />}
      scheduler={(clock) => <SchedulerCard store={scheduler} quiet={quiet} clock={clock} />}
      accounts={(clock) => (
        <AccountsCard accounts={hud.accounts} tasks={hud.cards} waiting={hud.roles.waiting} clock={clock} />
      )}
    />
  );
}
