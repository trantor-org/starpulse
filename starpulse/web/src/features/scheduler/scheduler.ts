// The Admin view's Scheduler card: the global switch, the harness it starts on, and what the admission loop sees, read from the GraphQL
// `scheduler` query, then followed on the scheduler subscription from the position it answers. A change is a PUT of /api/admin.
// Off stops admission only: sessions already running keep running, and the card says how many.
import { apiFetch } from "../../api/apiFetch";
import { follow } from "../../api/subscribe";
import type { Admin } from "../../api";

export const ROUTE = "/api/admin";
export const HARNESSES_ROUTE = "/api/harnesses";

/** One capacity dimension as the card draws it: what is in use against the limit admission holds it under. `detail` is the meter's tooltip. */
export interface Dimension {
  name: string;
  label: string;
  used: number;
  limit: number;
  unit: string;
  detail: string;
}
/** A session scheduler started and that is still running its task. */
export interface InFlight {
  task: string;
  title: string;
  model: string;
  started: number;
  url: string;
}
/** The task the loop would admit next, and whether it fits now or which dimension it waits on. */
export interface NextPick {
  task: string;
  title: string;
  verdict: "starting" | "waits";
  reason: string;
}
/** A gate holding admission back: a dimension the top task overfits, or `start-limit` while the session-start service's limit is full (`count` refusals). */
export interface Block {
  name: string;
  use: number;
  limit: number;
  count: number | null;
}
/** A harness `GET /api/harnesses` names for the Admission Segments picker. */
export interface HarnessOption {
  name: string;
  label: string;
  /** False when the harness cannot open a session; `reason` is the disabled tooltip. */
  sessions: boolean;
  reason: string;
}
/** A harness whose admission is paused until `until` after a usage or credit limit. */
export interface Pause {
  harness: string;
  until: number;
  reason: string;
}
/** One harness's in-flight count against its own session cap. */
export interface HarnessSessions {
  use: number;
  limit: number;
}
/** The selected harness's session cap and where it comes from: `admin` is an operator's override, `starpulse.toml` the configured cap it overrides. */
export interface SessionCap {
  harness: string;
  limit: number;
  source: "admin" | "starpulse.toml";
  configLimit: number;
}
/** The cpu or memory limit in percent and where it comes from: `admin` is an operator's override, `starpulse.toml` the configured limit it overrides. */
export interface CapacityLimit {
  limit: number;
  source: "admin" | "starpulse.toml";
  configLimit: number;
}
export type CapacityName = "cpu" | "memory";
export type CapacityLimits = Record<CapacityName, CapacityLimit>;
export interface SchedulerState {
  on: boolean;
  /** The harness the loop starts sessions on; defaults to claude. */
  harness: string;
  /** True when Claude sessions may start on an account at its usage cap; false by default. */
  fullAccounts: boolean;
  sampledAt: number | null;
  dimensions: Dimension[];
  /** The sessions scheduler started, null while the server does not list them (the Sessions meter's count still reads). */
  inFlight: InFlight[] | null;
  /** The pick the loop would admit next, null when the server names none. */
  next: NextPick | null;
  /** Every gate holding admission back now with its use and limit; empty when none does or the server does not serve it. */
  blockedBy: Block[];
  /** Harnesses whose admission is paused until `until`; empty when none are. */
  pauses: Pause[];
  /** Each harness's in-flight count against its session cap; empty when the server serves none. */
  sessionsByHarness: Record<string, HarnessSessions>;
  /** The selected harness's session cap and its source, null when the server does not serve it. */
  sessionCap: SessionCap | null;
  /** The cpu and memory limits and their source, null when the server does not serve them. */
  capacityLimits: CapacityLimits | null;
}

export type Phase = { kind: "idle" } | { kind: "saving" } | { kind: "refused"; reason: string };
export interface SchedulerView {
  /** What the server last answered; null until it has, or while it cannot be read. */
  current: SchedulerState | null;
  phase: Phase;
  /** Why the status could not be read, empty when it could. */
  unavailable: string;
  /** The harnesses the Admission Segments offer; empty until `GET /api/harnesses` answers. */
  harnesses: HarnessOption[];
}

/** A dimension's meter state: quiet under 80% of its limit, near from there to the limit, over past it. */
export const level = (d: Dimension): "ok" | "near" | "over" => (d.used > d.limit ? "over" : d.used >= 0.8 * d.limit ? "near" : "ok");

type DimensionName = "cpu" | "memory" | "sessions" | "review";

const LABELS: Record<DimensionName, { label: string; unit: string; detail: (used: number, limit: number) => string }> = {
  cpu: { label: "CPU", unit: "%", detail: (_used, limit) => `Host CPU in use. Admission holds it under ${limit}%.` },
  memory: { label: "RAM", unit: "%", detail: (_used, limit) => `Host memory in use. Admission holds it under ${limit}%.` },
  sessions: { label: "Sessions", unit: "", detail: () => "Autopilot sessions running. Click for the list." },
  review: { label: "Review", unit: " pts", detail: (used, limit) => `Points waiting in Review: ${used}. Admission stops at ${limit} so review keeps up.` },
};

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown, fallback: string) => (typeof v === "string" ? v : fallback);

function dimension(raw: unknown): Dimension | null {
  if (!isRecord(raw) || typeof raw.name !== "string" || typeof raw.use !== "number" || typeof raw.limit !== "number") return null;
  const known = (LABELS as Record<string, (typeof LABELS)[DimensionName] | undefined>)[raw.name];
  return {
    name: raw.name,
    label: known?.label ?? raw.name,
    used: raw.use,
    limit: raw.limit,
    unit: known?.unit ?? "",
    detail: known?.detail(raw.use, raw.limit) ?? "",
  };
}

function session(raw: unknown): InFlight | null {
  if (!isRecord(raw) || typeof raw.task !== "string") return null;
  return {
    task: raw.task,
    title: str(raw.title, raw.task),
    model: str(raw.model, ""),
    started: typeof raw.started === "number" ? raw.started : 0,
    url: str(raw.url, ""),
  };
}

function pick(raw: unknown): NextPick | null {
  if (!isRecord(raw) || typeof raw.task !== "string") return null;
  return {
    task: raw.task,
    title: str(raw.title, raw.task),
    verdict: raw.verdict === "starting" ? "starting" : "waits",
    reason: str(raw.reason, ""),
  };
}

function block(raw: unknown): Block | null {
  if (!isRecord(raw) || typeof raw.name !== "string" || typeof raw.use !== "number" || typeof raw.limit !== "number") return null;
  return { name: raw.name, use: raw.use, limit: raw.limit, count: typeof raw.count === "number" ? raw.count : null };
}

function pause(raw: unknown): Pause | null {
  if (!isRecord(raw) || typeof raw.harness !== "string" || typeof raw.until !== "number") return null;
  return { harness: raw.harness, until: raw.until, reason: str(raw.reason, "usage limit") };
}

function sessionsByHarness(raw: unknown): Record<string, HarnessSessions> | null {
  if (raw === undefined) return {};
  if (!isRecord(raw)) return null;
  const out: Record<string, HarnessSessions> = {};
  for (const [name, row] of Object.entries(raw)) {
    if (!isRecord(row) || typeof row.use !== "number" || typeof row.limit !== "number") return null;
    out[name] = { use: row.use, limit: row.limit };
  }
  return out;
}

function sessionCap(raw: unknown): SessionCap | null | undefined {
  if (raw === undefined || raw === null) return null;
  if (!isRecord(raw) || typeof raw.harness !== "string" || typeof raw.limit !== "number" || typeof raw.configLimit !== "number") return undefined;
  if (raw.source !== "admin" && raw.source !== "starpulse.toml") return undefined;
  return { harness: raw.harness, limit: raw.limit, source: raw.source, configLimit: raw.configLimit };
}

function capacityLimit(raw: unknown): CapacityLimit | undefined {
  if (!isRecord(raw) || typeof raw.limit !== "number" || typeof raw.configLimit !== "number") return undefined;
  if (raw.source !== "admin" && raw.source !== "starpulse.toml") return undefined;
  return { limit: raw.limit, source: raw.source, configLimit: raw.configLimit };
}

function capacityLimits(raw: unknown): CapacityLimits | null | undefined {
  if (raw === undefined || raw === null) return null;
  if (!isRecord(raw)) return undefined;
  const cpu = capacityLimit(raw.cpu), memory = capacityLimit(raw.memory);
  return cpu && memory ? { cpu, memory } : undefined;
}

function harnessOptions(body: unknown): HarnessOption[] {
  if (!isRecord(body) || !Array.isArray(body.harnesses)) return [];
  return body.harnesses.flatMap((raw) => {
    if (!isRecord(raw) || typeof raw.name !== "string") return [];
    return [{
      name: raw.name,
      label: str(raw.label, raw.name),
      sessions: raw.sessions !== false,
      reason: str(raw.reason, ""),
    }];
  });
}

/** The card's state from an answer, or null when the answer is not a scheduler status. `inFlight`, `next`, `pauses`, `sessionsByHarness`, `sessionCap` and `capacityLimits` are additive: absent is fine, present must hold. */
function parse(body: unknown): SchedulerState | null {
  const status = body as { enabled?: unknown; harness?: unknown; fullAccounts?: unknown; sampledAt?: number | null; dimensions?: unknown; inFlight?: unknown; next?: unknown; blockedBy?: unknown; pauses?: unknown; sessionsByHarness?: unknown; sessionCap?: unknown; capacityLimits?: unknown };
  if (!isRecord(body) || typeof status.enabled !== "boolean" || !Array.isArray(status.dimensions)) return null;
  const dimensions = status.dimensions.map(dimension);
  if (dimensions.some((d) => d === null)) return null;
  let inFlight: InFlight[] | null = null;
  if (status.inFlight !== undefined) {
    if (!Array.isArray(status.inFlight)) return null;
    const sessions = status.inFlight.map(session);
    if (sessions.some((s) => s === null)) return null;
    inFlight = sessions as InFlight[];
  }
  let next: NextPick | null = null;
  if (status.next !== undefined && status.next !== null) {
    next = pick(status.next);
    if (!next) return null;
  }
  let blockedBy: Block[] = [];
  if (status.blockedBy !== undefined) {
    if (!Array.isArray(status.blockedBy)) return null;
    const rows = status.blockedBy.map(block);
    if (rows.some((b) => b === null)) return null;
    blockedBy = rows as Block[];
  }
  let pauses: Pause[] = [];
  if (status.pauses !== undefined) {
    if (!Array.isArray(status.pauses)) return null;
    const rows = status.pauses.map(pause);
    if (rows.some((p) => p === null)) return null;
    pauses = rows as Pause[];
  }
  const byHarness = sessionsByHarness(status.sessionsByHarness);
  if (byHarness === null) return null;
  const cap = sessionCap(status.sessionCap);
  if (cap === undefined) return null;
  const limits = capacityLimits(status.capacityLimits);
  if (limits === undefined) return null;
  const harness = typeof status.harness === "string" && status.harness ? status.harness : "claude-code";
  return {
    on: status.enabled,
    harness,
    fullAccounts: status.fullAccounts === true,
    sampledAt: status.sampledAt ?? null,
    dimensions: dimensions as Dimension[],
    inFlight,
    next,
    blockedBy,
    pauses,
    sessionsByHarness: byHarness,
    sessionCap: cap,
    capacityLimits: limits,
  };
}

const FIELDS = `enabled harness fullAccounts sampledAt
  dimensions { name use limit }
  inFlight { task title model started url }
  next { task title verdict reason }
  blockedBy { name use limit count }
  pauses { harness until reason }
  sessionsByHarness { harness use limit }
  sessionCap { harness limit source configLimit }
  capacityLimits { cpu { limit source configLimit } memory { limit source configLimit } }`;
const READ = `query { scheduler { position status { ${FIELDS} } } }`;
const SUBSCRIPTION = `subscription ($from: Int!) { scheduler(from: $from) { ${FIELDS} } }`;

type Answer = { ok: true; state: SchedulerState; position: number } | { ok: false; reason: string };

/** The status and the position it was read at, from the `scheduler` query. */
async function read(fetcher: typeof apiFetch): Promise<Answer> {
  let response: Response;
  try {
    response = await fetcher("/graphql", { method: "POST", body: JSON.stringify({ query: READ }) });
  } catch {
    return { ok: false, reason: "the server did not answer" };
  }
  const body: unknown = await response.json().catch(() => null);
  const errors = isRecord(body) && Array.isArray(body.errors) ? body.errors : [];
  const error = errors.map((e) => (isRecord(e) && typeof e.message === "string" ? e.message : "")).find(Boolean);
  if (!response.ok || error) return { ok: false, reason: error || `the server answered ${response.status}` };
  const answered = isRecord(body) && isRecord(body.data) ? body.data.scheduler : null;
  const state = isRecord(answered) && isRecord(answered.status) ? parse(fromChange(answered.status)) : null;
  return state && isRecord(answered) && typeof answered.position === "number"
    ? { ok: true, state, position: answered.position }
    : { ok: false, reason: "the server's answer is not a scheduler status" };
}

/** How long the card waits before reading again after the server closed the stream. */
const RETRY_MS = 3000;

/** A `scheduler` status or `scheduler` change in the shape `parse` reads: GraphQL has no maps, so `sessionsByHarness` is a list, and a list a server may omit is null. */
function fromChange(change: Record<string, unknown>): Record<string, unknown> {
  const rows = change.sessionsByHarness as { harness: string; use: number; limit: number }[] | null;
  return {
    ...change,
    inFlight: change.inFlight ?? undefined,
    blockedBy: change.blockedBy ?? undefined,
    pauses: change.pauses ?? undefined,
    sessionsByHarness: rows ? Object.fromEntries(rows.map(({ harness, ...use }) => [harness, use])) : undefined,
  };
}

export class SchedulerStore {
  private view: SchedulerView = { current: null, phase: { kind: "idle" }, unavailable: "", harnesses: [] };
  private listeners = new Set<() => void>();
  private following: { close(): void } | undefined;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private reads = 0;
  constructor(private fetcher: typeof apiFetch = apiFetch) {}

  /** Stop following the subscription and cancel a pending read; `load` starts it again. */
  dispose(): void {
    this.reads++;
    clearTimeout(this.retry);
    this.following?.close();
    this.following = undefined;
  }

  get = () => this.view;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  private set(patch: Partial<SchedulerView>) {
    this.view = { ...this.view, ...patch };
    for (const fn of this.listeners) fn();
  }

  /** Apply a status change from the subscription; a shape the store refuses leaves the last reading. */
  private accept(body: unknown): void {
    const state = parse(body);
    if (state) this.set({ current: state, unavailable: "" });
  }

  /** Read the status and harnesses, then follow the status from the position the read answered; a status that cannot be read leaves the last reading on the card, and a card that has one reads again. */
  async load(): Promise<void> {
    this.dispose();
    const mine = this.reads;
    const [answer, harnesses] = await Promise.all([
      read(this.fetcher),
      this.fetcher(HARNESSES_ROUTE).then((r) => r.json()).then(harnessOptions).catch(() => [] as HarnessOption[]),
    ]);
    if (mine !== this.reads) return;
    const again = (wait: number) => { this.retry = setTimeout(() => void this.load(), wait); };
    if (!answer.ok) {
      this.set({ unavailable: answer.reason, harnesses });
      if (this.view.current) again(RETRY_MS);
      return;
    }
    this.set({ current: answer.state, unavailable: "", harnesses });
    this.following = follow<Record<string, unknown>>(
      SUBSCRIPTION,
      "scheduler",
      answer.position,
      { change: (change) => this.accept(fromChange(change)), end: (why) => again(why === "reread" ? 0 : RETRY_MS) },
      this.fetcher,
    );
  }

  /** Ask the server to admit tasks or stop admitting; a refusal leaves the switch as it was and names why. */
  setOn(on: boolean): Promise<void> {
    return this.put({ autopilot: on });
  }

  /** Ask the server to start sessions on another harness; a refusal leaves the pick as it was and names why. */
  setHarness(harness: string): Promise<void> {
    return this.put({ harness: harness as Admin["harness"] }); // the server refuses a name outside the harness enum
  }

  /** Let Claude sessions start on an account at its usage cap, or stop; a refusal keeps the setting and names why. */
  setFullAccounts(fullAccounts: boolean): Promise<void> {
    return this.put({ fullAccounts });
  }

  /** Override the selected harness's session cap, or clear the override with null so `starpulse.toml` sets it; a refusal keeps the cap and names why. */
  setSessionCap(sessionCap: number | null): Promise<void> {
    return this.put({ sessionCap });
  }

  /** Override the cpu or memory limit in percent, or clear the override with null so `starpulse.toml` sets it; a refusal keeps the limit and names why. */
  setLimit(name: CapacityName, limit: number | null): Promise<void> {
    return this.put(name === "cpu" ? { cpuLimit: limit } : { memoryLimit: limit });
  }

  private async put(change: Partial<Admin>): Promise<void> {
    if (this.view.phase.kind === "saving") return;
    this.set({ phase: { kind: "saving" } });
    let response: Response;
    try {
      response = await this.fetcher(ROUTE, { method: "PUT", body: JSON.stringify(change) });
    } catch {
      return this.set({ phase: { kind: "refused", reason: "the change did not reach the server" } });
    }
    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      const error = isRecord(body) && typeof body.error === "string" ? body.error : "";
      return this.set({ phase: { kind: "refused", reason: error || `the server answered ${response.status}` } });
    }
    this.set({ phase: { kind: "idle" } });  // the `scheduler` subscription carries the change to the card
  }

  dismiss() {
    this.set({ phase: { kind: "idle" } });
  }
}
