// The Admin view with the Scheduler and Theme cards it hosts: one module, so the page loads them as one chunk when Admin first opens.
import { useState } from "react";
import { Admin } from "./features/admin/Admin";
import type { AdminStore } from "./features/admin/adminPrefs";
import type { BoardKeepStore } from "./features/admin/boardKeep";
import { ThemeCard } from "./features/admin/theme/ThemeCard";
import type { ThemeStore } from "./features/admin/theme/themeStore";
import { QuietHoursStore } from "./features/scheduler/quietHours";
import { SchedulerCard } from "./features/scheduler/SchedulerCard";
import { SchedulerStore } from "./features/scheduler/scheduler";

export function AdminPage({ store, theme, board }: { store: AdminStore; theme: ThemeStore; board: BoardKeepStore }) {
  const [quiet] = useState(() => new QuietHoursStore());
  const [scheduler] = useState(() => new SchedulerStore());
  return (
    <Admin
      store={store}
      board={board}
      theme={<ThemeCard theme={theme} />}
      scheduler={(clock) => <SchedulerCard store={scheduler} quiet={quiet} clock={clock} />}
    />
  );
}
