// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { Kanban } from "../../templates/kanban/Kanban";
import type { HudState } from "../../render/hud";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { MoveStore } from "./move";
import { StartStore } from "./start";
import { card } from "../../tests/cards";

let host: HTMLDivElement, root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("a Waiting task's card", () => {
  it("names the open event it waits on with no session held", () => {
    const cards = [{ ...card("TASK-1", LIFECYCLE_ROLES.waiting!), waitsOn: ["starpulse.deploy.applied"] }];
    const hud = { cards, names: {}, roles: LIFECYCLE_ROLES } as unknown as HudState;
    const moves = new MoveStore(async () => ({ ok: true }) as never);
    act(() =>
      root.render(
        <Kanban
          hud={hud}
          moves={moves}
          starts={new StartStore((async () => ({})) as never, moves)}
          compact={false}
          starMap={() => {}}
          searchSlot={null}
          outlineSlot={null}
          onQuery={() => {}}
        />,
      ),
    );

    expect(host.querySelector(".card[data-id=TASK-1] .foot")!.textContent).toContain(
      "awaiting starpulse.deploy.applied",
    );
  });
});
