# Tasks endpoints

```text
GET /api/tasks     {items, next, position}: a page of Tasks in the fixed Summary shape (identity, state, Card fields and `rel.pull_requests`; no
                   record, history or other context's data), in id order, and with `archived=true` newest first. The query names what every row must
                   hold: `ids` and `state` (comma-separated), `label`, `milestone`, `assignee`, `source`, `q` (id, title or label,
                   case aside), `pull` (`owner/name#N`), and `archived`; `completeTime` and `archiveTime` (ISO 8601 with an offset), the Tasks completed or
                   archived at or after it, however long ago the Board stopped drawing them; `limit` (50 by default, at most
                   250) and `cursor`, a page's `next`, walk it. Each row carries `stateTime` (`{seconds, stays}`, the closed stays
                   in its lane), `completeTime`, `archiveTime` and, on each dependency, `done`. `limit=0` answers only `{total}`. Any other parameter is 422. With no `archived` the list, and so its
                   total, holds the open Tasks and the Done ones changed in the last 24 hours, plus archived ones that
                   `ids` or `completeTime` names: an older Done Task is otherwise left out. `position` is the stream position
                   the page was read at; 503 when the Board's changes are unavailable. With `Accept: text/event-stream` and
                   `from=<position>`: a `next` event holding `{position, id, event, card}` for each later change to a Task the
                   filters keep. `event` is the machine event that moved it (`{task, machine, event, from, to, at}`), and then
                   `card` is null; else `card` is the Task's Summary as it stands, a Board lane move included, and null when the
                   Task left the list (archived). `from` a change's `position` resumes after it. `limit` and `cursor` are not
                   read. A Task an edit takes out of a filter is sent nothing, so a filtered reader keeps its old card until it
                   reads again; an archived one is sent to every stream whose filters other than `state` and `pull` held it. 422 for no usable
                   `from`; 410 `{error, code: "REREAD"}` when the position is no longer held
GET /api/tasks/{id} a Task's Detail by key, alias or UUID, an archived one too: its Summary row (without `criteria`, numbered below) plus
                   `phase`, `substate`, `skill`, `kind`, `impact`, `urgency`, `finishedDependencies`, `waitingForRoom`, `worked`,
                   `sessionActivity`, the fields the
                   Task owns (`description`, `notes`, `plan`, `finalSummary`, `comments` as `{n, at, actor, text}`, `references`,
                   `documentation`, `modifiedFiles`, `adrNeeded`, `duplicateSearch`, `duplicateResolution`, `causedBy`, `dependencyNeeds`, `seed` (the red run that reopened it, read only; null for none), `criteria` and `definitionOfDone` numbered), `model` and `effort` as the Task itself names
                   them (null for none, where a list row draws the board's default profile, so an edit diffs against the Detail),
                   `planRevisions`, `stateTimes` (by lane), `rel.incident`
                   (the scope of the incident it owns, else null), `rel.pull_requests` in full (each Summary card plus `headSha`, `headBranch`, `mergeCommit` and `mergedAt`) and `rel.sessions`, the
                   harness sessions bound to it, oldest first, each `{session, harness, boundAt, replaces, model, effort, reason}`, `reason` being why
                   it started (`claim` for a dispatch nothing woke; the events that resumed its ended session, as `task.holder_resume` or
                   `incident.ci.<key>`; or the board's cause, `released`, `holder_lost`, `host_boot`, `operator_answer`, `restart`,
                   `usage_limit` or `policy`; null for a session the board drove no start of), `model` and `effort` being the pair that did most of its main-thread work (null before its telemetry named one), `replaces` being a UUID or
                   a claude.ai session link, else null. No `record` (each stored field is served once, an edit's `base` names it as the Detail does), no moves, spend, lane path or machine rows (their own routes), no Event history or machine path; 404 for a task the board does not
                   hold. No read answers Details in bulk
GET /api/tasks/{id}/rows   {position, items}: the Task's row on the Board (machine `board`, a step per lane change, the first
                   `by` the Task's creator) and on each machine, each with its whole `trail` (steps name `by`, the actor, where
                   one was kept) and `finishedRounds`
GET /api/tasks/{id}/moves  {items}: the verdict on each column the Task may move to, judged now. Rules that ask about a
                   pull request, another task, a link or the model and effort matrix are not checked, so `allowed: true` does not
                   promise the write passes
GET /api/tasks/{id}/spend  {items}: the Task's tokens by phase with peer norms; 501 on a server with no harness telemetry
GET /api/tasks/{id}/record {task, rows, moves, spend, milestone, docs}: what a Task's open draws, read at once: the Detail, the
                   rows' `items` without the Board row, the moves' `items`, the spend's `items` (null where that read would
                   refuse), `milestone` as `{title, description, specs}` (null for none) and `docs` as `{key, title, type}` for
                   each board doc the Task or its milestone's specs name ([] for none); 404 for a task the board does not hold
```
