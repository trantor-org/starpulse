// The tests' compact task fixtures as `/api/v1` answers them. A fixture names a task and a milestone by key, so each is
// its own UUID here.

// oxlint-disable-next-line typescript/no-explicit-any -- a fixture holds whichever fields its test names
type Fixture = Record<string, any>;

export const v1Dependency = (d: Fixture) => ({
  kind: d.kind,
  source: d.source ?? null,
  criterion: d.criterion ?? null,
  taskId: d.task?.key ?? null,
  taskKey: d.task?.key ?? null,
  taskTitle: d.title ?? null,
  taskState: d.state ?? null,
  done: d.done ?? false,
});

/** A Summary as the change stream's `card` holds it. */
export function v1Card(summary: Fixture) {
  const { milestone, rel, prs, created, entered, updatedAt, completeTime, archiveTime, follows, ...kept } = summary;
  const named = typeof milestone === "string" ? milestone : (milestone?.key ?? null);
  return {
    ...kept,
    id: summary.id,
    key: summary.id,
    milestoneId: named,
    followsId: follows ?? null,
    followsKey: follows ?? null,
    createdOn: created,
    enteredOn: entered,
    updatedOn: updatedAt,
    completedOn: completeTime ?? null,
    archivedOn: archiveTime ?? null,
    dependencies: (summary.dependencies ?? []).map(v1Dependency),
    rel: { pullRequests: rel?.pull_requests ?? prs ?? [] },
  };
}

/** A page of the task list, which names no task's links. */
export const v1Tasks = (position: number, items: Fixture[]) => ({
  position,
  tasks: items.map((item) => ({ ...v1Card(item), dependencies: undefined })),
  nextPageToken: "",
  totalSize: items.length,
});

/** The milestone list holding each of `keys`. */
export const v1Milestones = (keys: (string | null | undefined)[], counts: Record<string, Fixture> = {}) => {
  const milestones = [...new Set(keys)].flatMap((key) => (key ? [{ id: key, key, ...counts[key] }] : []));
  return { milestones, nextPageToken: "", totalSize: milestones.length };
};

/** A Detail, written as the page holds it, as `GET /api/v1/tasks/{id}` answers it. */
export function v1Detail(detail: Fixture) {
  const { milestone, follows, dependencies, archiveTime, rel, ...kept } = detail;
  const held = rel?.incident;
  return {
    ...kept,
    milestoneId: milestone ?? null,
    followsId: follows ?? null,
    followsKey: follows ?? null,
    archivedOn: archiveTime ?? null,
    dependencies: (dependencies ?? []).map(v1Dependency),
    rel: {
      incident: held
        ? { ...held, openedOn: held.openedAt, parkedKeys: (held.parked ?? []).map((p: Fixture) => p.key) }
        : null,
    },
  };
}

export const v1Session = ({ task, lastTurnAt, ...session }: Fixture) => ({
  ...session,
  taskId: task?.key ?? null,
  lastTurnOn: lastTurnAt ?? null,
});

export const v1Change = ({ card, event, ...change }: Fixture) => ({
  ...change,
  card: card ? v1Card(card) : null,
  event: event ? { ...event, taskId: change.id } : null,
});

/** The unmet relations of the Summaries `tasks`, read off each one's own links as `GET /api/v1/taskRelations` answers them. */
export const v1Relations = (position: number, tasks: Fixture[]) => {
  const taskRelations = tasks.map(v1Card).flatMap((t) =>
    t.dependencies
      .filter((d: Fixture) => !d.done)
      .map((d: Fixture) => ({
        type: "WAITS_ON",
        taskId: t.id,
        taskKey: t.key,
        relatedTaskId: d.taskId,
        relatedTaskKey: d.taskKey,
        criterion: d.criterion,
        source: d.source,
        done: false,
      })),
  );
  return { position, taskRelations, nextPageToken: "", totalSize: taskRelations.length };
};
