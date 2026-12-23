import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Card } from "../../templates/kanban/Kanban";
import { LIFECYCLE_ROLES } from "../../tests/lifecycleRoles";
import { card } from "../../tests/cards";

const PARK = { id: "TASK-9", source: "incident.ci.wedged" };
const draw = (parks: (typeof PARK)[] | undefined, compact = false) =>
  renderToStaticMarkup(
    <Card
      task={card("TASK-1", "waiting", { openParks: parks })}
      now={160}
      marks={{}}
      names={{}}
      roles={LIFECYCLE_ROLES}
      onOpen={() => {}}
      dismiss={() => {}}
      compact={compact}
    />,
  );

describe("a card an incident parked", () => {
  it.each([false, true])("names the incident's owner under its id (compact: %s)", (compact) => {
    expect(draw([PARK], compact)).toMatch(
      /<div class="top">.*<\/div><div class="inc" title="Parked by incident.ci.wedged"><span class="nw">⚡ incident<\/span> · <span class="nw">TASK-9<\/span><\/div>/,
    );
  });

  it("draws no incident line without a park", () => {
    expect(draw(undefined)).not.toContain("⚡");
  });
});
