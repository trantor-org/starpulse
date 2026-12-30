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

/** A Detail, written as the page holds it, as `GET /api/v1/tasks/{id}` answers it, less its links, which no page reads there. */
export function v1Detail(detail: Fixture) {
  const { milestone, archiveTime, rel, ...kept } = detail;
  const held = rel?.incident;
  return {
    ...kept,
    milestoneId: milestone ?? null,
    archivedOn: archiveTime ?? null,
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

/** Rows as a page holds them, as `GET /api/v1/machines/{name}/history` answers them newest first: with `whole` an entry for each
 * step of a row's trail, else only where each is now. A Task's key says it is one. */
export function v1History(rows: Fixture[], whole = false, position = 7) {
  const entry = (row: Fixture, step: Fixture, from: string | null, latest: boolean) => ({
    machine: row.machine,
    key: row.id,
    taskId: /^[A-Z]+-\d+$/.test(row.id) ? "0190-uuid" : null,
    from,
    to: step.state,
    event: step.event ?? "MOVED",
    by: null,
    occurredOn: step.at,
    latest,
    final: false,
  });
  const history = rows.flatMap((row) => {
    const trail: Fixture[] = row.trail?.length ? row.trail : [{ state: row.state, at: row.active }];
    const all = trail.map((step, i) =>
      entry(row, step, i ? trail[i - 1]!.state : (row.from ?? null), i === trail.length - 1),
    );
    return whole ? all : all.slice(-1);
  });
  history.sort((a, b) => b.occurredOn - a.occurredOn);
  return { position, history, nextPageToken: "", totalSize: history.length };
}
