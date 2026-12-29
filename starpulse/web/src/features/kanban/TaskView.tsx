// The task view: every section reads in place and edits in place, one at a time, each Save a guarded write of that section's diff.
import {
  Fragment,
  memo,
  startTransition,
  useCallback,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type MouseEvent,
  type ReactNode,
  useSyncExternalStore,
} from "react";
import { flushSync } from "react-dom";
import { TaskAccountOffer } from "../../shared/accountSwitch";
import { ago, fmtAt, fmtDay, type ClockMode } from "../../shared/clock";
import { frozenNote } from "../../shared/frozen";
import { useMedia, usePhone } from "../../shared/usePhone";
import { columnsOf } from "../../host/derive";
import { ciState, ciTone, INCIDENT_LABEL, prReadState, roleOf, type KanbanTask } from "./kanbanModel";
import { startLane, unheldLane, startable } from "./start";
import { StartCriteria } from "./StartCriteria";
import { DocReader, DocRows } from "./DocReader";
import { Inline, Md, RepoBase } from "./Markdown";
import { sessionNickname } from "./nickname";
import { asOperator, warnsOf } from "./move";
import { SpendRail, plural } from "./spend";
import { useKinds } from "./kinds";
import type { Incident, Pull, Roles, TaskSpend } from "../../api";
import { linksOf, waitedKey } from "../../api/pageStream";
import { streamedLinks } from "../../api/streamedLinks";
import {
  FIELD_VALUES,
  LABEL_RULE,
  repoBase,
  SECTION_NAMES,
  TIERS,
  approveCriterion,
  ciHistory,
  closesOnKey,
  copyToClipboard,
  dependencyRows,
  depRow,
  detailFields,
  editKey,
  fetchLinks,
  fetchOffBoard,
  type OffBoard,
  fetchRecord,
  labelRuleError,
  linkOf,
  menuKey,
  MERGE_LABEL,
  metCount,
  onScrim,
  openSignOff,
  postComment,
  proofLine,
  resolved,
  saveSection,
  saveTask,
  rebased,
  sessionOf,
  linkedSession,
  openComments,
  fetchComments,
  type TaskComment,
  setArea,
  checkCount,
  strikeOf,
  strikerLine,
  wentTo,
  taskActivity,
  taskBody,
  unlistedPulls,
  docLinks,
  type ActivityEvent,
  type CiPull,
  type DepRow,
  type Waited,
  type DocLink,
  type Item,
  type MenuState,
  type Section,
  type TaskDetail,
  type TaskField,
  type TaskRecord,
  type TaskLinks,
  type TaskWhole,
  deedOf,
} from "./taskViewModel";
import { lower, upper } from "../../shared/upper";

export interface TaskViewProps {
  task: KanbanTask;
  /** Every card on the board: the titles and lanes of the tasks this one depends on, and the tasks that depend on it. */
  tasks: KanbanTask[];
  record: TaskRecord | null;
  lane: string;
  /** The page's clock in epoch seconds, for the time in the lane and the ages in the rail. */
  now: number;
  /** The clock Admin chose, which the down account's time is written in. */
  clock: ClockMode;
  milestones: string[];
  refusal: ReactNode;
  startNote: ReactNode;
  /** Why the full record is missing, once its read failed: the modal is no longer busy waiting for it. */
  readNote?: ReactNode;
  /** The task's Detail, once read: its revision count (how many times the plan was rewritten after work began, which the plan heading links to in Activity) and incident. */
  detail?: TaskDetail | null;
  /** The task's spend: undefined until its read lands, null when it cannot be reported. */
  spend?: TaskSpend | null;
  /** True while the task's record read is still unanswered. */
  reading?: boolean;
  /** What the record read answered beside the task: the milestone and docs the Docs rows open, and the actor faults Activity lists. */
  linked?: Pick<TaskWhole, "task" | "milestone" | "docs" | "faults"> | null;
  /** The Waiting stack the task sits in, listed in its own row. */
  stack?: ReactNode;
  names?: Record<string, string>;
  /** Which State plays which part, as the snapshot publishes it: the part, never the State's id, decides what the view offers. */
  roles: Roles;
  saving: boolean;
  claiming: boolean;
  close: () => void;
  /** Open another task's modal. */
  open: (id: string) => void;
  hide: () => void;
  starMap: () => void;
  move: (to: string) => void;
  start: () => void;
  archive?: () => void;
  /** Open the dialog that asks why to freeze the task; absent where the page cannot write. */
  freeze?: () => void;
  /** Ask the task actor to unfreeze the task at once. */
  unfreeze?: () => void;
  onSaved?: (record: TaskRecord, changed: TaskField[]) => void;
  /** The section whose editor starts open: a deterministic entry state for the self-contained preview and static render tests. */
  initialEditing?: Section;
}

interface FieldProps {
  field: TaskField;
  editing: boolean;
  bad: boolean;
}
const fieldClass = (base: string, live: boolean, bad: boolean) => `${base}${live ? " live" : ""}${bad ? " bad" : ""}`;

function Txt({
  value,
  label,
  className = "",
  long,
  focus,
  onChange,
  ...f
}: FieldProps & {
  value: string;
  label: string;
  className?: string;
  long?: boolean;
  focus?: boolean;
  onChange: (value: string) => void;
}) {
  const el = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const t = el.current;
    if (!focus || !f.editing || !t) return;
    t.focus();
    t.setSelectionRange(t.value.length, t.value.length);
  }, [focus, f.editing]);
  const classes = fieldClass(`fv${long ? " long" : ""}${className && ` ${className}`}`, f.editing, f.bad);
  return (
    <textarea
      ref={el}
      data-field={f.field}
      className={classes}
      rows={long ? 7 : 1}
      value={value}
      placeholder="—"
      aria-label={label}
      readOnly={!f.editing}
      tabIndex={f.editing || long ? 0 : -1}
      onChange={(e) => onChange(e.currentTarget.value)}
    />
  );
}

function Select({
  value,
  options,
  label,
  onChange,
  ...f
}: FieldProps & {
  value: string;
  options: [string, string][];
  label: string;
  onChange: (value: string) => void;
}) {
  const known = options.some(([v]) => v === value) ? options : [...options, [value, value] as [string, string]];
  return (
    <select
      data-field={f.field}
      className={fieldClass("fv", true, f.bad)}
      aria-label={label}
      value={value}
      onChange={(e) => onChange(e.currentTarget.value)}
    >
      {known.map(([v, t]) => (
        <option key={v} value={v}>
          {t}
        </option>
      ))}
    </select>
  );
}

/** A free-form label, with a × to remove it while Details is open; the read table lists them as a ChipList. */
const Chip = ({ value, remove }: { value: string; remove?: (value: string) => void }) => (
  <span className="chip">
    {value}
    {remove && (
      <button className="x" aria-label={`Remove ${value}`} onClick={() => remove(value)}>
        ×
      </button>
    )}
  </span>
);
const ChipList = ({ values }: { values: string[] }) =>
  values.length ? (
    <span className="chips">
      {values.map((v) => (
        <Chip key={v} value={v} />
      ))}
    </span>
  ) : (
    <span className="k">—</span>
  );

const LanePill = ({ lane, role, name }: { lane: string; role?: string; name: string }) => (
  <span className="tvlane" data-lane={lane} data-role={role}>
    <i />
    {name}
  </span>
);

/** One section of the right rail: a small-caps heading with its count, the live state first. */
function RailSection({ name, count, children }: { name: string; count?: number | string; children: ReactNode }) {
  return (
    <section className="sec rs">
      <div className="sh">
        <span className="t">{name}</span>
        {count ? <span className="n">{count}</span> : null}
      </div>
      {children}
    </section>
  );
}

/** The session that holds the task as a link that opens it in a new tab, or why none does. */
function SessionRows({
  session,
  assignee,
  worked,
  startLane,
}: {
  session: ReturnType<typeof sessionOf>;
  assignee: string;
  worked: boolean;
  startLane: boolean;
}) {
  if (session) {
    return (
      <div className="session">
        <a href={session.url} target="_blank" rel="noopener" className="big">
          <span className="p" />
          Open the claiming session ↗
        </a>
        <dl className="who2">
          {assignee && (
            <>
              <dt>Assignee</dt>
              <dd>{sessionNickname(assignee) ?? assignee}</dd>
            </>
          )}
          <dt>Session</dt>
          <dd>
            <code>{session.id.slice(0, 8)}</code>
            <button
              type="button"
              className="mini"
              title="Copy the resume command"
              onClick={() => void copyToClipboard(`claude --resume ${session.id}`)}
            >
              ⧉ resume
            </button>
          </dd>
        </dl>
        {session.line && <div className="k">{session.line}</div>}
      </div>
    );
  }
  return (
    <div className="none">
      {worked
        ? "No session has claimed it: worked by hand"
        : startLane
          ? "No session holds this task. ▶ Start session opens one."
          : "No session holds this task"}
    </div>
  );
}

const checkClass = (p: Pull) =>
  p.merged ? "merged" : p.closed ? "closed" : p.conflicting || upper(p.checks) === "FAILING" ? "fail" : lower(p.checks);

/** The CI state an unmerged pull request's row draws. An open one takes a conflict from its own verdict alone, never from the history's last step. */
const rowState = (state: string, p: Pull) => {
  if (p.closed) return state;
  return p.conflicting ? "conflicting" : ciState(upper(state) === "CONFLICTING" ? "running" : state, [p]);
};

/** One pull request's row: one state beside its link, the CI state when `ci` is recorded, and its unread review count, or "not read yet" with the reason; its CI counts go on the line below when `counted`. */
function PullRow({ p, ci, mapped, counted }: { p: Pull; ci?: CiPull; mapped?: string | null; counted: boolean }) {
  const read = prReadState(p);
  const conflicted = p.conflicting && !p.merged && !p.closed;
  return (
    <div className="pull">
      <a href={p.url} target="_blank" rel="noopener">
        {p.repo}#{p.number} ↗
      </a>
      {read.read ? (
        <>
          {ci && !p.merged ? (
            <CiState c={{ ...ci, state: rowState(ci.state, p) }} mapped={mapped} />
          ) : (
            <span className={`chk ${checkClass(p)}`}>
              <i />
              {conflicted
                ? "conflicting"
                : upper(read.state) === "OPEN"
                  ? `checks ${lower(read.checks)}`
                  : lower(read.state)}
            </span>
          )}
          {read.unreviewed > 0 && <span className="rd">{plural(read.unreviewed, "unread review")}</span>}
        </>
      ) : (
        <>
          <span className="chk unread">
            <i />
            {read.label}
          </span>
          <span className="rd">{read.reason}</span>
        </>
      )}
      {ci && counted && <CiLine c={ci} />}
    </div>
  );
}

/** The rail lists whose fade the next frame reads. */
const fading = new Set<HTMLElement>();
/** Fades each list in `fading` that has rows below its edge: every list is read before any is written, so all of them cost one layout. */
function fadeAll() {
  const read = [...fading].map((box) => [box, box.scrollTop + box.clientHeight >= box.scrollHeight - 2] as const);
  fading.clear();
  for (const [box, end] of read) box.classList.toggle("end", end);
}
const fadeSoon = (box: HTMLElement) => {
  if (!fading.size) requestAnimationFrame(fadeAll);
  fading.add(box);
};

/** A rail list that scrolls inside a capped height, fading its lower edge until the last row is in view. The fade is read a frame after
 *  the commit, where the layout the paint needs is read once, not forced inside the commit's effects against a document the commit just changed. */
function Box({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = ref.current!;
    fadeSoon(box);
    return () => void fading.delete(box);
  });
  return (
    <div ref={ref} className="box" onScroll={(e) => fadeSoon(e.currentTarget)}>
      {children}
    </div>
  );
}

/** A pull request's runs, re-runs and rebases; whether it conflicts is its light's to say. */
function CiCounts({ c }: { c: Pick<CiPull, "runs" | "reruns" | "rebases"> }) {
  return (
    <>
      {[plural(c.runs, "run"), plural(c.reruns, "re-run"), plural(c.rebases, "rebase")].map((text, i) => (
        <span key={i} className={text.startsWith("0 ") ? "c z" : "c"}>
          {text}
        </span>
      ))}
    </>
  );
}

/** The state a pull request's CI trail left it in, coloured as the checks dots are, naming the third party that moves the machine. */
function CiState({ c, mapped }: { c: CiPull; mapped?: string | null }) {
  return (
    <span className={`chk ${ciTone(c.state)}`} title={mapped ? `mapped from ${mapped}` : undefined}>
      <i />
      {lower(c.state).replace(/_/g, " ")}
    </span>
  );
}

/** A pull request's CI counts, on the line below its link. */
function CiLine({ c }: { c: CiPull }) {
  return (
    <div className="ci">
      <span className="cnt">
        <CiCounts c={c} />
      </span>
    </div>
  );
}

/** `owner/repo#N` for a pull request url, or the url itself when it is not shaped as one. */
const pullName = (url: string) => /([^/]+\/[^/]+)\/pull\/(\d+)/.exec(url)?.slice(1).join("#") ?? url;

/** The task's pull requests, each with its CI line, under the task's CI totals when it has two or more; a CI entry no pull request matches is its own row. Counts need the record's whole trail: a card holds only the steps that arrived live. */
function PullRows({ task, counted }: { task: KanbanTask; counted: boolean }) {
  const history = ciHistory(task);
  const mapped = task.machines.find((m) => m.machine === "ci")?.source;
  const ciOf = new Map((history?.pulls ?? []).map((c) => [c.number, c]));
  const unmatched = unlistedPulls(task, history);
  if (!task.prs.length && !unmatched.length) return <span className="none">None yet</span>;
  return (
    <>
      {counted && history && history.pulls.length > 1 && (
        <div className="tot">
          <CiCounts c={history.total} />
        </div>
      )}
      <Box>
        <div className="prs">
          {task.prs.map((p) => (
            <PullRow key={`${p.repo}#${p.number}`} p={p} ci={ciOf.get(p.number)} {...{ mapped, counted }} />
          ))}
          {unmatched.map((c, i) => (
            <div key={i} className="pull">
              {c.url ? (
                <a href={c.url} target="_blank" rel="noopener">
                  {pullName(c.url)} ↗
                </a>
              ) : (
                <span className="k">pull request</span>
              )}
              <CiState c={c} mapped={mapped} />
              {counted && <CiLine c={c} />}
            </div>
          ))}
        </div>
      </Box>
    </>
  );
}

/** A pull request's name that breaks only after its owner, its number never stranded from the arrow. */
function FixName({ name }: { name: string }) {
  const at = name.indexOf("/") + 1;
  return (
    <>
      {name.slice(0, at)}
      <wbr />
      <span className="nw">{name.slice(at)} ↗</span>
    </>
  );
}

/** The incident the task owns, from its Detail: what it holds and every task it parked, uncapped. */
function IncidentSection({
  incident,
  tasks,
  names,
  roles,
  open,
  waited,
}: {
  waited: Waited;
  incident: Incident;
  tasks: KanbanTask[];
  names: Record<string, string>;
  roles: Roles;
  open: (id: string) => void;
}) {
  const { source, openedAt, finders, topic, failingPull, fixPulls, parked } = incident;
  const row = depRow(new Map(tasks.map((t) => [t.id, t])), waited);
  const field = (name: string, value: ReactNode) => (
    <tr>
      <td>{name}</td>
      <td>{value}</td>
    </tr>
  );
  return (
    <RailSection name="Incident">
      <table className="props">
        <tbody>
          {field("source", source)}
          {field("opened", openedAt ? fmtAt(openedAt) : "—")}
          {field("finders", finders.map((s) => sessionNickname(s) ?? s).join(", "))}
          {field("topic", failingPull ? `${topic} · failing pull requests only` : topic)}
          {field(
            "fix",
            fixPulls.length
              ? fixPulls.map((url) => (
                  <div key={url}>
                    <a href={url} target="_blank" rel="noopener">
                      <FixName name={pullName(url)} />
                    </a>
                  </div>
                ))
              : "no pull request yet",
          )}
        </tbody>
      </table>
      {parked.length > 0 && (
        <div className="deps">
          <div className="lb">Parked · {parked.length}</div>
          <Box>
            <DepRows rows={parked.map((ref) => row(ref.key))} names={names} roles={roles} open={open} />
          </Box>
        </div>
      )}
    </RailSection>
  );
}

/** A dependency the snapshot leaves out, from the one read of every such row: a Done one reads as any other, an archived one shows its title and opens nothing, and only one with neither is off the board. */
function OffBoardDep({
  row,
  names,
  roles,
  open,
}: {
  row: DepRow;
  names: Record<string, string>;
  roles: Roles;
  open: (id: string) => void;
}) {
  const { id, pending } = row;
  const key = waitedKey(id);
  const [found, setFound] = useState<OffBoard | null | undefined>(undefined);
  const [lookupFailed, setLookupFailed] = useState(false);
  useEffect(() => {
    if (pending) return;
    let current = true;
    void fetchOffBoard(key).then(
      (read) => {
        if (!current) return;
        setLookupFailed(false);
        setFound(read);
      },
      () => current && setLookupFailed(true),
    );
    return () => {
      current = false;
    };
  }, [key, pending]);
  if (found && (upper(found.lane) === upper(roles.done) || upper(found.lane) === "COMPLETED"))
    return (
      <DepRows
        rows={[{ id, title: found.title, lane: roles.done ?? found.lane, owner: row.owner ?? found.owner }]}
        names={names}
        roles={roles}
        open={open}
      />
    );
  if (found && upper(found.lane) === "ARCHIVED")
    return (
      <div className="dep off">
        <span className="id">{id}</span>
        <span className="tt">{found.title}</span>
        <LanePill lane="archived" role={roleOf(roles, "archived")} name="Archived" />
      </div>
    );
  return (
    <div className="dep off">
      <span className="id">{id}</span>
      <span className="tt">
        {!pending && lookupFailed ? "could not be read" : found !== undefined && "not on the board"}
      </span>
    </div>
  );
}

/** A dependency or a held task: its id, title and lane, opening that task's modal. */
function DepRows({
  rows,
  names,
  roles,
  open,
}: {
  rows: DepRow[];
  names: Record<string, string>;
  roles: Roles;
  open: (id: string) => void;
}) {
  return rows.map((r) =>
    r.lane === null ? (
      <OffBoardDep key={r.id} row={r} names={names} roles={roles} open={open} />
    ) : (
      <button key={r.id} className="dep" onClick={() => open(waitedKey(r.id))}>
        <span className="id">{r.id}</span>
        <span className="tt">
          {r.owner && "⚡ "}
          {r.title}
        </span>
        <LanePill lane={r.lane} role={roleOf(roles, r.lane)} name={names[r.lane] ?? r.lane} />
      </button>
    ),
  );
}

interface ChecksProps {
  name: string;
  items: Item[];
  editing: boolean;
  bad: boolean;
  /** The saved criteria the draft opened, by number. */
  saved: Map<number, Item>;
  evidence: Record<number, string>;
  tried: Set<number>;
  change: (items: Item[]) => void;
  setEvidence: (n: number, value: string) => void;
  open: (id: string) => void;
  now: number;
  phone: boolean;
  /** Approves a sign-off; `approvalRefusal` is the last one the board refused, with why. */
  approve: (item: Item) => void;
  approving: boolean;
  approvalRefusal: { n: number; reason: string } | null;
}

type CriterionProps = Pick<
  ChecksProps,
  "name" | "open" | "now" | "phone" | "approve" | "approving" | "approvalRefusal"
> & {
  item: Item;
};

/** Bring the criterion `n` of the dialog a pressed link is in into view and flash it, as the approved mockup does. */
function jump(event: MouseEvent<HTMLAnchorElement>, n: number) {
  event.preventDefault();
  const row = event.currentTarget.closest(".modal")?.querySelector(`#ac${n}`);
  if (!row) return;
  row.scrollIntoView({ block: "center", behavior: "smooth" });
  row.classList.add("flash");
  setTimeout(() => row.classList.remove("flash"), 1400);
}

/** One row of Activity or Comments. */
// memo: the dialog draws again as each of its reads lands, and a long thread's text is split only when a row changes
const EventRow = memo(function EventRow({ open, ...e }: Omit<ActivityEvent, "key"> & { open: (id: string) => void }) {
  return (
    <div className="ev" data-kind={e.kind}>
      <span className="dot" />
      <div className="hd">
        <span className="who">{e.who}</span>
        <span>{fmtAt(e.at)}</span>
        {e.ac !== undefined && (
          <a className="tag" href={`#ac${e.ac}`} onClick={(event) => jump(event, e.ac!)}>
            AC #{e.ac}
          </a>
        )}
        {e.kind === "system" && <span>event</span>}
      </div>
      <div className="bd">
        <Inline text={e.body} open={open} />
      </div>
      {e.detail && (
        <details className="out">
          <summary>output</summary>
          <pre>{e.detail}</pre>
        </details>
      )}
    </div>
  );
});

/** What became of a struck criterion, linking to where it went, then when and why, and under them who struck it and who approved it. */
function Struck({ item, reason, open }: { item: Item; reason: string; open: (id: string) => void }) {
  const to = item.evidence?.to;
  const day = item.evidence && fmtDay(item.evidence.at);
  const by = strikerLine(item);
  return (
    <>
      <span className="became">
        {to ? (
          <a
            className={`went ${to.task ? "moved" : "rewritten"}`}
            href={to.task ? `?view=kanban&task=${to.task}` : `#ac${to.n}`}
            onClick={(event) => {
              if (!to.task) return jump(event, to.n);
              event.preventDefault();
              open(to.task);
            }}
          >
            {wentTo(item)}
          </a>
        ) : (
          <span className="went dropped">{wentTo(item)}</span>
        )}{" "}
        <span>
          {day && `${day} · `}
          <Inline text={reason} open={open} />
        </span>
      </span>
      {by && <span className="by">{by}</span>}
    </>
  );
}

/** A criterion as it reads: one an event or a sign-off proves carries its label, and a line with its link, what it waits for or what met it, and Approve while a sign-off is open. A struck one's line says what became of it. */
function Criterion({ item, name, open, now, phone, approve, approving, approvalRefusal }: CriterionProps) {
  const strike = strikeOf(item);
  const proof = upper(item.proof) === "EVENT" || upper(item.proof) === "SIGN_OFF" ? lower(item.proof) : "";
  const { text, link } = proof && !strike ? linkOf(item.text) : { text: item.text, link: "" };
  const proofText = proof && proofLine(item, now);
  const signable = openSignOff(item);
  const label = proof && <span className="proof">{proof}</span>;
  const refusalReason = approvalRefusal?.n === item.n && approvalRefusal.reason;
  return (
    <div className={`ritem${resolved(item) ? " done" : ""}`} id={`ac${item.n}`}>
      <input
        type="checkbox"
        ref={(box) => {
          if (box) box.indeterminate = strike !== null;
        }}
        checked={item.checked}
        disabled
        aria-label={`${name} #${item.n} ${strike ? "struck" : "done"}`}
      />
      <span className="nn">#{item.n}</span>
      <span className="tx">
        <Inline text={strike ? `~~${strike.text}~~` : text} open={open} />
        {(strike || (proof && (phone || link || proofText || signable))) && (
          <span className="how">
            {strike && <Struck item={item} reason={strike.reason} open={open} />}
            {phone && label}
            {link && <Inline text={link} open={open} />}
            {proofText && <span>{proofText}</span>}
            {signable && (
              // not `disabled`, which would drop the keyboard's place on the button while the board answers
              <button
                className="savebtn"
                aria-label={`Approve #${item.n}`}
                aria-disabled={approving}
                onClick={() => approve(item)}
              >
                Approve
              </button>
            )}
          </span>
        )}
        {refusalReason && (
          <span className="editrefusal" role="alert">
            {refusalReason}
          </span>
        )}
      </span>
      {!phone && label}
    </div>
  );
}

/** The field a change to a criterion opens under its row, marked once a save found it empty. */
function Reason({
  label,
  value,
  missing,
  focus,
  onChange,
}: {
  label: string;
  value: string;
  missing: boolean;
  focus?: boolean;
  onChange: (value: string) => void;
}) {
  const el = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (focus) el.current?.focus();
  }, [focus]);
  const bad = missing && !value.trim();
  return (
    <label className={`evidence${bad ? " missing" : ""}`}>
      {label}
      <textarea ref={el} value={value} aria-invalid={bad} onChange={(e) => onChange(e.currentTarget.value)} />
    </label>
  );
}

/** A checklist: rows with an inert checkbox showing the state, or in its editor a checkbox, a growing text field and a ✕ per row. A saved row's ✕ and changed text ask why, since a save strikes or rewrites it; a struck row is plain text. */
function Checks({
  name,
  items,
  editing,
  bad,
  saved,
  evidence,
  tried,
  change,
  setEvidence,
  open,
  ...criterionProps
}: ChecksProps) {
  if (!editing) {
    return (
      <div className="rlist">
        {items.length ? (
          items.map((item) => <Criterion key={item.n} item={item} name={name} open={open} {...criterionProps} />)
        ) : (
          <span className="none">—</span>
        )}
      </div>
    );
  }
  return (
    <div className="list">
      {items.map((item, at) => {
        const { n } = item;
        const label = `${name} #${n || "new"}`;
        const was = saved.get(n);
        const struck = was && strikeOf(was);
        const deed = deedOf(item, was);
        const set = (over: Partial<Item>) => change(items.map((old, i) => (i === at ? { ...old, ...over } : old)));
        return (
          <Fragment key={at}>
            <div className="item chk">
              <span className="nn">{n ? `#${n}` : "new"}</span>
              {n ? (
                <input
                  type="checkbox"
                  ref={(box) => {
                    if (box) box.indeterminate = !!struck;
                  }}
                  checked={deed && was ? was.checked : item.checked}
                  disabled={!!(struck || deed)}
                  aria-label={`${label} ${struck ? "struck" : "done"}`}
                  onChange={(e) => set({ checked: e.currentTarget.checked })}
                />
              ) : (
                <span />
              )}
              {struck || item.cut ? (
                <span className="tx cut">{struck?.text ?? item.text}</span>
              ) : (
                <Txt
                  field="acceptanceCriteria"
                  editing
                  bad={bad}
                  value={item.text}
                  label={label}
                  focus={n === 0 || (at === 0 && item.cut === undefined)}
                  onChange={(text) => set({ text })}
                />
              )}
              {!struck && (
                <button
                  className="remove"
                  aria-label={`${!was ? "Remove" : item.cut ? "Keep" : "Strike"} ${label}`}
                  aria-expanded={was && !!item.cut}
                  onClick={() =>
                    was
                      ? set({ text: was.text, checked: was.checked, cut: !item.cut, why: "" })
                      : change(items.filter((_, i) => i !== at))
                  }
                >
                  ✕
                </button>
              )}
            </div>
            {deed && (
              <Reason
                label={`Why ${deed} #${n}`}
                value={item.why ?? ""}
                missing={tried.has(n)}
                focus={item.cut}
                onChange={(why) => set({ why })}
              />
            )}
            {!deed && item.checked && !was?.checked && (
              <Reason
                label={`Evidence for #${n}`}
                value={evidence[n] ?? ""}
                missing={tried.has(n)}
                onChange={(value) => setEvidence(n, value)}
              />
            )}
          </Fragment>
        );
      })}
      <button className="add" onClick={() => change([...items, { n: 0, text: "", checked: false }])}>
        + Add criterion
      </button>
    </div>
  );
}

/** The stylesheet's breakpoint where the two columns stack, the rail on top. */
const STACKED = "(max-width: 1100px)";

const SHUT: MenuState = { open: false, on: -1 };

interface MenuRow {
  key: string;
  body: ReactNode;
  className?: string;
  title?: string;
  run: () => void;
}

/** A button and the menu under it: the arrow keys open it and step, Enter picks, and Escape or a press elsewhere closes the menu alone. The open menu holds the focus, so assistive technology hears the lit row, and a key that closes it gives the focus back to the button. */
function Menu({
  className,
  heading,
  rows,
  disabled = false,
  button,
  children,
}: {
  className: string;
  heading?: string;
  rows: MenuRow[];
  disabled?: boolean;
  button: ButtonHTMLAttributes<HTMLButtonElement> & { [data: `data-${string}`]: string | undefined };
  children: ReactNode;
}) {
  const [menu, setMenu] = useState<MenuState>(SHUT);
  const root = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();
  const enabled = rows.map(() => !disabled);
  const shut = () => {
    opener.current?.focus();
    setMenu(SHUT);
  };
  // the focus is back on the button before a row runs, so a dialog the row opens returns it there
  const pick = (i: number) => {
    shut();
    rows[i].run();
  };
  useEffect(() => {
    if (menu.open) list.current?.focus();
  }, [menu.open]);
  useEffect(() => {
    if (!menu.open) return;
    const onDown = (e: Event) => !root.current?.contains(e.target as Node) && setMenu(SHUT);
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [menu.open]);
  const onKeyDown = (e: React.KeyboardEvent) => {
    const step = menuKey(menu, e.key, enabled);
    if (!step.handled && step.state === menu) return;
    if (step.handled) {
      e.preventDefault();
      e.stopPropagation();
    }
    if (!step.state.open) shut();
    else setMenu(step.state);
    if (step.pick !== null) pick(step.pick);
  };
  return (
    <div ref={root} className="mv" onKeyDown={onKeyDown}>
      <button
        ref={opener}
        type="button"
        {...button}
        aria-haspopup="menu"
        aria-expanded={menu.open}
        disabled={disabled || !rows.length}
        onClick={() => (menu.open ? shut() : setMenu({ open: true, on: 0 }))}
      >
        {children}
      </button>
      {/* the menu keeps the focus while the pointer picks, so the arrow keys still work */}
      <div
        ref={list}
        className={className}
        role="menu"
        aria-label={heading ?? button["aria-label"]}
        tabIndex={-1}
        aria-activedescendant={menu.open ? `${id}-${menu.on}` : undefined}
        hidden={!menu.open}
        onMouseDown={(e) => e.preventDefault()}
      >
        {heading && <div className="lb">{heading}</div>}
        {rows.map((it, i) => (
          <div
            key={it.key}
            id={`${id}-${i}`}
            role="menuitem"
            className={[it.className, i === menu.on && "on"].filter(Boolean).join(" ")}
            aria-disabled={disabled}
            title={it.title}
            onMouseMove={() => setMenu((m) => (m.open && m.on === i ? m : { open: true, on: i }))}
            onClick={(e) => {
              e.stopPropagation();
              if (!disabled) pick(i);
            }}
          >
            {it.body}
          </div>
        ))}
      </div>
    </div>
  );
}

interface Offer {
  to: string;
  text: string;
  allowed: boolean;
  reason: string;
  breaks: number;
}

const moveRow = (it: Offer, move: (to: string) => void): MenuRow => ({
  key: it.to,
  className: !it.allowed ? "guard" : it.breaks ? "warn" : "ok",
  title: it.allowed ? undefined : it.reason,
  run: () => move(it.to),
  body: (
    <>
      <span className="g">{!it.allowed ? "⊘" : it.breaks ? "⚠" : "→"}</span>
      {it.text}
      {it.breaks > 0 && (
        <span className="n">
          · breaks {it.breaks} {it.breaks === 1 ? "rule" : "rules"}
        </span>
      )}
    </>
  ),
});

const fromSnapshot = (task: KanbanTask): TaskRecord => ({
  title: task.title,
  model: (task.model || null) as TaskRecord["model"],
  effort: (task.effort || null) as TaskRecord["effort"],
  priority: "",
  tier: "",
  labels: task.labels,
  milestone: task.milestone,
  description: "",
  plan: "",
  notes: "",
  acceptanceCriteria: task.acceptanceCriteria ?? [],
});

const unnumbered = (r: TaskRecord) => r.acceptanceCriteria.some((item) => !item.n);

/** A read that failed (the task's record unless `what` names another), with the button that reads it again. */
export function UnreadNote({
  retry,
  what = "The full record could not be read.",
}: {
  retry: () => void;
  what?: string;
}) {
  return (
    <div className="editrefusal" role="alert">
      <b>{what}</b>{" "}
      <button className="hidebtn" onClick={retry}>
        Retry
      </button>
    </div>
  );
}

/** The links of task `id`, read as the dialog opens on it and again each time the page reads its cards again. */
function useLinks(id: string, ready: boolean) {
  const reads = useSyncExternalStore(streamedLinks.subscribe, streamedLinks.reads, streamedLinks.reads);
  const [held, setHeld] = useState<{ task: string; links?: TaskLinks; failed: boolean } | null>(null);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    // asked after the task's own read, which the dialog waits on: sent together, the two slow each other on the server
    if (!ready) return;
    let current = true;
    void fetchLinks(id).then((links) => {
      // a failed read keeps what an earlier one drew
      if (current)
        setHeld((had) => ({
          task: id,
          links: links ?? (had?.task === id ? had.links : undefined),
          failed: !links,
        }));
    });
    return () => {
      current = false;
    };
  }, [id, ready, reads, asked]);
  const own = held?.task === id ? held : null;
  return { ...own?.links, failed: !!own?.failed, retry: () => setAsked((n) => n + 1) };
}

export function TaskView(p: TaskViewProps) {
  const phone = usePhone();
  const stacked = useMedia(STACKED);
  const dialog = useRef<HTMLDivElement>(null);
  const opened = p.record ?? fromSnapshot(p.task);
  const [editing, setEditing] = useState<Section | null>(p.record ? (p.initialEditing ?? null) : null);
  const [seenRecord, setSeenRecord] = useState(p.record);
  const [base, setBase] = useState<TaskRecord>(opened);
  const [draft, setDraft] = useState<TaskRecord>(opened);
  const [preview, setPreview] = useState(false);
  const { kinds } = useKinds(editing === "details");
  const [evidence, setEvidence] = useState<Record<number, string>>({});
  const [tried, setTried] = useState<Set<number>>(new Set());
  const [invalid, setInvalid] = useState<Set<TaskField>>(new Set());
  const [writing, setWriting] = useState(false);
  const [planReason, setPlanReason] = useState("");
  const [writeRefusal, setWriteRefusal] = useState<{ reason: string; skill: string } | null>(null);
  const [toast, setToast] = useState("");
  const [pending, setPending] = useState("");
  const [labelRefusal, setLabelRefusal] = useState("");
  const [comment, setComment] = useState("");
  const [posting, setPosting] = useState(false);
  const [reading, setReading] = useState<{ task: string; doc: DocLink } | null>(null);
  // a failed re-read after a save leaves the last read held: its milestone is drawn only under its own name
  const milestone = opened.milestone && p.linked?.task.milestone === opened.milestone ? p.linked.milestone : null;
  const docs = docLinks(opened, milestone, p.linked?.docs ?? []);
  const readDoc = reading?.task === p.task.id ? reading.doc : null;
  const names = p.names ?? {};
  const { roles } = p;
  const canEdit = Boolean(p.record);
  const [thread, setThread] = useState<{ task: string; comments: TaskComment[]; failed?: boolean } | null>(null);
  // the newest read alone is drawn, so one asked before a comment was written cannot take it away
  const asked = useRef(0);
  const readComments = useCallback(async (task: string, read = fetchComments) => {
    const turn = ++asked.current;
    const comments = await read(task);
    if (turn !== asked.current) return;
    // a failed read keeps what an earlier one drew
    // a transition, so a long thread's draw yields to the record's
    startTransition(() =>
      setThread((had) =>
        comments ? { task, comments } : { task, comments: had?.task === task ? had.comments : [], failed: true },
      ),
    );
  }, []);
  useEffect(() => void readComments(p.task.id, openComments), [p.task.id, readComments]);
  const held = thread?.task === p.task.id ? thread : null;
  const written = held?.comments ?? [];
  const change = (field: TaskField, value: TaskRecord[TaskField]) => {
    setDraft((record) => ({ ...record, [field]: value }) as TaskRecord);
    setInvalid((fields) => {
      const next = new Set(fields);
      next.delete(field);
      return next;
    });
  };
  const fp = (field: TaskField, section: Section = field as Section): FieldProps => ({
    field,
    editing: editing === section,
    bad: invalid.has(field),
  });

  // A record can arrive after the snapshot-sized modal opened. Adjust this form before that render completes.
  if (p.record !== seenRecord && !editing) {
    setSeenRecord(p.record);
    if (p.record) {
      setBase(p.record);
      setDraft(p.record);
    }
  }

  const clear = useCallback(() => {
    setEvidence({});
    setTried(new Set());
    setInvalid(new Set());
    setWriteRefusal(null);
    setPending("");
    setLabelRefusal("");
    setPlanReason("");
    setPreview(false);
  }, []);
  const edit = (section: Section) => {
    clear();
    setToast("");
    setDraft(base);
    setEditing(section);
  };
  const cancel = useCallback(() => {
    clear();
    setDraft(base);
    setEditing(null);
  }, [base, clear]);
  const commit = useCallback(
    async (section: Section, next: TaskRecord, notes: Record<number, string>) => {
      if (writing) return;
      setWriting(true);
      setWriteRefusal(null);
      const result = await saveSection(p.task.id, section, base, next, notes, undefined, planReason, roles);
      if (result.ok) {
        // an added row has no number until the board gives it one, so a later save would send it as new again
        const saved =
          result.changed.length && unnumbered(result.record)
            ? ((await fetchRecord(p.task.id, undefined, roles)) ?? result.record)
            : result.record;
        // checking a criterion writes its evidence as a comment
        if (result.changed.length) void readComments(p.task.id);
        clear();
        setBase(saved);
        setDraft(saved);
        setEditing(null);
        setToast(result.changed.length ? `✓ Saved ${SECTION_NAMES[section]}` : "Nothing changed");
        if (result.changed.length) p.onSaved?.(saved, result.changed);
      } else if ("missingEvidence" in result) {
        flushSync(() => setTried(new Set(result.missingEvidence)));
        dialog.current?.querySelector<HTMLElement>(".evidence.missing textarea")?.focus();
      } else {
        const { fresh } = result;
        if (fresh) {
          // the next save is made over the task as it is now, with this draft's own changes alone
          setBase(fresh);
          setDraft(rebased(fresh, base, next));
          // the page holds it too, or a Cancel would bring back the record it replaced
          p.onSaved?.(fresh, []);
        }
        setInvalid(new Set(result.fields));
        // a refused label draws under Add label, where the operator can fix it
        if (section === "details" && result.fields.includes("labels")) setLabelRefusal(result.reason);
        else setWriteRefusal({ reason: result.reason, skill: result.skill });
      }
      // last, so no other write starts while a save is still reading the task back
      setWriting(false);
    },
    [base, clear, p, planReason, readComments, roles, writing],
  );
  const typed = pending.trim();
  const typedError = typed
    ? labelRuleError(typed) || (draft.labels.includes(typed) ? `"${typed}" is already on this task.` : "")
    : "";
  const addLabel = () => {
    if (!typed || typedError) return;
    change("labels", [...draft.labels, typed]);
    setPending("");
  };
  /** A label typed but not yet added is added by the save, once it passes the rule. */
  const save = useCallback(() => {
    if (!editing) return;
    const label = editing === "details" ? pending.trim() : "";
    if (label && (labelRuleError(label) || draft.labels.includes(label))) return;
    void commit(editing, label ? { ...draft, labels: [...draft.labels, label] } : draft, evidence);
  }, [commit, draft, editing, evidence, pending]);
  /** A comment is its own write: it changes no field, lands in Comments and never checkpoints or moves the task. */
  const post = async () => {
    if (!comment.trim() || posting) return;
    setPosting(true);
    const ok = await postComment(p.task.id, comment);
    setPosting(false);
    if (!ok) return setToast("Comment not posted");
    setComment("");
    void readComments(p.task.id);
    const fresh = await fetchRecord(p.task.id, undefined, roles);
    if (fresh) p.onSaved?.(fresh, []);
    setToast("✓ Comment posted");
  };
  useEffect(() => {
    if (!editing) return;
    const onKey = (event: KeyboardEvent) => {
      const action = editKey(event.key, event.ctrlKey, event.metaKey);
      if (!action) return;
      // an open menu holds the focus and takes Escape itself, so it closes and the draft stays
      const menu = (event.target as Element).closest?.(".mv")?.querySelector('[aria-expanded="true"]');
      if (action === "cancel" && menu) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (action === "save") save();
      else cancel();
    };
    // on the document, so a dialog opened over the open editor, which listens on the window, hears its keys first
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [cancel, editing, save]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 2200);
    return () => clearTimeout(timer);
  }, [toast]);

  const criteria = base.start_criteria ?? [];
  const { activity, machines, comments } = taskActivity(p.task, written, p.linked?.faults);
  // a comment's Session Link line outranks the notes', and the holder outranks both
  const link = !p.detail?.assignee && linkedSession(written.map((c) => c.text));
  const sessionRecord = p.record && link ? { ...p.record, session: link } : p.record;
  const ev = ({ key, ...e }: ActivityEvent) => <EventRow key={key} {...e} open={p.open} />;
  const { waits, holders, follows, ...linksRead } = useLinks(p.task.id, !p.reading);
  const waited = { dependencies: waits ?? [], pending: !!p.reading || (!waits && !linksRead.failed) };
  // a change the stream carried is newer than the links read, which the card's stand in for until they land
  useSyncExternalStore(streamedLinks.subscribe, streamedLinks.version, streamedLinks.version);
  const streamed = streamedLinks.of(p.task.id);
  const ownLinks = streamed ?? (waits && linksOf(waits));
  const links = ownLinks ?? p.task;
  const linked = { ...p.task, dependencies: links.dependencies, parks: links.parks };
  const deps = dependencyRows(p.tasks, linked, follows, waited, holders);
  // the card's links leave out the finished ones and an earlier read's may be old, so a refused read is always said
  // until the stream carries the task's own
  const waitsUnread = linksRead.failed && !streamed;
  // what it holds is worth a note only where the cards' own links draw no row either
  const holdsUnread = linksRead.failed && !deps.holds.length;
  // neither the stream nor a card says what it follows, so only an answered read does
  const followsUnread = linksRead.failed && !waits;
  const listed = deps.parkedBy.length + deps.dependsOn.length + deps.holds.length + deps.follows.length;
  const offered = [...columnsOf(roles), ...(roles.done ? [roles.done] : [])]
    .filter((c) => c in p.task.moves)
    .map((c) => {
      const verdict = asOperator(p.task.moves[c]);
      return {
        to: c,
        text: names[c] ?? c,
        allowed: verdict.allowed,
        reason: verdict.reason ?? "",
        breaks: warnsOf(p.task, c).length,
      };
    });
  const startVisible = startLane(p.task, roles) && !p.claiming;
  const working = roles.working ? p.task.moves[roles.working] : undefined;
  const unavailable = p.saving || writing;
  const flagged = base.labels.includes(MERGE_LABEL);
  const [flagging, setFlagging] = useState(false);
  const refusal = useRef<HTMLDivElement>(null);
  /** Ask for the merge, approving every open sign-off in the same write, or take the request back, which leaves an approval standing. No other field is written, so an edit in progress stays open with what was typed. */
  const toggleMerge = async () => {
    if (unavailable || !canEdit) return;
    const toggled = (labels: string[]) =>
      flagged ? labels.filter((label) => label !== MERGE_LABEL) : [...new Set([...labels, MERGE_LABEL])];
    const next = { ...base, labels: toggled(base.labels) };
    const signOffs = flagged ? [] : base.acceptanceCriteria.filter(openSignOff);
    setWriting(true);
    setFlagging(true);
    setWriteRefusal(null);
    setApproved("");
    const result = await saveTask(p.task.id, base, next, {}, undefined, "", roles, signOffs);
    // the board says who approved each and when, so the approved task is read again
    const reread = result.ok && signOffs.length ? await fetchRecord(p.task.id, undefined, roles) : null;
    setWriting(false);
    setFlagging(false);
    if (result.ok) {
      const saved = reread ?? result.record;
      setBase(saved);
      setDraft((mine) => rebased(saved, base, { ...mine, labels: toggled(mine.labels) }));
      p.onSaved?.(saved, result.changed);
      const met = reread?.acceptanceCriteria.find((c) => c.n === signOffs[0].n);
      if (met) setApproved(proofLine(met, p.now));
    } else if ("reason" in result) {
      const { fresh } = result;
      if (fresh) {
        setBase(fresh);
        setDraft((record) => rebased(fresh, base, record));
      }
      // where the columns stack the refusal is drawn under the whole rail, out of view of the button;
      // drawn at once, since a frame can come before React draws it on its own
      flushSync(() => setWriteRefusal({ reason: result.reason, skill: result.skill }));
      refusal.current?.scrollIntoView({ block: "nearest" });
    }
  };
  const [approvalRefusal, setApprovalRefusal] = useState<ChecksProps["approvalRefusal"]>(null);
  // the line as it read on success: its age ticking on would be announced again
  const [approved, setApproved] = useState("");
  /** Approve a sign-off as it is drawn, then draw the task as it is now: approved, or refused over a newer text to read. An edit in progress keeps what was typed. */
  const approve = async (item: Item) => {
    if (unavailable) return;
    setWriting(true);
    setApprovalRefusal(null);
    setApproved("");
    const reason = await approveCriterion(p.task.id, item);
    void readComments(p.task.id);
    const fresh = await fetchRecord(p.task.id, undefined, roles);
    if (fresh) {
      setBase(fresh);
      setDraft((mine) => rebased(fresh, base, mine));
      p.onSaved?.(fresh, []);
    }
    if (reason) setApprovalRefusal({ n: item.n, reason });
    else {
      const met = fresh?.acceptanceCriteria.find((c) => c.n === item.n);
      if (met) setApproved(proofLine(met, p.now));
    }
    setWriting(false);
  };
  const [copied, setCopied] = useState(false);
  const copy = () =>
    void copyToClipboard(p.task.id).then((ok) => {
      if (!ok) return;
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  // the listener stays put while the modal is open: one swapped out mid-dispatch, as a host's redraw for an earlier listener would, never hears that key
  const closeOnKey = useEffectEvent(
    (event: KeyboardEvent) => !event.defaultPrevented && closesOnKey(event.key, editing !== null) && p.close(),
  );
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => closeOnKey(event);
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);

  const pen = (section: Section) =>
    canEdit &&
    editing !== section && (
      <button
        className="pen"
        title={`Edit ${SECTION_NAMES[section]}`}
        aria-label={`Edit ${SECTION_NAMES[section]}`}
        onClick={() => edit(section)}
      >
        ✎ Edit
      </button>
    );
  const bar = (
    <div className="edbar">
      <span className="k">Ctrl+Enter saves · Esc cancels</span>
      <button className="cancelbtn" onClick={cancel}>
        Cancel
      </button>
      <button className="savebtn" disabled={writing} onClick={save}>
        Save
      </button>
    </div>
  );
  /** One editable section: its heading with the ✎, the body, and while it is the open one an outline and the bar. */
  const sec = (section: Section, name: string, body: ReactNode, count?: string, rail = false, after?: ReactNode) => (
    <section className={`sec${rail ? " rs" : ""}${editing === section ? " on" : ""}`}>
      <div className="sh">
        <span className="t">{name}</span>
        {after}
        {count && <span className="n">{count}</span>}
        {pen(section)}
      </div>
      {body}
      {editing === section && bar}
    </section>
  );
  const criteriaSection = () => {
    const items = draft.acceptanceCriteria;
    return sec(
      "acceptanceCriteria",
      "Acceptance criteria",
      <Checks
        name="Acceptance criteria"
        items={items}
        editing={editing === "acceptanceCriteria"}
        bad={invalid.has("acceptanceCriteria")}
        saved={new Map(base.acceptanceCriteria.filter((item) => item.n).map((item) => [item.n, item]))}
        evidence={evidence}
        tried={tried}
        change={(value) => change("acceptanceCriteria", value)}
        setEvidence={(n, value) => setEvidence((all) => ({ ...all, [n]: value }))}
        open={p.open}
        now={p.now}
        phone={phone}
        approve={(item) => void approve(item)}
        approving={unavailable}
        approvalRefusal={approvalRefusal}
      />,
      checkCount(items),
    );
  };
  // A section the record has yet to fill: a placeholder while it loads, nothing once the read failed.
  const loading = (name: string) =>
    p.readNote ? null : (
      <section className="sec skel" aria-label={name}>
        <div className="sh">
          <span className="t">{name}</span>
        </div>
        <div className="bar" />
        <div className="bar short" />
      </section>
    );
  // The plan heading's count of rewrites after work began, which scrolls to Activity where the reasons are.
  const revisions = p.detail?.planRevisions;
  const revised = !!revisions && (
    <a
      className="rev"
      href="#activity"
      onClick={(e) => {
        e.preventDefault();
        document.getElementById("activity")?.scrollIntoView({ block: "start" });
      }}
    >
      {"revised " + revisions + "×"}
    </a>
  );
  const prose = (section: "plan" | "notes", name: string) => {
    const shown = section === "notes" ? taskBody(draft).notes : draft.plan;
    // An empty plan has no section to show: only an entry point to write one.
    if (section === "plan" && editing !== section && !shown.trim())
      return canEdit ? (
        <button className="addbtn" onClick={() => edit(section)}>
          + Add plan
        </button>
      ) : null;
    // Rewriting a plan that exists asks why: once work has begun the board records the reason as a plan revision and refuses the edit without one.
    const asksWhy = section === "plan" && base.plan.trim() !== "";
    return sec(
      section,
      name,
      editing === section ? (
        <>
          <Txt
            {...fp(section)}
            value={draft[section]}
            label={name}
            long
            focus
            onChange={(value) => change(section, value)}
          />
          {asksWhy && (
            <input
              className={fieldClass("fv reason", true, false)}
              type="text"
              value={planReason}
              placeholder="Why is the plan changing? (required once work has begun)"
              aria-label="Reason for revising the plan"
              onChange={(e) => setPlanReason(e.currentTarget.value)}
            />
          )}
        </>
      ) : shown.trim() ? (
        <Md text={shown} open={p.open} />
      ) : (
        <span className="none">—</span>
      ),
      undefined,
      false,
      section === "plan" && revised,
    );
  };
  const row = (name: string, value: ReactNode, className?: string) => (
    <tr key={name} className={className}>
      <td>{name}</td>
      <td>{value}</td>
    </tr>
  );
  const tab = (on: boolean, text: string) => (
    <button
      role="tab"
      aria-selected={preview === on}
      className={preview === on ? "on" : ""}
      onClick={() => setPreview(on)}
    >
      {text}
    </button>
  );

  /** The lane's own action: Start session in Ready, Merge when ready in Review, none in any other lane. */
  const action = startVisible ? (
    <button
      className="startbtn"
      disabled={!startable(p.task, roles) || unavailable}
      title={startable(p.task, roles) ? undefined : working?.reason}
      onClick={p.start}
    >
      ▶ Start session
    </button>
  ) : (
    p.task.lane === roles.review && (
      // aria-disabled, not disabled, so the button keeps the focus while its save runs
      <button
        type="button"
        className="startbtn"
        aria-pressed={flagged}
        aria-disabled={unavailable || !canEdit}
        onClick={() => void toggleMerge()}
      >
        {flagged && "✓ "}Merge when ready
      </button>
    )
  );
  const more: MenuRow[] = [
    { key: "hide", body: "Hide task", run: p.hide },
    ...(p.task.frozen
      ? p.unfreeze
        ? [{ key: "unfreeze", body: "Unfreeze", className: "ice", run: p.unfreeze }]
        : []
      : p.freeze
        ? [{ key: "freeze", body: "Freeze…", className: "ice", run: p.freeze }]
        : []),
    ...(p.archive ? [{ key: "archive", body: "Archive…", className: "danger", run: p.archive }] : []),
  ];

  const rail = (
    <div key="rail" className="tvcol tvrail">
      {p.refusal}
      {p.startNote}
      <RailSection name="Status">
        <div className="row">
          <Menu
            className="mvmenu"
            heading="Move to"
            rows={offered.map((it) => moveRow(it, p.move))}
            disabled={unavailable}
            button={{
              className: "lanebtn",
              "data-lane": p.task.lane,
              "data-role": roleOf(roles, p.task.lane),
              "aria-label": `${p.lane}, move to another lane`,
              title: unavailable
                ? "Finish editing before moving this task"
                : offered.length
                  ? undefined
                  : "no moves from here",
            }}
          >
            <i />
            {p.lane}
          </Menu>
          {p.task.entered > 0 && <span className="k">{`for ${ago(p.now - p.task.entered)}`}</span>}
        </div>
        {p.task.frozen && <div className="frozenote">❄ {frozenNote(p.task.frozen)}</div>}
        {p.stack && (
          <table className="props">
            <tbody>
              <tr className="ro">
                <td>waiting stack</td>
                <td className="stacklist">{p.stack}</td>
              </tr>
            </tbody>
          </table>
        )}
      </RailSection>
      <RailSection name="Session">
        <SessionRows
          session={sessionOf(p.task, sessionRecord, p.now, unheldLane(p.task, roles))}
          assignee={p.task.assignee}
          worked={p.task.lane === roles.working}
          startLane={startLane(p.task, roles)}
        />
        <TaskAccountOffer
          task={p.task}
          waiting={roles.waiting}
          clock={p.clock}
          home={() => {
            const find = (at: string) => dialog.current?.querySelector<HTMLElement>(at);
            return find(".session a") ?? find(".tvx") ?? null;
          }}
        />
      </RailSection>
      {criteria.length > 0 && (
        <RailSection name="Start Criteria" count={`${metCount(criteria)}/${criteria.length} met`}>
          <StartCriteria criteria={criteria} now={p.now} />
        </RailSection>
      )}
      <RailSection name="Pull requests" count={p.task.prs.length + unlistedPulls(p.task, ciHistory(p.task)).length}>
        <PullRows task={p.task} counted={!!p.record} />
      </RailSection>
      <RailSection name="Spend">
        <SpendRail key={p.task.id} spend={p.spend} />
      </RailSection>
      {p.task.labels.includes(INCIDENT_LABEL) && p.detail?.rel.incident && (
        <IncidentSection incident={p.detail.rel.incident} {...{ waited, names, roles }} tasks={p.tasks} open={p.open} />
      )}
      {listed > 0 && (
        <RailSection name="Dependencies" count={listed + deps.more}>
          <div className="deps">
            {deps.parkedBy.map((park) => (
              <Fragment key={park.id}>
                <div className="lb">⚡ Parked by {park.source}</div>
                <Box>
                  <DepRows rows={[park]} names={names} roles={roles} open={p.open} />
                </Box>
              </Fragment>
            ))}
            {deps.dependsOn.length > 0 && (
              <>
                <div className="lb">Depends on</div>
                <Box>
                  <DepRows rows={deps.dependsOn} names={names} roles={roles} open={p.open} />
                </Box>
              </>
            )}
            {deps.follows.length > 0 && (
              <>
                <div className="lb">Follows</div>
                <Box>
                  <DepRows rows={deps.follows} names={names} roles={roles} open={p.open} />
                </Box>
              </>
            )}
            {deps.holds.length > 0 && (
              <>
                <div className="lb">Holds</div>
                <Box>
                  <DepRows rows={deps.holds} names={names} roles={roles} open={p.open} />
                </Box>
                {deps.more > 0 && <div className="k">+{deps.more} more</div>}
              </>
            )}
          </div>
        </RailSection>
      )}
      {docs.length > 0 && (
        <RailSection name="Docs" count={docs.length}>
          <DocRows links={docs} reading={readDoc?.id ?? null} open={(doc) => setReading({ task: p.task.id, doc })} />
        </RailSection>
      )}
      {sec(
        "details",
        "Details",
        (() => {
          const live = editing === "details";
          const { area, chips } = detailFields(draft.labels);
          const labelFp = { ...fp("labels", "details"), bad: false };
          // the Area choices scan every task on the board: read only once the field is editable, not on every draw of the modal
          const areas = live
            ? [...new Set([...p.tasks.map((t) => detailFields(t.labels).area), area])].filter(Boolean).sort()
            : [];
          const pick = (name: "size" | "model" | "effort") => (
            <Select
              {...fp(name, "details")}
              label={name[0].toUpperCase() + name.slice(1)}
              value={lower(String(draft[name] ?? ""))}
              options={[["", "—"], ...FIELD_VALUES[name].map((v): [string, string] => [String(v), String(v)])]}
              onChange={(value) =>
                // the draft keeps the server's own spelling of the value it already holds
                change(
                  name,
                  lower(String(base[name])) === value
                    ? base[name]
                    : (FIELD_VALUES[name].find((v) => String(v) === value) ?? null),
                )
              }
            />
          );
          const note = typedError || labelRefusal;
          return (
            <table className="props">
              <tbody>
                {row(
                  "kind",
                  live ? (
                    <Select
                      {...fp("kind", "details")}
                      label="Kind"
                      value={draft.kind ?? ""}
                      options={[["", "—"], ...kinds]}
                      onChange={(value) => change("kind", value || null)}
                    />
                  ) : (
                    lower(draft.kind) || "—"
                  ),
                )}
                {row("size", live ? pick("size") : draft.size ? <span className="sz">{draft.size}</span> : "—")}
                {row(
                  "area",
                  live ? (
                    <Select
                      {...labelFp}
                      label="Area"
                      value={area}
                      options={[["", "—"], ...areas.map((v): [string, string] => [v, v])]}
                      onChange={(value) => change("labels", setArea(draft.labels, value))}
                    />
                  ) : (
                    area || "—"
                  ),
                )}
                {row(
                  "tier",
                  live ? (
                    <Select
                      {...fp("tier", "details")}
                      label="Tier"
                      value={upper(draft.tier) === "REGRESSION" ? "regression" : ""}
                      options={TIERS}
                      onChange={(value) => change("tier", value)}
                    />
                  ) : (
                    lower(draft.tier) || "standard"
                  ),
                )}
                {row("model", live ? pick("model") : lower(draft.model) || "—")}
                {row("effort", live ? pick("effort") : lower(draft.effort) || "—")}
                {!live && draft.type && row("type", lower(draft.type))}
                {row(
                  "labels",
                  live ? (
                    <>
                      <div className={fieldClass("fv chips", true, Boolean(note))}>
                        {chips.map((v) => (
                          <Chip
                            key={v}
                            value={v}
                            remove={(value) =>
                              change(
                                "labels",
                                draft.labels.filter((label) => label !== value),
                              )
                            }
                          />
                        ))}
                        <input
                          className="chipinput"
                          placeholder="add label"
                          aria-label="Add label"
                          value={pending}
                          onChange={(e) => {
                            setPending(e.currentTarget.value);
                            setLabelRefusal("");
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && !e.ctrlKey && !e.metaKey) {
                              e.preventDefault();
                              addLabel();
                            }
                          }}
                        />
                      </div>
                      <div className={`rule${note ? " err" : ""}`} role="status">
                        {note || LABEL_RULE}
                      </div>
                    </>
                  ) : (
                    <ChipList values={chips} />
                  ),
                  "sep",
                )}
                {row(
                  "milestone",
                  live ? (
                    <Select
                      {...fp("milestone", "details")}
                      label="Milestone"
                      value={draft.milestone}
                      options={[["", "—"], ...p.milestones.map((v): [string, string] => [v, v])]}
                      onChange={(value) => change("milestone", value)}
                    />
                  ) : (
                    draft.milestone || "—"
                  ),
                )}
                {!live &&
                  row(
                    "created",
                    <span className="k">{p.task.created ? `${ago(p.now - p.task.created)} ago` : "—"}</span>,
                  )}
              </tbody>
            </table>
          );
        })(),
        undefined,
        true,
      )}
    </div>
  );

  return (
    <RepoBase.Provider value={repoBase(p.task.prs)}>
      <div id="kbm" onClick={(event) => onScrim(event.target, event.currentTarget) && p.close()}>
        <div
          ref={dialog}
          className="modal tv"
          role="dialog"
          aria-label={`${p.task.id} ${base.title}`}
          aria-busy={!p.readNote && (!p.record || Boolean(p.reading))}
        >
          <div className="tvhead">
            <div className="tvmeta">
              <div className="ident">
                {/* as wide as the id or "Copied", whichever is longer, so copying moves nothing after it */}
                <button
                  type="button"
                  className={`tid${copied ? " ok" : ""}`}
                  style={{ minWidth: `calc(${Math.max(p.task.id.length, "Copied".length)} * (1ch + .02em))` }}
                  title={`Copy ${p.task.id}`}
                  aria-label={`Copy ${p.task.id}`}
                  onClick={copy}
                >
                  {copied ? "Copied" : p.task.id}
                </button>
                {(p.saving || flagging) && <span className="k">saving</span>}
                {!phone && (
                  <a
                    href="/"
                    onClick={(e) => {
                      e.preventDefault();
                      p.starMap();
                    }}
                  >
                    Open in Star Map ↗
                  </a>
                )}
              </div>
              <div className="acts">
                {!phone && action}
                <Menu className="moremenu" rows={more} button={{ className: "dots", "aria-label": "More actions" }}>
                  ⋯
                </Menu>
                <button className="tvx" onClick={p.close} aria-label="Close">
                  ✕
                </button>
              </div>
            </div>
            <div className={`titlerow${editing === "title" ? " on" : ""}`}>
              <Txt
                {...fp("title")}
                value={draft.title}
                label="Title"
                className="title"
                focus
                onChange={(value) => change("title", value)}
              />
              {pen("title")}
              {editing === "title" && bar}
            </div>
            {phone && action && <div className="mainrow">{action}</div>}
          </div>
          {(p.readNote || held?.failed || waitsUnread || holdsUnread || followsUnread) && (
            <div className="tvnote">
              {p.readNote || (
                <UnreadNote
                  what={
                    held?.failed || waitsUnread
                      ? undefined
                      : `What this task ${holdsUnread ? "holds" : "follows"} could not be read.`
                  }
                  retry={() => {
                    if (held?.failed) void readComments(p.task.id);
                    if (linksRead.failed) linksRead.retry();
                  }}
                />
              )}
            </div>
          )}
          <div className="tvbody">
            {stacked && rail}
            <div key="left" className="tvcol tvleft">
              {writeRefusal && (
                <div ref={refusal} className="editrefusal" role="alert">
                  <b>Save refused.</b> {writeRefusal.reason}
                  {writeRefusal.skill && (
                    <div>
                      Required skill: <code>{writeRefusal.skill}</code>
                    </div>
                  )}
                </div>
              )}
              {readDoc ? (
                <DocReader link={readDoc} milestone={milestone} back={() => setReading(null)} open={p.open} />
              ) : (
                <>
                  {p.record
                    ? sec(
                        "description",
                        "Description",
                        editing === "description" ? (
                          <>
                            <div className="tabs" role="tablist">
                              {tab(false, "Write")}
                              {tab(true, "Preview")}
                              <span className="k">Markdown</span>
                            </div>
                            {preview ? (
                              <Md
                                text={draft.description}
                                className="md prev"
                                drawn={criteria.length > 0}
                                open={p.open}
                              />
                            ) : (
                              <Txt
                                {...fp("description")}
                                value={draft.description}
                                label="Description"
                                long
                                focus
                                onChange={(value) => change("description", value)}
                              />
                            )}
                          </>
                        ) : (
                          <Md text={taskBody(draft).description} drawn={criteria.length > 0} folds open={p.open} />
                        ),
                      )
                    : loading("Description")}
                  {p.record || p.task.acceptanceCriteria ? criteriaSection() : loading("Acceptance criteria")}
                  {p.record ? prose("plan", "Implementation plan") : loading("Implementation plan")}
                  {p.record ? prose("notes", "Notes") : loading("Notes")}
                  <section className="sec" id="activity">
                    <div className="sh">
                      <span className="t">Activity</span>
                      {activity.length > 0 && <span className="n">{activity.length}</span>}
                    </div>
                    {activity.length > 0 && <div className="acts2">{activity.map(ev)}</div>}
                    {machines.map((m) => (
                      <details key={m.machine} className="mgroup">
                        <summary>
                          <span className="who">{m.machine}</span>
                          <span className="n">{m.steps.length}</span>
                          <span className="st">{lower(m.state).replace(/_/g, " ")}</span>
                          <span>{fmtAt(m.at)}</span>
                        </summary>
                        <div className="acts2">{m.steps.map(ev)}</div>
                      </details>
                    ))}
                    {held && !held.failed && activity.length === 0 && machines.length === 0 && (
                      <span className="none">No activity yet</span>
                    )}
                  </section>
                  <section className="sec" id="comments">
                    <div className="sh">
                      <span className="t">Comments</span>
                      {comments.length > 0 && <span className="n">{comments.length}</span>}
                    </div>
                    {comments.length > 0 && <div className="acts2">{comments.map(ev)}</div>}
                    {canEdit && (
                      <div className="compose">
                        <textarea
                          aria-label="Add a comment"
                          placeholder="Add a comment"
                          value={comment}
                          onChange={(e) => setComment(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
                              e.preventDefault();
                              void post();
                            }
                          }}
                        />
                        <button disabled={!comment.trim() || posting} onClick={() => void post()}>
                          Comment
                        </button>
                      </div>
                    )}
                  </section>
                </>
              )}
            </div>
            {!stacked && rail}
          </div>
          <div className="announce" role="status">
            {approved}
          </div>
          {toast && (
            <div className="toast" role="status">
              {toast}
            </div>
          )}
        </div>
      </div>
    </RepoBase.Provider>
  );
}
