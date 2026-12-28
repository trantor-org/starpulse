import type { ClusterCell } from "../../api";
import { numberOf } from "./clustersModel";
import { lower } from "../../shared/upper";

/** What a click on the hovered cell does, in the words its tooltip ends with. */
export type Action = "open this sector" | { drill: number } | "open the task";

const actionText = (action: Action) =>
  typeof action === "object" ? `click to drill into the ${action.drill} tasks it holds` : `click to ${action}`;

/** The tooltip at the pointer: the task's id, lane, title, type, milestone, what it waits on and holds, and what a click does. */
export function ClusterTip({
  cell,
  at,
  action,
  tone,
}: {
  cell: ClusterCell;
  at: { x: number; y: number };
  action: Action;
  tone: string | undefined;
}) {
  const style = {
    left: Math.max(8, Math.min(at.x + 14, innerWidth - 350)),
    top: Math.max(8, Math.min(at.y + 14, innerHeight - 230)),
  };
  return (
    <div id="cl-tip" role="tooltip" style={style}>
      <div className="tip-h">
        <b>{cell.id}</b>
        <span className="tip-l" data-role={tone}>
          ● {cell.lane}
        </span>
      </div>
      <div className="tip-t">{cell.title}</div>
      <div className="tip-g">
        <span>type</span>
        <span>{lower(cell.type)}</span>
        {cell.milestone && (
          <>
            <span>milestone</span>
            <span>{cell.milestone}</span>
          </>
        )}
        <span>waits on</span>
        <span>{cell.waitsOn.length ? cell.waitsOn.map(numberOf).join(", ") : "nothing open"}</span>
        <span>holds</span>
        <span>{cell.heldDirect ? `${cell.heldDirect} directly, ${cell.held} in all` : "nothing"}</span>
        {cell.waitsOn.length > 1 && cell.drawnUnder && (
          <>
            <span>drawn under</span>
            <span>{numberOf(cell.drawnUnder)}, the one holding most</span>
          </>
        )}
      </div>
      <div className="tip-act">{actionText(action)}</div>
    </div>
  );
}
