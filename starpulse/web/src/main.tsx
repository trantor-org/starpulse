import "./style.css";
import { boot } from "./boot";
import { loadKanban } from "./kanbanView";
import { loadFonts } from "./render/fonts";
import { needed } from "./shared/needed";

void loadFonts();

// the Board draws from this chunk; the React page (navigator, the other views) is a chunk that mounts after that frame
boot(
  () => void needed(import("./mount")),
  (view) => {
    if (view === "kanban") void loadKanban();
    else if (view === "clusters") void import("./features/clusters/Clusters");
  },
);
