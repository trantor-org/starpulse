// The `/api/v1` answers as the page holds them. v1 names a task and a milestone by UUID; the page names both by key.
import type { DependencyV1, MachineRowV1, MilestoneV1, TaskListedV1, TaskRelationV1, TaskRowV1 } from ".";
import type { GqlRow, GqlSettled, GqlTask } from "./pageStream";

/** The most a page of a v1 list holds. */
export const PAGE_SIZE = 250;

/** The `filter` that keeps the Tasks that have not ended: neither Done nor archived. `index.html` spells it encoded. */
export const UNFINISHED = "ended=false";

/** The Tasks of `items` in the `done` lane that the list of open ones lacks. */
export const finishedIn = (items: TaskListedV1[], open: ReadonlySet<string>, done: string | null | undefined) =>
  items.filter((t) => !open.has(t.key) && t.state === done);

/** A read's JSON body; undefined when the server refused it. */
export type Ask = <T>(url: string) => Promise<T | undefined>;

export const need = async <T>(ask: Ask, url: string): Promise<T> => {
  const body = await ask<T>(url);
  if (body === undefined) throw new Error(`no answer: ${url}`);
  return body;
};

/** Every record a v1 list answers under `field`, over all its pages, and the stream position its first page was read at. */
export async function listed<T>(ask: Ask, url: string, field: string) {
  type Listed = { nextPageToken: string; position: number } & Record<string, T[]>;
  const first = await need<Listed>(ask, url);
  const items = [...first[field]!];
  for (let token = first.nextPageToken; token;) {
    const page = await need<Listed>(ask, `${url}&pageToken=${encodeURIComponent(token)}`);
    items.push(...page[field]!);
    token = page.nextPageToken;
  }
  return { position: first.position, items };
}

export const RELATIONS_PATH = "/api/v1/taskRelations";

/** Every relation between tasks `filter` keeps, over all its pages, and the stream position of the first. `index.html` spells
 * `UNMET` encoded. */
export const listedRelations = (ask: Ask, filter: string) =>
  listed<TaskRelationV1>(ask, `${RELATIONS_PATH}?pageSize=1000&filter=${encodeURIComponent(filter)}`, "taskRelations");

/** The `filter` that keeps the waits still holding a task back. */
export const UNMET = "done=false";

/** The wait a `WAITS_ON` relation names: an incident's when it has a source. */
export const waitOf = ({ relatedTaskKey, criterion, source, done }: TaskRelationV1): Wait => ({
  kind: source ? "INCIDENT" : "TASK",
  taskKey: relatedTaskKey,
  criterion,
  source,
  done: !!done,
});

/** The waits of each task by key, in the order it lists them, as `relations` name them. */
export function waitsOf(relations: TaskRelationV1[]): Map<string, Wait[]> {
  const waits = new Map<string, Wait[]>();
  for (const relation of relations) {
    if (relation.type !== "WAITS_ON") continue;
    const held = waits.get(relation.taskKey);
    if (held) held.push(waitOf(relation));
    else waits.set(relation.taskKey, [waitOf(relation)]);
  }
  return waits;
}

/** The most rows a page of the v1 rows read holds. */
const ROWS_PAGE = 500;

/** A machine row as `/api/v1` answers it: a task's own rows hold their trails, a machine's none. */
export type RowV1 = MachineRowV1 & Partial<Pick<TaskRowV1, "trail" | "finishedRounds">>;

/** A session's id, which never names a run: the server's own test of one (`title_of`). */
const SESSION = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A v1 row as the page holds one, its id the row's key: tied to that Task unless it is a run of none, and named by the key, or by its machine where the key is a session's id. */
export function rowOfV1({ key, taskId, activeOn, trail, ...row }: RowV1) {
  return {
    ...row,
    id: key,
    task: taskId ? key : null,
    title: SESSION.test(key) ? row.machine : key,
    model: "",
    active: activeOn,
    ...(trail && { trail: trail.map(({ occurredOn, ...step }) => ({ ...step, at: occurredOn })) }),
  };
}

/** Every row the v1 rows read at `path` keeps under `filter`, over all its pages, and its stream position; throws when a page is refused. */
export async function listedRows(ask: Ask, path: string, filter: string) {
  const url = `${path}?pageSize=${ROWS_PAGE}&filter=${encodeURIComponent(filter)}`;
  const { position, items } = await listed<RowV1>(ask, url, "rows");
  return { position, items: items.map(rowOfV1) as GqlRow[] };
}

/** `path` with its `{id}` or `{name}` as `key`. */
export const one = (path: string, key: string) => path.replace(/\{\w+\}/, encodeURIComponent(key));

const EVERY_MILESTONE = `/api/v1/milestones?pageSize=${PAGE_SIZE}`;

/** The milestones that are not closed. `index.html` spells the filter encoded. */
export const MILESTONES_URL = `${EVERY_MILESTONE}&filter=${encodeURIComponent("closed=false")}`;

/** The milestones `names` names by UUID or key, a closed or archived one's too. */
export const milestonesUrl = (names: string[]) =>
  `${EVERY_MILESTONE}&filter=${encodeURIComponent(names.map((name) => `id = "${name}"`).join(" OR "))}`;

/** Each milestone's key by its UUID, which never changes; empty for one no read answered. */
const keys = new Map<string, string>();

export const holdMilestones = (milestones: readonly { id: string; key: string }[]) =>
  milestones.forEach(({ id, key }) => keys.set(id, key));

export const milestoneKey = (id: string | null | undefined) => (id ? (keys.get(id) ?? "") : "");

/** Reads the milestones of `ids` whose key is not held yet; null when every one is. */
export function readMilestoneKeys(ask: Ask, ids: (string | null | undefined)[]): Promise<void> | null {
  const unknown = [...new Set(ids)].filter((id): id is string => !!id && !keys.has(id));
  if (!unknown.length) return null;
  return need<{ milestones: { id: string; key: string }[] }>(ask, milestonesUrl(unknown)).then(({ milestones }) => {
    holdMilestones(milestones);
    for (const id of unknown) if (!keys.has(id)) keys.set(id, "");
  });
}

/** The milestones not closed, read beside the task lists; an unheard refusal fails only a read that names a milestone. */
export function milestoneList(ask: Ask) {
  const read = listed<MilestoneV1>(ask, MILESTONES_URL, "milestones");
  read.catch(() => {});
  return read;
}

/** Holds the key of each milestone `tasks` name, from `list` and else by read, and answers the listed ones. */
export async function milestoneKeys(ask: Ask, tasks: TaskListedV1[], list: ReturnType<typeof milestoneList>) {
  const ids = tasks.map((t) => t.milestoneId);
  // a board whose tasks name no milestone draws without the list, refused or not
  const whole = ids.some(Boolean) ? (await list).items : [];
  holdMilestones(whole);
  await readMilestoneKeys(ask, ids);
  return whole;
}

/** A listed task gone from the Board as the page remembers it, `at` the time it left the drawn lanes. */
export const settledOfV1 = (
  {
    key,
    state,
    title,
    model,
    effort,
    milestoneId,
    labels,
    createdOn,
  }: Pick<TaskListedV1, "key" | "state" | "title" | "model" | "effort" | "milestoneId" | "labels" | "createdOn">,
  at: number | null | undefined,
): GqlSettled => ({
  id: key,
  state,
  at: at ?? null,
  created: createdOn,
  title,
  model,
  effort,
  milestone: milestoneKey(milestoneId),
  labels,
});

/** One link of a Task as its relation names it. */
export type Wait = Pick<DependencyV1, "kind" | "taskKey" | "criterion" | "source" | "done">;

/** A dependency of a listed Task, or one its relation names, which holds no title or lane. */
type Waited = Wait & Partial<DependencyV1>;

/** One dependency as the page holds it:the task waited on by key, with the title and lane v1 carries beside it. */
export const dependencyOfV1 = ({ kind, source, criterion, taskKey, taskTitle, taskState, done }: Waited) => ({
  kind,
  ...(done && { done }),
  source: source ?? null,
  criterion: criterion ?? null,
  task: taskKey ? { key: taskKey } : null,
  title: taskTitle ?? null,
  state: taskState ?? null,
});

/** A listed task as a card draws one, its links from its change or its relations; a list names none. */
export type CardTask = TaskListedV1 & { dependencies?: Waited[] };

/** A listed task as the page's card holds it: the fields it draws and `uuid` for its sessions. */
export function cardOfV1(task: CardTask): GqlTask {
  const { id, key, milestoneId, rel, createdOn, enteredOn, completedOn, archivedOn, dependencies, ...fields } = task;
  const { updatedOn: updated, followsId: _followsId, followsKey: _follows, timeBudget: _budget, ...drawn } = fields;
  const milestone = milestoneKey(milestoneId);
  return {
    ...drawn,
    id: key,
    uuid: id,
    updated,
    created: createdOn,
    entered: enteredOn,
    completeTime: completedOn,
    archiveTime: archivedOn,
    worked: drawn.stateTime,
    milestone: milestone ? { key: milestone } : null,
    dependencies: (dependencies ?? []).map(dependencyOfV1),
    prs: rel.pullRequests,
  } as unknown as GqlTask;
}
