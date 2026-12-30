// The Kanban view: the Board's open tasks as six columns of milestone buckets, with drag and modal moves and sessions started from a card.
// Its host (host/kanban.ts) answers what it draws; this draws it and keeps the operator's Interaction state.
import {
  Fragment,
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  startTransition,
  useDeferredValue,
  useSyncExternalStore,
  type CSSProperties,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import {
  ArchiveDialog,
  CLOSED,
  ChoiceMenu,
  MilestoneOutline,
  NewTaskAction,
  PHONE,
  DetailCache,
  SearchClear,
  TaskDialog,
  UnreadNote,
  Viewport,
  ViewportRow,
  WarnConfirm,
  actorFault,
  ago,
  type ClockMode,
  applySuggestion,
  archiveDialogKey,
  browserStorage,
  canDrag,
  ciTone,
  clearFilters,
  codeParts,
  dropAsks,
  fetchSpend,
  fetchWhole,
  filtersActive,
  frozenNote,
  hideMilestone,
  hideTask,
  judgedBy,
  linkedTask,
  loadPrefs,
  mergeRows,
  modelsOf,
  offBoardTask,
  pageBuild,
  taskWrites,
  FreezeDialog,
  postFreeze,
  recordOf,
  runsOn,
  savePrefs,
  sessionChip,
  sessionNickname,
  show,
  showAll,
  stackStep,
  standingOf,
  startLane,
  startable,
  targets,
  timeToPaint,
  toggleFold,
  unstacked,
  useKanbanBoard,
  useMarkDrawn,
  usePhone,
  useScrollRest,
  useTaskDialog,
  useViewActive,
  warnsOf,
  withRecordPulls,
  withoutFilters,
  laneTotal,
  type Asking,
  type Claiming,
  type Failed,
  type Harnesses,
  type HudState,
  type KanbanTask,
  type MoveStore,
  type PhaseAt,
  type Pick,
  type Prefs,
  type Pull,
  type Refusal,
  type Roles,
  type Stack,
  type StackEvent,
  type StackOpen,
  type StartStore,
  type Target,
  type TaskSpend,
  type TaskWhole,
  type TaskRecord,
  lower,
  upper,
} from "../../host/kanban";
import { AccountStrips } from "./AccountStrips";

/** A milestone's header: the key the snapshot carries, or the bucket for tasks with none. */
const milestoneName = (milestone: string) => milestone || "No milestone";
/** A machine event this recent still pulses on its card, in seconds. */
const HOT_S = 120;

/** A model and effort as the start question draws them: `deep · high`. */
const agentText = (model?: string, effort?: string) => [model, effort].filter(Boolean).map(lower).join(" · ");
/** An assignee as a card draws it: a session URL is its nickname. */
const shortAssignee = (a: string) => sessionNickname(a) ?? a.replace(/^@/, "");
/** A card draws this many PR chips; the rest fold into one `+N` chip whose hover lists them. */
const SHOWN_PRS = 3;
const checksClass = (p: Pull) =>
  p.merged ? "merged" : p.closed ? "closed" : upper(p.checks) === "FAILING" ? "fail" : lower(p.checks);
const pullClass = (p: Pull) => `${checksClass(p)}${p.conflicting && !p.merged && !p.closed ? " conflict" : ""}`;
const pullState = (p: Pull) =>
  [
    p.merged ? "merged" : p.closed ? "closed" : `checks ${lower(p.checks)}`,
    p.conflicting && !p.merged && !p.closed && "merge conflict",
    p.threads && `${p.threads} open review threads`,
  ]
    .filter(Boolean)
    .join(", ") + (p.stale ? " (not read yet)" : "");
/** The `+N` chip's state: the worst among the PRs it hides, so a failure or conflict past the third still shows. */
const RANK = ["fail", "pending", "pass", "none", "merged", "closed"];
const worstClass = (pulls: Pull[]) => {
  const worst = pulls.map(checksClass).sort((a, b) => RANK.indexOf(a) - RANK.indexOf(b))[0];
  return `${worst}${pulls.some((p) => p.conflicting && !p.merged && !p.closed) ? " conflict" : ""}`;
};

/** Each pull request's chip, its state dot always drawn: the card's CI line says the CI machine's state, not the PR's merge, queue or conflict. */
function PullChips({ pulls }: { pulls: Pull[] }) {
  if (!pulls.length) return null;
  const rest = pulls.slice(SHOWN_PRS);
  return (
    <span className="prs">
      {pulls.slice(0, SHOWN_PRS).map((p) => (
        <span key={p.url} className={`pr ${pullClass(p)}`} title={`#${p.number} ${pullState(p)}`}>
          <i />#{p.number}
          {p.threads > 0 && <span className="th"> ⌁{p.threads}</span>}
        </span>
      ))}
      {rest.length > 0 && (
        <span
          className={`pr more ${worstClass(rest)}`}
          title={rest.map((p) => `#${p.number} ${pullState(p)}`).join("\n")}
        >
          +{rest.length}
        </span>
      )}
    </span>
  );
}

/** What a card shows beyond its task: a move still being saved, a refusal, that it is the one lifted, a session it waits on, or a start that failed. */
interface Marks {
  saving?: boolean;
  refusal?: Refusal;
  lifted?: boolean;
  claim?: Claiming;
  failed?: Failed;
}
const stop = (e: React.SyntheticEvent) => e.stopPropagation();

const Reason = ({ text }: { text: string }) => (
  <>{codeParts(text).map((p, i) => (p.code ? <code key={i}>{p.text}</code> : p.text))}</>
);

/** The writer's or the guard's refusal, with the skill that satisfies it, on the card that was refused. */
function RefusalNote({
  refusal,
  names,
  dismiss,
}: {
  refusal: Refusal;
  names: Record<string, string>;
  dismiss: () => void;
}) {
  return (
    <div className="refusal">
      <div className="k">
        Move to {names[refusal.to] ?? refusal.to} refused · stayed in {names[refusal.from] ?? refusal.from}
      </div>
      <Reason text={refusal.reason} />
      <div className="via">
        {refusal.skill && (
          <>
            Satisfied by&nbsp;<span className="skill">{refusal.skill}</span>
          </>
        )}
        <button
          className="dismiss"
          onClick={(e) => {
            e.stopPropagation();
            dismiss();
          }}
          onPointerDown={(e) => e.stopPropagation()}
        >
          dismiss
        </button>
      </div>
    </div>
  );
}

/** A session start that failed, on the card it returned. */
function StartNote({ failed, names, dismiss }: { failed: Failed; names: Record<string, string>; dismiss: () => void }) {
  const lane = names[failed.from] ?? failed.from;
  return (
    <div className="refusal">
      <div className="k">Session did not start · back in {lane}</div>
      <Reason text={failed.reason} />
      <div className="via">
        <button
          className="dismiss"
          onClick={(e) => {
            e.stopPropagation();
            dismiss();
          }}
          onPointerDown={stop}
        >
          dismiss
        </button>
      </div>
    </div>
  );
}

/** Where a card sits in the hovered card's chain: the hovered card ("alone" when its chain is empty), a Waiting task it holds or an open task it waits on. */
export type Chain = "self" | "alone" | "holds" | "waits";

/** A task card; compact keeps the id, pull request, title and machine line and drops the footer of dependencies, assignee and time in the lane. */
export function Card({
  task,
  holds = 0,
  chain,
  under = false,
  links,
  cross,
  onCross,
  now,
  marks,
  names,
  roles,
  compact = false,
  onOpen,
  onPress,
  onPlay,
  onHover,
  dismiss,
  dismissStart,
  style,
}: {
  task: KanbanTask;
  holds?: number;
  chain?: Chain;
  /** Whether this card sits under a stack's top card, and while that stack is unstacked the open tasks it waits on. */
  under?: boolean;
  links?: string[];
  /** The Waiting blockers in other milestones, each drawn as a link badge in the footer that opens that task through `onCross`. */
  cross?: KanbanTask[];
  onCross?: (id: string) => void;
  now: number;
  marks: Marks;
  names: Record<string, string>;
  roles: Roles;
  compact?: boolean;
  onOpen: () => void;
  onPress?: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPlay?: () => void;
  onHover?: (on: boolean) => void;
  dismiss: () => void;
  dismissStart?: () => void;
  style?: CSSProperties;
}) {
  const live = task.live,
    claim = marks.claim,
    fault = actorFault(task.pauseReason);
  const playing = onPlay && !claim && startLane(task, roles);
  const cls = [
    "card",
    chain && `chain-${chain}`,
    under && "under",
    task.frozen && "frozen",
    task.downAccount && "adown",
    compact && "compact",
    playing && "startable",
    marks.saving && "saving",
    (marks.refusal || marks.failed) && "bad",
    marks.lifted && "ghost",
    claim && "claiming",
  ]
    .filter(Boolean)
    .join(" ");
  const session = sessionChip(task, now),
    total = claim || marks.saving ? null : laneTotal(task, now, roles);
  const working = roles.working ? task.moves[roles.working] : undefined;
  const guard = working?.allowed === false ? working.reason : "";
  return (
    <div
      className={cls}
      role="button"
      tabIndex={0}
      data-id={task.id}
      style={style}
      title={
        task.frozen
          ? frozenNote(task.frozen)
          : chain === "self"
            ? "outlined: Waiting tasks it holds and open tasks it waits on"
            : undefined
      }
      onClick={onOpen}
      onPointerDown={onPress}
      onPointerEnter={onHover && (() => onHover(true))}
      onPointerLeave={onHover && (() => onHover(false))}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onOpen())}
    >
      <div className="top">
        <span className="id">{task.id}</span>
        {task.frozen && (
          <span className="ice" role="img" aria-label={frozenNote(task.frozen)} title={frozenNote(task.frozen)}>
            ❄
          </span>
        )}
        <PullChips pulls={task.prs} />
      </div>
      {task.openParks?.map((p) => (
        <div key={p.id} className="inc" title={`Parked by ${p.source}`}>
          <span className="nw">⚡ incident</span> · <span className="nw">{p.id}</span>
        </div>
      ))}
      {links && links.length > 0 && (
        <div className="uw">
          <span className="nw">⧗ waits on</span>{" "}
          {links.map((id, i) => (
            <Fragment key={id}>
              {i > 0 && ", "}
              <span className="nw">{id}</span>
            </Fragment>
          ))}
        </div>
      )}
      <div className="t">{task.title}</div>
      {fault && (
        <span className="fault" title={fault}>
          actor error
        </span>
      )}
      {claim ? (
        <div className="mach sess">
          <span className="p" />
          <b>session</b>
          <span className="s">· {upper(claim.phase) === "STARTING" ? "starting" : "waiting for claim"}</span>
        </div>
      ) : task.phase && task.lane === roles.working ? (
        <PhaseTrack at={task.phase} hot={now - task.phase.at < HOT_S} />
      ) : (
        live && (
          <div className={`mach${now - live.at < HOT_S ? " hot" : ""}`}>
            <span
              className={[
                "p",
                live.source && "mapped",
                live.machine === "ci" && ciTone(live.state) !== "phase" && ciTone(live.state),
              ]
                .filter(Boolean)
                .join(" ")}
              title={[
                live.source ? `mapped from ${live.source}` : `on the ${live.machine} machine`,
                now - live.at < HOT_S && "moved now",
              ]
                .filter(Boolean)
                .join(", ")}
            />
            <b>{live.machine}</b>
            {live.skill && (
              <span className="s skill" title="The skill this phase runs">
                · {live.skill}
              </span>
            )}
            <span className="s">· {lower(live.state).replace(/_/g, " ")}</span>
            <span className="ago">{ago(now - live.at)}</span>
          </div>
        )
      )}
      {task.lane === roles.verifying && (
        <div className="mach verifying" title="Merged; its post-merge QA waits on the deploy apply and the pin move">
          <span className="p" />
          <b>QA</b>
          <span className="s">
            ·{" "}
            {lower(task.machines.find((m) => m.machine === "verify")?.state ?? live?.state ?? "merged").replace(
              /_/g,
              " ",
            )}
          </span>
        </div>
      )}
      {!compact && (
        <div className="foot">
          {holds > 0 && (
            <span className="holds" title={`holds ${holds} Waiting task${holds === 1 ? "" : "s"}`}>
              ⛓{holds}
            </span>
          )}
          {task.waitsOn?.map((w) => (
            <span key={w} className="who sess" title="The Waiting task resumes when this event arrives.">
              awaiting {w}
            </span>
          ))}
          {task.openDeps > 0 && (
            <span
              className="dep"
              title={`${task.openDeps} open ${task.openDeps === 1 ? "dependency" : "dependencies"}`}
            >
              ⧗{task.openDeps}
            </span>
          )}
          {cross?.map((d) => (
            // a button of its own on the card: it opens the blocker, so the click, press and keys that would open or lift the card stop here
            <button
              key={d.id}
              className="xm"
              title={`Waits on ${d.id} in ${d.milestone || "No milestone"} (Waiting): open it`}
              onClick={(e) => {
                e.stopPropagation();
                onCross?.(d.id);
              }}
              onPointerDown={stop}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && e.stopPropagation()}
            >
              ↗ <span className="nw">{d.milestone || "no milestone"}</span> · <span className="nw">{d.id}</span>
            </button>
          ))}
          {/* one box holds the footer's right end, so a time that wraps off the assignee's line stays on the right */}
          <span className="end">
            <span className="who">{task.assignee ? shortAssignee(task.assignee) : "unassigned"}</span>
            {session &&
              (session.kind === "awaiting" ? (
                <span className="who sess" title="The task actor holds the session until this event ends the wait.">
                  awaiting {session.what}
                </span>
              ) : session.kind === "idle" ? (
                <span
                  className="who sess"
                  title={`The holder session finished its last turn ${session.age} ago and has not started another.`}
                >
                  session idle {session.age}
                </span>
              ) : (
                <span className="who sess unknown" title="No running session with a transcript holds this task.">
                  session unknown
                </span>
              ))}
            {total && (
              <span
                className={`worked ${total.tone}`.trim()}
                title={`${names[task.lane] ?? task.lane} ${total.text} in total over ${total.stays} stay${total.stays === 1 ? "" : "s"}${total.budget ? `, budget ${total.budget}` : ""}`}
              >
                {total.text}
              </span>
            )}
          </span>
        </div>
      )}
      {playing && (
        // a full-height strip on the card's right edge, so a near miss lands on the card and opens the task
        <button
          className="play edge"
          title={guard || "Start a session"}
          aria-label={`Start ${task.id}`}
          disabled={!startable(task, roles)}
          onClick={(e) => {
            e.stopPropagation();
            onPlay();
          }}
          onPointerDown={stop}
          // only the keys that would open the card stop here: the question ▶ asks still answers 1, 2 and Esc while ▶ keeps focus
          onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && e.stopPropagation()}
        >
          ▶
        </button>
      )}
      {marks.refusal && <RefusalNote refusal={marks.refusal} names={names} dismiss={dismiss} />}
      {marks.failed && <StartNote failed={marks.failed} names={names} dismiss={dismissStart ?? dismiss} />}
    </div>
  );
}

/** A station's place along the rail, in percent: the first at the left end, the last at the right, a lone one centred. */
const along = (k: number, n: number) => (n > 1 ? (k / (n - 1)) * 100 : 50);

/**
 * The phase track: the phase the task is in and the skill it runs, over every phase as a station, the marker at this one. The marker
 * glides at one speed to each new phase, a whole rail in 1.6 s, leaving a fading streak.
 */
function PhaseTrack({ at, hot }: { at: PhaseAt; hot: boolean }) {
  const n = at.track.length,
    i = at.track.findIndex((s) => s.id === at.phase);
  // the station drawn last render: a new phase streaks the glide to it
  const [was, setWas] = useState(i);
  const [streak, setStreak] = useState<{ from: number; to: number; n: number } | null>(null);
  const [glide, setGlide] = useState(0.3);
  if (was !== i) {
    const from = along(was, n),
      to = along(i, n);
    setWas(i);
    setStreak((s) => ({ from, to, n: (s?.n ?? 0) + 1 }));
    setGlide(Math.max(0.25, (1.6 * Math.abs(to - from)) / 100));
  }
  const phase = lower(at.phase).replace(/_/g, " "),
    named = at.skill !== undefined && upper(at.skill) === upper(at.phase);
  return (
    <div className="ph" title={at.skill && !named ? `${phase} · ${at.skill}` : phase}>
      <div className="chain">
        <b className={named ? "skill" : undefined} title={named ? "The skill this phase runs" : undefined}>
          {phase}
        </b>
        {at.skill && !named && (
          <span className="s skill" title="The skill this phase runs">
            · {at.skill}
          </span>
        )}
      </div>
      <div className="rail">
        <span className="ln" />
        {at.track.map((s, j) => (
          <span
            key={s.id}
            title={s.name}
            className={`st${j < i ? " past" : ""}`}
            style={{ left: `${along(j, n)}%`, "--k": j } as CSSProperties}
          />
        ))}
        {streak && (
          <span
            key={streak.n}
            className={`sk${streak.to < streak.from ? " back" : ""}`}
            style={{
              left: `${Math.min(streak.from, streak.to)}%`,
              width: `${Math.abs(streak.to - streak.from)}%`,
              animationDuration: `${glide + 0.4}s`,
            }}
          />
        )}
        <span
          className={`mk${hot ? " hot" : ""}`}
          style={{ left: `${along(i, n)}%`, transitionDuration: `${glide}s` }}
        />
      </div>
    </div>
  );
}

/** How a stack's cards are drawn: the card for a task, with what the stack adds to it. */
const HANDLERS = new Set(["onCross", "onOpen", "onPress", "onPlay", "onHover", "dismiss", "dismissStart"]);
const same = (a: unknown, b: unknown) => {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x, i) => x === b[i]);
  if (a && b && typeof a === "object" && typeof b === "object") {
    const x = a as Record<string, unknown>,
      y = b as Record<string, unknown>;
    return Object.keys({ ...x, ...y }).every((k) => x[k] === y[k]);
  }
  return false;
};
/** The clock only reaches a card through its machine line, its phase track, its session chip and its total (whose colour turns as its text does): the line's heat and age text, the track's heat and the two texts. */
const stamp = (t: KanbanTask, now: number, roles: Roles) =>
  `${laneTotal(t, now, roles)?.text ?? ""} ${t.live ? `${now - t.live.at < HOT_S} ${ago(now - t.live.at)}` : ""} ${t.phase ? now - t.phase.at < HOT_S : ""} ${JSON.stringify(sessionChip(t, now))}`;
/**
 * A card redraws when something it shows changes. Its handlers are rebuilt on every board render yet act on the same task through stable stores,
 * so only whether one is set counts, and a tick of the clock redraws only the cards whose stamp text moved.
 */
const BoardCard = memo(
  Card,
  (before, after) =>
    stamp(before.task, before.now, before.roles) === stamp(after.task, after.now, after.roles) &&
    Object.keys({ ...before, ...after }).every((k) => {
      const key = k as keyof typeof before;
      if (key === "now") return true;
      return HANDLERS.has(k) ? !before[key] === !after[key] : same(before[key], after[key]);
    }),
);

type DrawCard = (task: KanbanTask, extra?: { under?: boolean; links?: string[] }) => ReactNode;

/**
 * One Waiting stack. Folded, the top card is whole and one or two card edges peek below it; unstacked, the cards under it open downward,
 * pushing what is below, each saying what it waits on. The rest are always drawn so the unfold can animate; the style hides them folded.
 */
export function StackView({
  stack,
  state,
  onEvent,
  card,
}: {
  stack: Stack;
  state: StackOpen;
  onEvent: (e: StackEvent) => void;
  card: DrawCard;
}) {
  const open = unstacked(state),
    under = stack.members.slice(1);
  return (
    <div
      className={`stack${open ? " open" : ""}`}
      style={{ "--peek": `${Math.min(2, under.length) * 5}px` } as CSSProperties}
      onPointerEnter={() => onEvent("enter")}
      onPointerLeave={() => onEvent("leave")}
      onFocus={() => onEvent("focus")}
      onBlur={(e) => !e.currentTarget.contains(e.relatedTarget as Node | null) && onEvent("blur")}
      onKeyDown={(e) => e.key === "Escape" && onEvent("escape")}
    >
      {under.slice(0, 2).map((t, i) => (
        <div key={t.id} className="edge" style={{ "--i": i } as CSSProperties} />
      ))}
      <div className="spine" />
      {stack.hiddenTop && (
        <div className="hiddentop" title={`${stack.hiddenTop} holds this stack and the filters hide it`}>
          ↑ {stack.hiddenTop} hidden by filters
        </div>
      )}
      {card(stack.top)}
      <div className="rest">
        <div className="restin">
          {under.map((t) => card(t, { under: true, links: open ? stack.links.get(t.id) : undefined }))}
        </div>
      </div>
    </div>
  );
}

/** Milliseconds the pointer rests on a stack before it unstacks, so sweeping across a column does not open every stack it crosses. */
const INTENT_MS = 1000;

function OpenStack({ stack, card, enabled }: { stack: Stack; card: DrawCard; enabled: boolean }) {
  const [state, setState] = useState(CLOSED);
  const intent = useRef<number>(undefined);
  useEffect(() => () => clearTimeout(intent.current), []);
  const onEvent = (e: StackEvent) => {
    if (e === "enter") {
      if (enabled) intent.current = window.setTimeout(() => setState((s) => stackStep(s, "enter")), INTENT_MS);
      return;
    }
    if (e === "leave") clearTimeout(intent.current);
    setState((s) => stackStep(s, e));
  };
  return <StackView stack={stack} state={state} onEvent={onEvent} card={card} />;
}

/** A bucket's Waiting stacks: a task with nothing stacked under it is a plain card. */
export function Stacks({ stacks, card, enabled }: { stacks: Stack[]; card: DrawCard; enabled: boolean }) {
  return (
    <>
      {stacks.map((s) =>
        s.members.length > 1 ? <OpenStack key={s.top.id} stack={s} card={card} enabled={enabled} /> : card(s.top),
      )}
    </>
  );
}

/** The Waiting stack in the task modal: its members top first, each opening its own task. */
export function StackList({ stack, id, open }: { stack: Stack; id: string; open: (id: string) => void }) {
  return (
    <>
      {stack.members.map((t, i) => (
        <div key={t.id}>
          {i ? "↳ " : "▣ "}
          {t.id === id ? (
            <b>{t.id}</b>
          ) : (
            <button onClick={() => open(t.id)} title={t.title}>
              {t.id}
            </button>
          )}
        </div>
      ))}
    </>
  );
}

/** The Waiting column's strip: the tasks at the bottom of its chains, most held first, each opening its card. */
export function HeldBy({
  blockers: held,
  roles,
  open,
  hover,
}: {
  blockers: { task: KanbanTask; holds: number }[];
  roles: Roles;
  open: (id: string) => void;
  hover?: (id: string | null) => void;
}) {
  if (!held.length) return null;
  return (
    <div className="heldby">
      <span
        className="k"
        title="The tasks every Waiting chain ends at; finishing one releases the Waiting tasks it holds"
      >
        Held by
      </span>
      {held.slice(0, 3).map(({ task, holds }) => (
        <button
          key={task.id}
          className={`hb${task.lane === roles.attention ? " nh" : ""}`}
          onClick={() => open(task.id)}
          onPointerEnter={hover && (() => hover(task.id))}
          onPointerLeave={hover && (() => hover(null))}
          title={`${task.title} · ${lower(task.lane).replace(/_/g, " ")} · holds ${holds} Waiting task${holds === 1 ? "" : "s"}`}
        >
          {task.id}
          <b>⛓{holds}</b>
        </button>
      ))}
      {held.length > 3 && <span className="more">+{held.length - 3} more</span>}
    </div>
  );
}

/** Reload the page with `id` in its address, so the new build opens the task the old one was showing. */
const reloadOnto = (id: string) => {
  const q = new URLSearchParams(location.search);
  q.set("task", id);
  history.replaceState(null, "", `${location.pathname}?${q}${location.hash}`);
  location.reload();
};

function Modal({
  drawn,
  task: streamed,
  tasks,
  records,
  stack,
  names,
  roles,
  steps,
  marks,
  now,
  clock,
  milestones,
  close,
  open,
  hide,
  archive,
  ended,
  freeze,
  unfreeze,
  starMap,
  move,
  start,
  dismiss,
  dismissStart,
  saved,
}: {
  task: KanbanTask;
  tasks: KanbanTask[];
  records: DetailCache;
  stack?: ReactNode;
  names: Record<string, string>;
  roles: Roles;
  /** The step machines, which the page draws nowhere. */
  steps?: string[];
  marks: Marks;
  now: number;
  clock: ClockMode;
  milestones: string[];
  drawn: (id: string, whole: boolean) => void;
  close: () => void;
  open: (id: string) => void;
  hide: () => void;
  archive: () => void;
  ended?: string[];
  freeze: () => void;
  unfreeze: () => void;
  starMap: () => void;
  move: (to: string) => void;
  start: () => void;
  dismiss: () => void;
  dismissStart: () => void;
  saved: (record: TaskRecord) => void;
}) {
  // the snapshot's entry lacks the plan, notes, checks and the board's guards, and holds only some machine rows: the task's record read
  // answers all of them, its moves, milestone and docs at once. One read ahead draws at once; otherwise the entry draws until it lands.
  // Spend is its own read, sent beside the record so neither waits on the other
  const [held] = useState(() => records.fresh(streamed.id, streamed.lane));
  // what the last read answered, and the lane it was asked in: its move verdicts are that lane's
  const [read, setRead] = useState<{ whole: TaskWhole; lane: string } | null>(() => {
    const whole = (held ?? records.last(streamed.id, streamed.lane))?.got;
    return whole ? { whole, lane: streamed.lane } : null;
  });
  const [record, setRecord] = useState<TaskRecord | null>(() => (read ? recordOf(read.whole.task, roles) : null));
  const [spend, setSpend] = useState<TaskSpend | null>();
  // a read that fails is said, with a retry, rather than leaving the modal busy for good
  const [failed, setFailed] = useState<string | null>(null);
  const [reading, setReading] = useState(() => !held?.got);
  const [attempt, setAttempt] = useState(0);
  const [saves, setSaves] = useState(0);
  // a page whose build the server no longer serves may read through a route that build retired: a Retry repeats that call, a reload does not
  const outdated = useSyncExternalStore(pageBuild.subscribe, () => pageBuild.outdated());
  const usedHeld = useRef(false);
  const lastWriteAt = useSyncExternalStore(taskWrites.subscribe, () => taskWrites.at(streamed.id));
  // the two lanes a record's Start Criteria turn on, apart from `roles`, which each snapshot hands over anew
  const { done, waiting } = roles;
  const recordRead = useRef<number | null>(null);
  const readLane = useRef(read?.lane);
  useEffect(() => {
    let current = true;
    // a held read is awaited even once it has landed, since it may have landed after this render initialized `read`;
    // one read ahead that failed is read once more rather than shown, the click's own read is not
    const ahead =
      held && !usedHeld.current
        ? held.read.then((w) => (w || held.clicked ? w : fetchWhole(streamed.id)))
        : fetchWhole(streamed.id);
    const spending = held && !usedHeld.current ? held.spend : fetchSpend(streamed.id);
    usedHeld.current = true;
    // a failed re-read leaves what is drawn
    void spending.then((read) => current && setSpend((had) => read ?? had ?? null));
    // a click's read serves the one modal it opened: a later open reads again, a failed one too
    if (held?.clicked) records.forget(streamed.id);
    void ahead.then((w) => {
      if (!current) return;
      // the first read of a record, or a retry's, replaces it; a later one leaves the base an edit diffs against
      const adopt = recordRead.current !== attempt;
      setReading(false);
      if (w) {
        readLane.current = streamed.lane;
        setRead({ whole: w, lane: streamed.lane });
        const next = recordOf(w.task, { done, waiting });
        if (adopt) {
          recordRead.current = attempt;
          setRecord(next);
        }
        // the board ticks criteria itself, so both lists follow it; an open editor holds its own base until it ends
        else {
          const { start_criteria, acceptanceCriteria } = next;
          setRecord((had) => had && { ...had, start_criteria, acceptanceCriteria });
        }
      }
      // a failed re-read in the same lane leaves what is drawn; in another it leaves the menu unjudged, so it is shown
      const unreadMessage =
        w === undefined ? "The server could not be reached. Reload the page." : "The full record could not be read.";
      setFailed(!w && (adopt || readLane.current !== streamed.lane) ? unreadMessage : null);
    });
    return () => {
      current = false;
    };
  }, [held, records, streamed.id, streamed.lane, lastWriteAt, attempt, saves, done, waiting]);
  const whole = record !== null;
  const dialog = useTaskDialog();
  useEffect(() => {
    if (dialog && (whole || failed)) drawn(streamed.id, whole);
  }, [dialog, whole, failed, drawn, streamed.id]);
  // the snapshot's moves leave the board's guards unjudged: the menu offers the verdicts read for this lane
  const task = read && read.lane === streamed.lane ? judgedBy(streamed, standingOf(read.whole.moves)) : streamed;
  const full = useMemo(() => {
    // the record holds the task's row on every machine, the ones the page draws nowhere among them
    const drawn = read?.whole.rows.filter((r) => !steps?.includes(r.machine));
    const withRows = { ...task, machines: drawn ? mergeRows(drawn, task.machines) : task.machines };
    return record ? withRecordPulls(withRows, record, roles) : withRows;
  }, [task, read, record, roles, steps]);
  return (
    <TaskDialog
      view={dialog}
      task={full}
      tasks={tasks}
      record={record}
      detail={read?.whole.task ?? null}
      spend={spend}
      reading={reading}
      linked={read?.whole}
      stack={stack}
      lane={names[task.lane] ?? task.lane}
      names={names}
      roles={roles}
      now={now}
      clock={clock}
      open={open}
      milestones={milestones}
      saving={!!marks.saving}
      claiming={!!marks.claim}
      refusal={marks.refusal && <RefusalNote refusal={marks.refusal} names={names} dismiss={dismiss} />}
      startNote={marks.failed && <StartNote failed={marks.failed} names={names} dismiss={dismissStart} />}
      readNote={
        outdated ? (
          <div className="editrefusal" role="alert">
            <b>The board was updated since this page loaded.</b> Reload reopens this task on the new board; an unsaved
            edit is lost.{" "}
            <button className="hidebtn" onClick={() => reloadOnto(task.id)}>
              Reload
            </button>
          </div>
        ) : (
          failed && (
            <UnreadNote
              what={failed}
              retry={() => {
                setFailed(null);
                setReading(true);
                setAttempt((n) => n + 1);
              }}
            />
          )
        )
      }
      close={close}
      hide={hide}
      archive={archive}
      ended={ended}
      freeze={freeze}
      unfreeze={unfreeze}
      starMap={starMap}
      move={move}
      start={start}
      onSaved={(next) => {
        setRecord(next);
        setSaves((n) => n + 1);
        saved(next);
      }}
    />
  );
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** One row of the question's choices: a segmented control, each option disabled with its reason when it cannot be picked. */
function Segments({
  label,
  options,
  value,
  set,
}: {
  label: string;
  options: { value: string; text: string; reason?: string }[];
  value: string;
  set: (v: string) => void;
}) {
  return (
    <div className="row">
      <span className="lb">{label}</span>
      <span className="seg" role="radiogroup" aria-label={label}>
        {options.map((o) => (
          <button
            key={o.value}
            role="radio"
            aria-checked={o.value === value}
            className={o.value === value ? "on" : undefined}
            disabled={!!o.reason}
            title={o.reason}
            onClick={() => set(o.value)}
          >
            {o.text}
          </button>
        ))}
      </span>
    </div>
  );
}

/** How a move to In progress starts: a session on a picked harness, tier and effort (1), or the task worked by hand (2). The picks sit on one label/value grid and the answers on one footer
 *  row, as the confirmation box lays its own out. */
export function StartQuestion({
  asking,
  harnesses,
  names,
  canStart,
  pick,
  start,
  manual,
  cancel,
}: {
  asking: Asking;
  harnesses: Harnesses;
  names: Record<string, string>;
  canStart: boolean;
  pick: (change: Partial<Pick>) => void;
  start: () => void;
  manual: () => void;
  cancel: () => void;
}) {
  const { task, pick: p } = asking;
  const harness = harnesses.harnesses.find((h) => h.name === p.harness);
  const efforts = harness?.tiers[p.tier]?.efforts ?? [];
  const was = agentText(task.model, task.effort),
    picked = agentText(p.tier, p.effort);
  return (
    <div id="kbm" onClick={(e) => e.target === e.currentTarget && cancel()}>
      <div className="modal ask" role="dialog" aria-label={`Start ${task.id}`}>
        <div className="k">
          {task.id} · {names[task.lane] ?? task.lane} → {names[asking.working] ?? asking.working}
        </div>
        <h2>{task.title}</h2>
        <div className="sh">Session</div>
        <div className={`opt${canStart ? "" : " off"}`}>
          {harnesses.harnesses.length > 1 && (
            <Segments
              label="Harness"
              value={p.harness}
              set={(harness) => pick({ harness })}
              options={harnesses.harnesses.map((h) => ({
                value: h.name,
                text: h.label,
                reason: h.sessions ? undefined : h.reason || "runs no sessions",
              }))}
            />
          )}
          {harness && (
            <>
              <Segments
                label="Model"
                value={p.tier}
                set={(tier) => pick({ tier })}
                options={modelsOf(harness, harnesses).map((t) => ({ value: t, text: capital(lower(t)) }))}
              />
              <div className="row">
                <span className="lb">Effort</span>
                {efforts.length ? (
                  <span className="seg" role="radiogroup" aria-label="Effort">
                    {efforts.map((e) => (
                      <button
                        key={e}
                        role="radio"
                        aria-checked={e === p.effort}
                        className={e === p.effort ? "on" : undefined}
                        onClick={() => pick({ effort: e })}
                      >
                        {capital(lower(e))}
                      </button>
                    ))}
                  </span>
                ) : (
                  <span className="none">none for this model</span>
                )}
              </div>
              <div className="row">
                <span className="lb">Runs</span>
                <span className="runs">{runsOn(p, harnesses).replace(/^runs /, "")}</span>
              </div>
              {picked !== was && (
                <div className="row">
                  <span className="lb">Task</span>
                  <span>
                    {picked}
                    <span className="was">was {was || "unassigned"} · saved on start</span>
                  </span>
                </div>
              )}
            </>
          )}
          {!harness && <span className="none wide">No configured harness can open a session here.</span>}
        </div>
        <p className="note">
          <b>Start session</b> opens a Remote Control session; its agent claims the task, and the card waits in In
          progress until it does. <b>Work it manually</b> moves it through the board writer; no session starts.
        </p>
        <div className="afoot">
          <button className="cancel" onClick={cancel}>
            Cancel <kbd>Esc</kbd>
          </button>
          <span className="sp" />
          <button className="manual" onClick={manual}>
            Work it manually <kbd>2</kbd>
          </button>
          <button className="startbtn" disabled={!canStart} onClick={start}>
            ▶ Start session <kbd>1</kbd>
          </button>
        </div>
      </div>
    </div>
  );
}

/** The Hidden chip's menu: what is hidden, each to show back, or all at once. */
function HiddenMenu({
  prefs,
  tasks,
  set,
  close,
}: {
  prefs: Prefs;
  tasks: KanbanTask[];
  set: (p: Prefs) => void;
  close: () => void;
}) {
  const title = (id: string) => tasks.find((t) => t.id === id)?.title ?? "";
  const count = (m: string) => tasks.filter((t) => t.milestone === m).length;
  return (
    <>
      <div className="scrim" onClick={close} />
      <div className="menu" role="menu">
        {prefs.hiddenMilestones.size > 0 && <div className="hd">Hidden milestones</div>}
        {[...prefs.hiddenMilestones].map((m) => (
          <button key={m} role="menuitem" onClick={() => set(show(prefs, "milestone", m))}>
            {milestoneName(m)}
            <span>{count(m)} · show</span>
          </button>
        ))}
        {prefs.hiddenTasks.size > 0 && <div className="hd">Hidden tasks</div>}
        {[...prefs.hiddenTasks].map((id) => (
          <button key={id} role="menuitem" onClick={() => set(show(prefs, "task", id))}>
            {id} <em className="tt">{title(id)}</em>
            <span>show</span>
          </button>
        ))}
        <button
          role="menuitem"
          className="all"
          onClick={() => {
            set(showAll(prefs));
            close();
          }}
        >
          Show all
        </button>
      </div>
    </>
  );
}

/** Each declared state type's mark: a column header says what kind of state the machine declares it, whatever the state is called. */
const TYPE_MARKS: Record<string, ReactNode> = {
  INITIAL: <path className="f" d="M3.3 2.2v5.6L8 5z" />,
  READY: (
    <>
      <circle cx="5" cy="5" r="3.8" />
      <path d="M5 2.9v2.3l1.5 1" />
    </>
  ),
  WORKING: <circle className="f" cx="5" cy="5" r="3" />,
  WAITING: <circle className="f" cx="5" cy="5" r="1.4" />,
  REVIEW: (
    <>
      <circle cx="5" cy="5" r="3.8" />
      <path d="M5 2.9v2.3l1.5 1" />
    </>
  ),
  ATTENTION: (
    <>
      <circle className="f" cx="5" cy="3.2" r="1.7" />
      <path className="f" d="M1.8 9.2c.3-2.1 1.6-3.3 3.2-3.3s2.9 1.2 3.2 3.3z" />
    </>
  ),
  DONE: (
    <>
      <circle cx="5" cy="5" r="3.8" />
      <path d="M3.2 5.1l1.3 1.3 2.4-2.6" />
    </>
  ),
  FINAL: (
    <>
      <circle cx="5" cy="5" r="3.8" />
      <path d="M3.2 5.1l1.3 1.3 2.4-2.6" />
    </>
  ),
};

function TypeGlyph({ type }: { type?: string | null }) {
  const known = type && upper(type) in TYPE_MARKS ? upper(type) : null,
    name = known ? `Type: ${lower(known)}` : "No declared type";
  return (
    <svg className="rg" data-type={known ?? "none"} viewBox="0 0 10 10" role="img" aria-label={name}>
      <title>{name}</title>
      {known ? TYPE_MARKS[known] : <circle className="f" cx="5" cy="5" r="1.4" />}
    </svg>
  );
}

type MenuName = "assignee" | "milestone" | "hidden";

/** What a press on a card and the pointer after it are doing: nothing yet (a click), or carrying the card to a column. */
interface Press {
  task: KanbanTask;
  kinds: Record<string, Target>;
  x: number;
  y: number;
  dx: number;
  dy: number;
  w: number;
  lifted: boolean;
}
/** The task whose modal is open. The Kanban only writes it and the modal host alone reads it, so opening or closing a task leaves the board undrawn. */
class OpenTask {
  private fns = new Set<() => void>();
  /** When the open whose modal is not yet whole was asked for; a direct link's is its page load, and is not one. */
  private since: number | null = null;
  constructor(private id: string | null) {}
  get = () => this.id;
  set = (id: string | null) => {
    if (id === this.id) return;
    this.id = id;
    this.since = id === null ? null : performance.now();
    this.fns.forEach((fn) => fn());
  };
  /** The modal of `id` holds its full record, or could not read it: times its open once, a failed one never. */
  drawn = (id: string, whole: boolean) => {
    if (id !== this.id || this.since === null) return;
    if (whole) timeToPaint("task_modal", this.since);
    this.since = null;
  };
  subscribe = (fn: () => void) => {
    this.fns.add(fn);
    return () => void this.fns.delete(fn);
  };
}

/**
 * The open task's modal, drawn by `draw`; a Done task the snapshot leaves out opens from its record, and any other with no card opens no modal. */
function ModalHost({
  store,
  cards,
  roles,
  records,
  draw,
}: {
  store: OpenTask;
  cards: KanbanTask[];
  roles: Roles;
  records: DetailCache;
  draw: (task: KanbanTask) => ReactNode;
}) {
  const id = useSyncExternalStore(store.subscribe, store.get);
  const card = cards.find((t) => t.id === id);
  const [offBoard, setOffBoard] = useState<{ id: string; task: KanbanTask | null; active: boolean } | null>(null);
  const [shown, setShown] = useState<KanbanTask | undefined>(undefined);
  const missing = id !== null && !card ? id : null;
  useEffect(() => {
    if (missing === null) return;
    let current = true;
    // read through the cache, so the modal it opens finds this Detail held and asks for no other
    void records.read(missing).then((whole) => {
      if (!current) return;
      const detail = whole?.task ?? null;
      const record = detail && recordOf(detail, roles);
      const task = record && offBoardTask(missing, record, roles);
      setOffBoard({
        id: missing,
        task,
        active: !!record && !task && upper(record.status ?? "") !== "ARCHIVED",
      });
    });
    return () => {
      current = false;
    };
  }, [missing, roles, records]);
  if (missing === null && offBoard) setOffBoard(null);
  const settled = offBoard && offBoard.id === missing ? offBoard : null;
  // a snapshot that leaves the open task out holds its last draw until its record answers, and past it while the record is still active, so a live update never unmounts the dialog
  const held = (!settled || (!settled.task && settled.active)) && shown?.id === missing ? shown : undefined;
  const task = card ?? settled?.task ?? held;
  if (task !== shown) setShown(task);
  // an open that drew no modal is timed no longer: its card may arrive long after
  useEffect(() => {
    if (settled && !task) store.drawn(settled.id, false);
  }, [settled, task, store]);
  const modal = useMemo(() => task && draw(task), [task, draw]);
  return task ? <div className="mh">{modal}</div> : null;
}

/** Pixels a press travels before it lifts the card instead of opening it. */
const LIFT_PX = 5;
/** What the board-only derivations hold until the board's own render: a direct link's modal draws first. */

/**
 * The Kanban view. A new `opening` opens that task's modal.
 * `searchSlot` is the navigator's search slot, where the text search draws; `onQuery` hears what it holds.
 * `outlineSlot` is the navigator's outline slot, where the milestone outline draws and sets the Milestone filter.
 */
function KanbanView({
  hud,
  moves,
  starts,
  compact,
  clock = "24",
  starMap,
  searchSlot,
  outlineSlot,
  onQuery,
  opening = null,
  modalOnly = false,
  records: adopted,
}: {
  hud: HudState;
  moves: MoveStore;
  starts: StartStore;
  compact: boolean;
  /** The clock Admin chose, which the account strips write times in. */
  clock?: ClockMode;
  starMap: (lane: string) => void;
  searchSlot: HTMLElement | null;
  outlineSlot: HTMLElement | null;
  onQuery?: (query: string) => void;
  opening?: { id: string } | null;
  /** Draws the dialogs alone, for a view that opens a task's modal over itself: the Clusters view's leaf click. */
  modalOnly?: boolean;
  /** The records the boot read ahead, which this keeps rather than starting its own. */
  records?: DetailCache;
}) {
  // the view stays mounted behind the one showing: its navigator slots, dialogs, keys and clock rest until it shows again
  const active = useViewActive();
  const [storage] = useState(browserStorage);
  const [prefs, setPrefs] = useState<Prefs>(() => loadPrefs(storage, location.search));
  const [openTask] = useState(() => new OpenTask(linkedTask(location.search)));
  const setOpen = openTask.set;
  // a direct link commits its modal first: the cards follow in a render of their own, which the modal's first paint does not wait on.
  // The modal needs the snapshot's card, so that render is the one the snapshot lands in: the board waits there, not at the mount.
  const [direct] = useState(() => openTask.get() !== null);
  const drawBoard = useDeferredValue(!direct || hud.tree !== null, !direct) && !modalOnly;
  // the first frame with the cards in it is the page's first Board, which the reads behind it wait for. boot.ts keeps the whole
  // page unseen until this mark (or `NO_BOARD_MS`), so marking before the cards are in would show the header with empty counts
  useMarkDrawn(active && drawBoard && !!hud.derived);
  const [records] = useState(() => adopted ?? new DetailCache());
  const [menu, setMenu] = useState<MenuName | null>(null);
  const [typing, setTyping] = useState(false);
  const [pick, setPick] = useState(0);
  const [now, setNow] = useState(() => Date.now() / 1000);
  const [lift, setLift] = useState<{
    id: string;
    kinds: Record<string, Target>;
    over: string | null;
    w: number;
  } | null>(null);
  const [bounced, setBounced] = useState<string | null>(null);
  const [edited, setEdited] = useState<Record<string, { record: TaskRecord; source: KanbanTask[] }>>({});
  // an archived card leaves its column at once; the next snapshot agrees
  const [archiveTask, setArchiving] = useState<KanbanTask | null>(null);
  const [freezeTask, setFreezing] = useState<KanbanTask | null>(null);
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const [toast, setToast] = useState<{ text: string; sub: string } | null>(null);
  const moved = useSyncExternalStore(moves.subscribe, moves.get);
  const started = useSyncExternalStore(starts.subscribe, starts.get);
  // a card dropped on In progress waits where it was dropped until the start question is answered
  const [held, setHeld] = useState<{ id: string; rect: DOMRect; w: number; shown?: boolean } | null>(null);
  const searchBox = useRef<HTMLInputElement>(null);
  const columns = useRef<HTMLDivElement>(null);
  const ghost = useRef<HTMLDivElement>(null);
  const press = useRef<Press | null>(null);
  const dropRect = useRef<{ id: string; rect: DOMRect } | null>(null);
  const clickEnds = useRef(false);
  // the "ago" stamps keep counting between snapshots
  useEffect(() => {
    if (!active) return;
    const tick = () => setNow(Date.now() / 1000);
    const catchUp = setTimeout(tick, 0); // the stamps stood still while the view was away
    const timer = setInterval(tick, 30_000);
    return () => {
      clearTimeout(catchUp);
      clearInterval(timer);
    };
  }, [active]);
  // a scrolling column stands its cards aside, so those passing under a still pointer do not light
  useScrollRest(columns, ".body");
  // what the operator chose is kept for the next visit; a deep link's filters are the first thing kept
  useEffect(() => savePrefs(storage, prefs), [storage, prefs]);
  // once the view has taken a deep link's filters they leave the address, or a reload would undo what was changed since; its task
  // stays until the snapshot lands and its modal opens, so a reload during a slow first load still opens it
  const loaded = hud.tree !== null;
  useEffect(() => {
    const clean = withoutFilters(location.search, loaded);
    if (clean !== location.search) history.replaceState(null, "", `${location.pathname}${clean}`);
  }, [loaded]);
  /** Answer the start question: a held card flies from its drop point to where the answer puts it, or shakes back on Escape. */
  const answer = useCallback(
    (key: string) => {
      const asked = starts.get().asking;
      if (!starts.key(key)) return false;
      if (held && asked?.task.id === held.id) {
        if (key === "Escape") {
          setBounced(held.id);
          setTimeout(() => setBounced(null), 650);
        } else dropRect.current = { id: held.id, rect: held.rect };
      }
      setHeld(null);
      return true;
    },
    [starts, held],
  );
  /** Answer the warn-and-confirm box: a held card flies to the target lane on Confirm, or shakes back home on Cancel, which returns focus to it. */
  const settleWarn = (confirmed: boolean) => {
    const asked = moved.asking;
    if (!asked) return;
    if (held && asked.task.id === held.id) {
      if (confirmed) dropRect.current = { id: held.id, rect: held.rect };
      else {
        setBounced(held.id);
        setTimeout(() => setBounced(null), 650);
      }
      setHeld(null);
    }
    if (confirmed) void moves.confirm();
    else {
      moves.cancel();
      requestAnimationFrame(() =>
        document.querySelector<HTMLElement>(`#cols .card[data-id="${asked.task.id}"]`)?.focus(),
      );
    }
  };
  // a card held for a question goes home when the box closes without an answer, such as a card the stream moved; not while the question is still being read
  const asking = !!(moved.asking || started.asking);
  if (held && !held.shown && asking) setHeld({ ...held, shown: true });
  else if (held?.shown && !asking) setHeld(null);
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (starts.get().asking) {
        if (!e.metaKey && !e.ctrlKey && !e.altKey && answer(e.key)) e.preventDefault();
        return;
      }
      if (e.key !== "Escape") return;
      setMenu(null);
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [starts, answer, active]);
  // a streamed board ends the moves and refusals it has overtaken, and the claims its agents made or were refused
  useEffect(() => moves.sync(hud.cards), [moves, hud.cards]);
  useEffect(() => starts.sync(hud.cards), [starts, hud.cards]);
  useEffect(() => {
    document.body.classList.toggle("dragging", lift !== null);
    return () => document.body.classList.remove("dragging");
  }, [lift]);
  const { roles } = hud;
  const [unheldOnly, setUnheldOnly] = useState(false);
  const [hovered, setHovered] = useState<string | null>(null);
  // the pointer leaves a clicked card or chip as its dialog covers it: the board's redraw must not hold the dialog's own draws
  const hover = (next: Parameters<typeof setHovered>[0]) => startTransition(() => setHovered(next));
  const {
    cards,
    unheldCount,
    view,
    holds,
    blockers,
    chain,
    lanes,
    suggestions,
    assignees,
    milestones,
    outline,
    stackWith,
  } = useKanbanBoard({
    hud,
    moved,
    started,
    edited,
    gone,
    prefs,
    unheldOnly,
    hovered,
    dragging: lift !== null,
    drawBoard,
  });
  // the filter ends with the last unheld task, so the next one to lapse does not arrive on a board already filtered
  if (unheldOnly && unheldCount === 0) setUnheldOnly(false);
  // each click is a new object, so the same task clicked twice opens it twice; a task with no card opens no modal
  const opened = useRef(modalOnly ? null : opening);
  useLayoutEffect(() => {
    if (opening === opened.current) return;
    opened.current = opening;
    if (opening) openTask.set(opening.id);
  }, [opening, openTask]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 4200);
    return () => clearTimeout(timer);
  }, [toast]);
  const marksOf = useCallback(
    (id: string): Marks => ({
      saving: moved.pending[id]?.saving,
      refusal: moved.refused[id],
      claim: started.claiming[id],
      failed: started.failed[id],
    }),
    [moved, started],
  );
  const at = Math.min(pick, suggestions.length - 1);
  const choose = (label: string) => {
    setPrefs((p) => ({ ...p, query: applySuggestion(p.query, label) }));
    setPick(0);
  };
  const onSearchKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Escape") e.currentTarget.blur();
    if (!typing || suggestions.length === 0) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      setPick((at + (e.key === "ArrowDown" ? 1 : -1) + suggestions.length) % suggestions.length);
    } else if (e.key === "Enter") {
      e.preventDefault();
      choose(suggestions[at].label);
    }
  };
  const chip = (name: MenuName, label: string, value: string | null, text: string) => (
    <span
      className={`fchip${value !== null ? " set" : ""}`}
      role="button"
      tabIndex={0}
      aria-haspopup="menu"
      aria-expanded={menu === name}
      onClick={() => setMenu((m) => (m === name ? null : name))}
      onKeyDown={(e) => e.key === "Enter" && setMenu((m) => (m === name ? null : name))}
    >
      {label}
      {value !== null && (
        <>
          : <b>{text}</b>
        </>
      )}{" "}
      ▾
    </span>
  );

  // a landed card flies from where it was dropped to its place in the target column
  useLayoutEffect(() => {
    const landed = dropRect.current;
    if (!landed) return;
    dropRect.current = null;
    const el = document.querySelector<HTMLElement>(`#cols .card[data-id="${landed.id}"]`);
    if (!el) return;
    el.scrollIntoView({ block: "nearest" });
    const at = el.getBoundingClientRect();
    el.style.transform = `translate(${landed.rect.left - at.left}px,${landed.rect.top - at.top}px)`;
    if (!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      el.style.animation = "kb-arrive 2.4s ease-out";
      el.addEventListener("animationend", (e) => {
        if (e.animationName === "kb-arrive") el.style.animation = "";
      });
    }
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        el.style.transition = "transform .18s ease-out";
        el.style.transform = "";
      }),
    );
  }, [moved.pending, started.claiming]);
  useLayoutEffect(() => {
    if (!lift || !ghost.current || !press.current) return;
    const p = press.current;
    ghost.current.style.left = `${p.x - p.dx}px`;
    ghost.current.style.top = `${p.y - p.dy}px`;
  }, [lift]);

  const begin = (t: KanbanTask) => (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || (e.target as HTMLElement).closest(".refusal") || window.matchMedia?.(PHONE).matches) return;
    const box = e.currentTarget.getBoundingClientRect();
    const p: Press = {
      task: t,
      kinds: targets(t, lanes),
      x: e.clientX,
      y: e.clientY,
      dx: e.clientX - box.left,
      dy: e.clientY - box.top,
      w: box.width,
      lifted: false,
    };
    press.current = p;
    const overOf = (x: number, y: number) =>
      document.elementFromPoint(x, y)?.closest<HTMLElement>(".col")?.dataset.lane ?? null;
    const end = () => {
      removeEventListener("pointermove", onMove);
      removeEventListener("pointerup", onUp);
      removeEventListener("pointercancel", cancel);
      removeEventListener("keydown", onKey);
      press.current = null;
    };
    const onMove = (m: PointerEvent) => {
      p.x = m.clientX;
      p.y = m.clientY;
      if (!p.lifted) {
        if (Math.hypot(m.clientX - e.clientX, m.clientY - e.clientY) < LIFT_PX) return;
        p.lifted = true;
        setLift({ id: t.id, kinds: p.kinds, over: null, w: p.w });
        // the streamed card leaves the guards unjudged: the drag offers the verdicts of the task's Detail once they arrive; a press that never lifts reads nothing
        void moves.guarded(t.id).then((fresh) => {
          if (!fresh || press.current !== p) return;
          p.task = judgedBy(t, fresh);
          p.kinds = targets(p.task, lanes);
          setLift((l) => (l && l.id === t.id ? { ...l, kinds: p.kinds } : l));
        });
        setOpen(null);
        setMenu(null);
        return;
      }
      if (ghost.current) {
        ghost.current.style.left = `${m.clientX - p.dx}px`;
        ghost.current.style.top = `${m.clientY - p.dy}px`;
      }
      const over = overOf(m.clientX, m.clientY);
      setLift((l) => (l && l.over !== over ? { ...l, over } : l));
    };
    const onUp = (u: PointerEvent) => {
      const was = p.lifted,
        rect = ghost.current?.getBoundingClientRect();
      end();
      if (!was) return;
      // the click that follows a drag must not open the card
      clickEnds.current = true;
      setTimeout(() => (clickEnds.current = false));
      setLift(null);
      const to = overOf(u.clientX, u.clientY);
      const kind = to ? p.kinds[to]?.kind : undefined;
      if (to && dropAsks(p.task, to, roles)) {
        if (rect) setHeld({ id: t.id, rect, w: p.w });
        starts.ask(p.task, "drop", roles);
      } else if (to && (kind === "ok" || kind === "guard")) {
        if (rect && to && warnsOf(p.task, to).length) setHeld({ id: t.id, rect, w: p.w });
        else if (rect) dropRect.current = { id: t.id, rect };
        void moves.drop(t, to).then(() => {
          if (!moves.get().pending[t.id] && dropRect.current?.id === t.id) dropRect.current = null; // refused: no card lands to fly
          if (!moves.get().asking) setHeld((h) => (h?.id === t.id ? null : h));
        });
      } else {
        setBounced(t.id);
        setTimeout(() => setBounced(null), 650);
      }
    };
    const cancel = () => {
      end();
      setLift(null);
    };
    const onKey = (k: KeyboardEvent) => k.key === "Escape" && cancel();
    addEventListener("pointermove", onMove);
    addEventListener("pointerup", onUp);
    addEventListener("pointercancel", cancel);
    addEventListener("keydown", onKey);
  };
  useEffect(() => {
    onQuery?.(prefs.query);
  }, [onQuery, prefs.query]);
  const lifted = lift ? cards.find((t) => t.id === lift.id) : undefined;
  const heldTask = held ? cards.find((t) => t.id === held.id) : undefined;
  // the Detail is asked for on the click, so the read does not wait for the modal's first render
  const openCard = (t: KanbanTask) => () => {
    if (clickEnds.current || openTask.get() === t.id) return;
    records.opening(t.id, t.lane);
    setOpen(t.id);
  };
  const drawCard: DrawCard = (t, extra) => (
    <BoardCard
      key={t.id}
      task={t}
      holds={holds.get(t.id)}
      chain={chain?.(t.id)}
      cross={view.cross.get(t.id)}
      onCross={setOpen}
      {...extra}
      now={now}
      names={hud.names}
      roles={roles}
      compact={compact}
      marks={{ ...marksOf(t.id), lifted: lift?.id === t.id || held?.id === t.id }}
      style={bounced === t.id ? { animation: "kb-shake .65s" } : undefined}
      onOpen={openCard(t)}
      onPress={canDrag(t.id, started) && !t.frozen ? begin(t) : undefined}
      onPlay={() => starts.ask(t, "play", roles)}
      onHover={(on) => hover((h) => (on ? t.id : h === t.id ? null : h))}
      dismiss={() => moves.dismiss(t.id)}
      dismissStart={() => starts.dismiss(t.id)}
    />
  );
  // phone width: the lane showing, the working lane first as the lane a phone is most often opened to check, else the board's first
  const [phoneLane, setPhoneLane] = useState<string | null>(null);
  const wanted = phoneLane ?? roles.working;
  const shownLane = view.columns.some((c) => c.id === wanted) ? wanted : view.columns[0]?.id;
  // a phone shows one lane, so the others' cards wait for their tab; a lane left keeps its cards
  const phone = usePhone();
  const [visited, setVisited] = useState<ReadonlySet<string>>(new Set());
  const laneDrawn = (id: string) => !phone || id === shownLane || visited.has(id);
  // the same function until something the modal draws changes: a board render that changes nothing the modal shows must not draw it
  const drawModal = useCallback(
    (task: KanbanTask) => {
      const taskStack = stackWith(task.id);
      return (
        <Modal
          key={task.id}
          drawn={openTask.drawn}
          task={task}
          tasks={cards}
          records={records}
          open={setOpen}
          stack={taskStack && <StackList stack={taskStack} id={task.id} open={setOpen} />}
          names={hud.names}
          roles={roles}
          steps={hud.tree?.steps}
          marks={marksOf(task.id)}
          now={now}
          clock={clock}
          milestones={milestones.map((o) => o.value).filter(Boolean)}
          close={() => setOpen(null)}
          hide={() => {
            setPrefs((p) => hideTask(p, task.id));
            setOpen(null);
          }}
          archive={() => setArchiving(task)}
          ended={hud.ended}
          freeze={() => setFreezing(task)}
          unfreeze={() =>
            void postFreeze(task.id, null).then((r) =>
              setToast(
                r.ok
                  ? { text: `${task.id} unfreeze requested`, sub: "the task actor applies it" }
                  : { text: `${task.id} not changed`, sub: r.reason },
              ),
            )
          }
          starMap={() => starMap(task.lane)}
          move={(to) => {
            if (!dropAsks(task, to, roles)) return void moves.drop(task, to);
            starts.ask(task, "modal", roles);
            setOpen(null);
          }}
          start={() => {
            starts.ask(task, "modal", roles);
            setOpen(null);
          }}
          dismiss={() => moves.dismiss(task.id)}
          dismissStart={() => starts.dismiss(task.id)}
          saved={(record) => {
            records.forget(task.id);
            setEdited((all) => ({ ...all, [task.id]: { record, source: hud.cards } }));
          }}
        />
      );
    },
    [
      openTask,
      stackWith,
      moves,
      starts,
      records,
      setOpen,
      hud.cards,
      hud.names,
      hud.ended,
      hud.tree?.steps,
      cards,
      roles,
      marksOf,
      now,
      clock,
      milestones,
      starMap,
      setPrefs,
      setArchiving,
      setToast,
      setEdited,
    ],
  );
  return (
    <main id={modalOnly ? "kbm-host" : "kb"} className={compact ? "compact" : undefined}>
      {!modalOnly && (
        <>
          <header>
            <span className="title">Kanban</span>
            <span className="count">
              {view.shown} open · {hud.doneCount} done
            </span>
          </header>
          {active &&
            searchSlot &&
            createPortal(
              <div className="fw">
                <input
                  id="kbq"
                  ref={searchBox}
                  type="text"
                  value={prefs.query}
                  placeholder="id, title or label…"
                  aria-label="Filter tasks by id, title or label"
                  autoComplete="off"
                  spellCheck={false}
                  onChange={(e) => {
                    setPrefs((p) => ({ ...p, query: e.target.value }));
                    setPick(0);
                  }}
                  onFocus={() => setTyping(true)}
                  onBlur={() => setTyping(false)}
                  onKeyDown={onSearchKey}
                />
                <SearchClear
                  input={searchBox}
                  value={prefs.query}
                  clear={() => {
                    setPrefs((p) => ({ ...p, query: "" }));
                    setPick(0);
                  }}
                />
                {typing && suggestions.length > 0 && (
                  <div className="menu sug" role="listbox" aria-label="Labels">
                    <div className="hd">Filter by label</div>
                    {suggestions.map((s, i) => (
                      <button
                        key={s.label}
                        role="option"
                        aria-selected={i === at}
                        className={i === at ? "on" : undefined}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => choose(s.label)}
                      >
                        {s.label}
                        <span>{s.count}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>,
              searchSlot,
            )}
          {active &&
            outlineSlot &&
            createPortal(
              <MilestoneOutline
                rows={outline}
                chosen={prefs.milestone}
                choose={(milestone) => setPrefs((p) => ({ ...p, milestone }))}
              />,
              outlineSlot,
            )}
          <div className="filters">
            <div className="fw">
              {chip(
                "assignee",
                "Assignee",
                prefs.assignee,
                prefs.assignee ? shortAssignee(prefs.assignee) : "unassigned",
              )}
              {menu === "assignee" && (
                <ChoiceMenu
                  title="Assignee"
                  options={assignees}
                  value={prefs.assignee}
                  name={(v) => (v ? shortAssignee(v) : "unassigned")}
                  set={(assignee) => setPrefs((p) => ({ ...p, assignee }))}
                  close={() => setMenu(null)}
                />
              )}
            </div>
            <div className="fw">
              {chip("milestone", "Milestone", prefs.milestone, milestoneName(prefs.milestone ?? ""))}
              {menu === "milestone" && (
                <ChoiceMenu
                  title="Milestone"
                  options={milestones}
                  value={prefs.milestone}
                  name={milestoneName}
                  set={(milestone) => setPrefs((p) => ({ ...p, milestone }))}
                  close={() => setMenu(null)}
                />
              )}
            </div>
            {filtersActive(prefs) && (
              <button className="clear" onClick={() => setPrefs(clearFilters)}>
                clear
              </button>
            )}
            {view.hidden > 0 && (
              <div className="fw">
                <span
                  className="fchip set"
                  role="button"
                  tabIndex={0}
                  aria-haspopup="menu"
                  aria-expanded={menu === "hidden"}
                  onClick={() => setMenu((m) => (m === "hidden" ? null : "hidden"))}
                  onKeyDown={(e) => e.key === "Enter" && setMenu((m) => (m === "hidden" ? null : "hidden"))}
                >
                  Hidden: <b>{view.hidden}</b> ▾
                </span>
                {menu === "hidden" && (
                  <HiddenMenu prefs={prefs} tasks={cards} set={setPrefs} close={() => setMenu(null)} />
                )}
              </div>
            )}
            <div className="rt">
              <span className="shown">
                {view.shown} of {view.total} tasks
              </span>
              <span className="nt">
                <NewTaskAction
                  lane={hud.names[lanes[0]] ?? lanes[0]}
                  milestones={milestones.map((o) => o.value).filter(Boolean)}
                  created={(id) => setToast({ text: `${id} created`, sub: `in ${hud.names[lanes[0]] ?? lanes[0]}` })}
                />
              </span>
            </div>
          </div>
          <div className="lanes" role="tablist" aria-label="Lanes">
            {view.columns.map((col) => (
              <button
                key={col.id}
                role="tab"
                data-lane={col.id}
                data-role={col.role}
                aria-selected={col.id === shownLane}
                title={col.name}
                onClick={() => {
                  if (shownLane) setVisited((ids) => new Set(ids).add(shownLane));
                  setPhoneLane(col.id);
                }}
              >
                <TypeGlyph type={hud.types?.[col.id]} />
                <span className="c">{col.count}</span>
                <span className="nm">{col.name}</span>
              </button>
            ))}
          </div>
          <AccountStrips tasks={cards} waiting={roles.waiting} clock={clock} />
          <div id="cols" ref={columns} style={{ "--cols": view.columns.length } as CSSProperties}>
            {drawBoard &&
              view.columns.map((col) => {
                let row = 0;
                const target = lift?.kinds[col.id];
                const inChain = chain
                  ? col.buckets
                      .flatMap((b) => b.tasks)
                      .filter((t) => chain(t.id) === "holds" || chain(t.id) === "waits").length
                  : 0;
                const colCls = [
                  "col",
                  col.id === shownLane && "on",
                  target && target.kind !== "here" && target.kind,
                  lift?.over === col.id && target?.kind !== "here" && "over",
                ]
                  .filter(Boolean)
                  .join(" ");
                return (
                  <section key={col.id} className={colCls} data-lane={col.id} data-role={col.role}>
                    <h2>
                      <TypeGlyph type={hud.types?.[col.id]} />
                      <span className="nm" title={col.name}>
                        {col.name}
                      </span>
                      <span className="c">{col.count}</span>
                      {col.id === roles.working && unheldCount > 0 && (
                        <button
                          className={`uh${unheldOnly ? " on" : ""}`}
                          aria-pressed={unheldOnly}
                          title={
                            unheldOnly
                              ? "Show every In Progress task"
                              : "Show only the In Progress tasks no session holds"
                          }
                          onClick={() => setUnheldOnly((v) => !v)}
                        >
                          {unheldCount} unheld
                        </button>
                      )}
                      {inChain > 0 && (
                        <span
                          className="cc"
                          title={`${inChain} of this column's tasks are in the hovered task's chain`}
                        >
                          ⛓{inChain}
                        </span>
                      )}
                      {target && target.kind !== "here" && (
                        <span className="hint">
                          {target.kind === "ok"
                            ? "drop"
                            : target.kind === "guard"
                              ? `guarded · ${target.skill || "refused"}`
                              : "no transition"}
                        </span>
                      )}
                    </h2>
                    {target?.kind === "guard" && (
                      <div className="why">
                        <Reason text={target.reason} />
                      </div>
                    )}
                    {col.id === roles.waiting && !lift && (
                      <HeldBy blockers={blockers} roles={roles} open={(id) => setOpen(id)} hover={hover} />
                    )}
                    {laneDrawn(col.id) && (
                      <Viewport className="body">
                        {col.buckets.length === 0 && <div className="empty">no tasks</div>}
                        {col.buckets.map((b) => (
                          <div key={b.milestone} className={`bucket${b.folded ? " folded" : ""}`}>
                            <div
                              className="bh"
                              role="button"
                              tabIndex={0}
                              title={milestoneName(b.milestone)}
                              aria-expanded={!b.folded}
                              onClick={() => setPrefs((p) => toggleFold(p, b.milestone))}
                              onKeyDown={(e) =>
                                (e.key === "Enter" || e.key === " ") &&
                                (e.preventDefault(), setPrefs((p) => toggleFold(p, b.milestone)))
                              }
                            >
                              <span className="tw">▾</span>
                              <span className="bn">{milestoneName(b.milestone)}</span>
                              <span className="c">{b.tasks.length}</span>
                              <button
                                className="hide"
                                title="Hide this milestone"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setPrefs((p) => hideMilestone(p, b.milestone));
                                }}
                              >
                                hide
                              </button>
                            </div>
                            {!b.folded &&
                              (b.stacks.length > 0
                                ? b.stacks.map((s) => {
                                    const at = row++;
                                    return (
                                      <ViewportRow key={s.top.id} initial={at < 12} estimate={96}>
                                        {s.members.length > 1 ? (
                                          <OpenStack stack={s} card={drawCard} enabled={!lift} />
                                        ) : (
                                          drawCard(s.top)
                                        )}
                                      </ViewportRow>
                                    );
                                  })
                                : b.tasks.map((t) => {
                                    const at = row++;
                                    return (
                                      <ViewportRow key={t.id} initial={at < 12} estimate={96}>
                                        {drawCard(t)}
                                      </ViewportRow>
                                    );
                                  }))}
                          </div>
                        ))}
                      </Viewport>
                    )}
                  </section>
                );
              })}
          </div>
          {lifted && (
            <div ref={ghost} className="lift">
              <Card
                task={lifted}
                now={now}
                names={hud.names}
                roles={roles}
                compact={compact}
                marks={{}}
                onOpen={() => {}}
                dismiss={() => {}}
                style={{ width: lift?.w }}
              />
            </div>
          )}
          {held && heldTask && (
            <div className="lift" style={{ left: held.rect.left, top: held.rect.top }}>
              <Card
                task={heldTask}
                now={now}
                names={hud.names}
                roles={roles}
                compact={compact}
                marks={{}}
                onOpen={() => {}}
                dismiss={() => {}}
                style={{ width: held.w }}
              />
            </div>
          )}
        </>
      )}
      {active && started.asking && (
        <StartQuestion
          asking={started.asking}
          harnesses={started.harnesses}
          names={hud.names}
          canStart={starts.canStart()}
          pick={(change) => starts.pick(change)}
          start={() => answer("1")}
          manual={() => answer("2")}
          cancel={() => answer("Escape")}
        />
      )}
      {active && <ModalHost store={openTask} cards={cards} roles={roles} records={records} draw={drawModal} />}
      {active && archiveTask && (
        <ArchiveDialog
          key={archiveDialogKey(archiveTask.id)}
          task={archiveTask}
          roles={hud.roles}
          lane={hud.names[archiveTask.lane] ?? archiveTask.lane}
          close={() => setArchiving(null)}
          archived={(reason) => {
            setGone((ids) => new Set(ids).add(archiveTask.id));
            setArchiving(null);
            setOpen(null);
            setToast({
              text: `${archiveTask.id} archived`,
              sub: reason ? "reason saved as a task comment" : "no reason given",
            });
          }}
        />
      )}
      {active && freezeTask && (
        <FreezeDialog
          key={`freeze-${freezeTask.id}`}
          task={freezeTask}
          lane={hud.names[freezeTask.lane] ?? freezeTask.lane}
          close={() => setFreezing(null)}
          frozen={() => {
            setFreezing(null);
            setToast({ text: `${freezeTask.id} freeze requested`, sub: "the task actor applies it" });
          }}
        />
      )}
      {active && moved.asking && (
        <WarnConfirm
          key={moved.asking.task.id}
          task={moved.asking.task}
          from={hud.names[moved.asking.task.lane] ?? moved.asking.task.lane}
          to={hud.names[moved.asking.to] ?? moved.asking.to}
          warnings={moved.asking.warnings}
          busy={moved.asking.busy}
          refused={moved.asking.refused}
          cancel={() => settleWarn(false)}
          confirm={() => settleWarn(true)}
        />
      )}
      {toast && (
        <div id="ef-toast" role="status">
          {toast.text}
          <span> · {toast.sub}</span>
        </div>
      )}
    </main>
  );
}

/** The `hud` fields the view draws. The rest of the HUD (the clock, the DAGs, the feed) changes on most stream events and none of it is on the Kanban. */
const SHOWN = ["cards", "derived", "names", "roles", "types", "ended", "milestoneDone", "doneCount"] as const;

/** `KanbanView`, drawn again only when a field it shows or another prop changes, so an event that moves no card draws none. */
export const Kanban = memo(
  KanbanView,
  ({ hud: before, ...a }, { hud: after, ...b }) =>
    SHOWN.every((k) => before[k] === after[k]) && (Object.keys(a) as (keyof typeof a)[]).every((k) => a[k] === b[k]),
);
