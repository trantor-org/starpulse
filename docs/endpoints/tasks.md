# Tasks endpoints

```text
GET /api/v1/tasks  {tasks, nextPageToken, totalSize, position}: a page of Tasks in key order, `archived=true` ones newest
                   archived first. The query is `view` (`BASIC`, the default, or `FULL`), `pageSize` (default 50; at most
                   250, or 5 in `FULL`), `pageToken` (of the same `filter`) and `filter`; any other parameter is 400.
                   `filter` compares `state`, `assignee`, `sessionId`, `source.producer`, `source.key` and `milestoneId`
                   (UUID or key) with `=` and `!=`, `id`
                   (UUID or key) with those or `:`, `labels` and `q` (text in a key, title or label) with `:`, `pull` with
                   `=`, `archived` and `ended` with `=` or `!=` of `true` or `false`, and `completedOn` and `archivedOn` with
                   `<`, `<=`, `>` or `>=`. `id`, `archived` and the two times choose which Tasks are in reach, so each joins
                   by `OR` only with itself. `id` adds the archived ones. `ended` only narrows: `ended=true` alone keeps the
                   done tasks, and reaches the archived ones with `archived=true`; no task read says whether the task has
                   ended. `machineStateId` takes a machine state's UUID (`uuid` of a state of `GET /api/v1/machines`)
                   with `=` and `!=`: it keeps the tasks whose current state is that one or is nested under it, so a
                   lane's state keeps that lane and a state of a linked machine the tasks in it. A machine no link
                   opens holds no task's place, and no task read carries the place. `assignee` is a session id: it keeps the tasks that session is the stored holder of, and each task
                   another id holds whose newest session link is its own; no session file is read. `assignee=""` keeps the tasks no
                   session holds, and `assignee!=""` the held ones. `sessionId` is a session's UUID and keeps the task that session
                   holds now, with `sessionId=""` and `sessionId!=""` as for `assignee`. With no term that reaches
                   further, the list holds every Task not archived, a done one of any age among them, so a caller that wants
                   the open ones says `ended=false`. `position` is the stream position the page was read at; 503 when the
                   Board's changes are unavailable. `GET /api/v1/taskRelations` answers what the tasks wait on.
                   With `Accept: text/event-stream` and `from=<position>`: a `next` event holding `{position, id, event,
                   card}` for each later change. `id` is the task's UUID, `event` the machine event that moved a Task the
                   same `filter` keeps (`{taskId, machine, event, from, to, at}`), and then `card` is null; else `card` is
                   its `BASIC` view as the change was stored, with `dependencies`, what it waits on (each one's `taskId`,
                   `taskKey`, `taskTitle` and `taskState`), and no `etag`, and null when the `filter` does not keep the Task, so a reader removes it: one it never held is sent too. Under
                   a `machineStateId` filter a move on a linked machine is sent as such a `card` too, with no `event`,
                   since no other change follows it. A change carries the Task, so sending it reads no database. `from` a
                   change's `position` resumes after it. 422 for no usable `from`,
                   410 (reason `REREAD`) when the position is no longer held or a change after it was stored by an older
                   server
GET /api/v1/tasks/{id}
                   One Task by key, alias or UUID, an archived one too, and `view`: `FULL` (default) or `BASIC`. `BASIC` is
                   the card; `FULL` adds the text, criteria, links, `planRevisions`, sessions and incident. What it waits on
                   is read from `/api/v1/taskRelations`, and its time in each lane from its Board history.
                   `assignee` is the holder's session id as its harness names it, and `sessionId` the UUID of that
                   session (`GET /api/v1/sessions/{id}`), which is working, settled or stopped; with no holder they are
                   empty and null. Both are output only, here and in every list, write answer and change.
                   Each criterion, wait, pull request and machine row of a Task has `id`, its row's UUID.
                   `FULL` also adds `risks`, the task's named risks in the order written, each `{name, state, proof, summary, task, words,
                   citation}`: `state` is `OPEN` or `CLEARED`, `task` the one filed for work left undone, `words` what the
                   operator said and `citation` where. A `PATCH` of `changes.risks` replaces the list; an entry names its
                   `name` and `state`, and an item it leaves out is empty; a list naming one risk twice is refused with 422.
                   A policy condition tests the task field `risk_state`: `UNRECORDED` while the list was never written,
                   `NONE` for an empty one, `OPEN` while any entry is, else `CLEARED`. A board rule reads the entries'
                   names as `risk_names`, and those still `OPEN` as `open_risk_names`.
                   A task's `id` is its UUID, beside its `key` and the four parts that spell it, which a client renders as
                   `<keyLabel>-<keyZeros><keyNumber><keySuffix>`: `keyLabel` (`PROJ`), `keyZeros` (the number's leading
                   zeros, usually empty), `keyNumber` (an integer) and `keySuffix` (`.1` for a subtask, else empty). All
                   four are output only, and a create or edit that sends one is refused. A record of `/spend` carries them
                   too; a move, history entry or machine row carries them beside its `key`, each null where it names no
                   task. A link is that record's UUID (`milestoneId`, an
                   incident's `parkedIds`), a link to another task also carries its key (`parkedKeys`), and times end
                   in `On`. It carries an `etag` over the fields a caller can edit, which a comment or a lane move leaves. `rel.pullRequests` is its
                   pull requests and, in `FULL`, `rel.sessions` the harness sessions bound to it, oldest first, each
                   `{id, session, harness, boundOn, replaces, model, effort, reason, offDefault}`: `id` is the session's UUID,
                   `replaces` the UUID of the session it took over from, and `reason` is why it started (`claim` for a
                   dispatch nothing woke; the events that resumed its ended session, as `task.holder_resume` or
                   `incident.ci.<key>`; or the board's cause, `released`, `holder_lost`, `host_boot`, `operator_answer`,
                   `restart`, `usage_limit` or `policy`; null for a session the board drove no start of), and `model` and
                   `effort` the pair it runs on now (`offDefault` as `GET /api/v1/sessions` says it). It carries no comments
                   (`/comments`), moves (`/api/v1/machines/board/transitions?key={id}`), spend or machine rows (their own
                   routes and `/record`); 404 for a task the board does not hold
GET /api/v1/taskRelations
                   {taskRelations, nextPageToken, totalSize, position}: how tasks wait on, follow and were caused by each
                   other, one row for each pair and type, in the task key's order, its followed task first, then its
                   causing task, then its waits as they were added:
                   `{id, type, taskId, taskKey, relatedTaskId, relatedTaskKey, criterion, source, done}`. The first
                   task `WAITS_ON` or `FOLLOWS` the related one, or was `CAUSED_BY` it;
                   "blocks" and "followed by" are the same rows read from the other end. `criterion` is the one a wait
                   names, `source` the source of the incident that parked it, and `done` whether the wait no longer holds
                   the task back, null for `FOLLOWS` and `CAUSED_BY`. A row names its tasks and copies nothing of them, so
                   read titles and lanes from `GET /api/v1/tasks` by `id`; its `id` is the relation's own, and it has no
                   read of its own. A task's card names neither the task it follows nor its cause: a change stream reader
                   rereads a task's relations when its card is sent. `filter` compares `taskId` and
                   `relatedTaskId` (UUID or key) and `done` (`true` or `false`) with `=`; left out, every relation is
                   answered, those of archived tasks too. `taskId = "K" OR relatedTaskId = "K"` answers a task's from
                   both ends. The query is `filter`, `pageSize` (default 50; at most 1000) and `pageToken` (of the same
                   `filter`). `position` is the stream position the page was read at
POST /api/v1/tasks, PATCH /api/v1/tasks/{id}
                   Create and edit a Task, answered with its `BASIC` view: 201 for a create and 200 for an edit, or 202
                   while the task actor still has to act, with the record not yet moved. An edit of a field sends the `etag`
                   it read: without it the edit is a 400 (`NO_ETAG`), a stale one a 409 (`STALE_EDIT`). A wait named
                   alone with no `etag` parks the task on it. An edit moves no task: `moveTo`, `changes.status` and `reason`
                   are a 422 naming `POST /api/v1/machines/board:transition`. A create whose `blocks` or `claim` could not be done names it in `unblocked` or `unheld`. A task filed
                   Ready with an unfinished dependency adds `lane`, the Waiting lane the task actor moves it to, and
                   `waitsOn`, those dependencies; it is dispatched to no session while it is still Ready. `requestId` is
                   the retry key: a send repeated under it answers the first send's answer. `source` is a deduplication key
                   and nothing else, `{producer, key}` or null: `producer` is the program that files the task
                   (`^[a-z][a-z0-9-]*$`), `key` what it files once (`^[a-z0-9][a-z0-9._-]*$`), and no two unfinished
                   Tasks hold the same pair. Where a task came from goes in its description. `[store] source_rules` in
                   the config converts the text sources an older release stored, once, as the store is upgraded
                   ([settings reference](../serving.md#settings-reference)). A create, and `changes` of an edit, take
                   `relations`: `[{type, relatedTaskId}]`, `type` `FOLLOWS` or `CAUSED_BY`, at most one of each, naming
                   the other task by its UUID; for a cause that is a pull request, the task that delivered it, and where
                   no task did, no `CAUSED_BY`: the description names the pull request. An edit replaces each type it
                   names and keeps the rest; `relatedTaskId: null` drops that type, and `[]` drops both. A key, an
                   unknown UUID or the task's own is a 422 (`UNKNOWN_RELATED_TASK` for a UUID no other task has). Waits
                   are written by `dependencies`, not here
POST /api/v1/tasks:judge
                   What the board's rules say of a proposed write, writing nothing: `{allowed, reason, rule, skill,
                   warnings}`, the `reason`, `rule` and `skill` those the write itself is refused with. The body names
                   the `actor` and either a `create` (as `POST /api/v1/tasks` takes it) or an edit or move: `task`, the
                   state before (`id` and `status` at least, `stuck` the task actor's stall mark), `changes` and
                   `comment`. `createdBy` is the writer a create records. An edit by `starpulse/task-actor` is judged
                   as the task actor judges its own before writing, though the write itself never refuses it; its
                   create is judged by no rule. Every fact a rule reads is in the body: `tasks` (the other tasks, `archived` marking an
                   archived one), `pulls` (the written task's pull requests, each with the `results` that count at its
                   head, by name) and `trails` (its machine steps, by machine). No stored task, link or pull request is
                   read, so a fact left out is empty. It judges the board's rules and moves alone: not an `etag`, nor the
                   moves a session may only ask the task actor for
POST /api/v1/tasks:batchCreate, :batchUpdate
                   `{requests, requestId}`, at most 25 requests, answering `{tasks}` (201 and 200, or 202 while the task
                   actor still has to act on any of them), each task's `BASIC` view in order. A create request is the body
                   of `POST /api/v1/tasks` with `dependsOnNew`; an update request is the body of the `PATCH` with `task`.
                   The batch lands whole or not at all: the refusal is the refused request's, and its `metadata.request` is
                   that request's position. Each request of `batchUpdate` is composed from what was committed before the
                   batch, so two that write one task refuse it
DELETE /api/v1/tasks/{id}, POST /api/v1/tasks/{id}:undelete
                   Archive a Task, with an optional `reason` query parameter recorded as its comment, and restore it; both
                   answer the `BASIC` view. Having no body, they name the writer in the `X-StarPulse-Writer` header
                   (`operator` or `<harness>:<session>`), and like every write they say `Content-Type: application/json`.
                   An agent's DELETE of a task that is not Done needs its `reason`, asks the task actor and answers 202; a
                   DELETE with no header and no agent key is the operator's and archives at once
POST /api/v1/tasks/{id}:finishPhase
                   `{phase, outcome}`: end the phase a working task is in with the outcome that phase declares in the
                   phase machine, and answer 202: the next phase of the task's kind is entered. A task not in `phase`,
                   or a phase that pull request events end, is a 409; another outcome is a 422.
POST /api/v1/tasks/{id}:start, :restart
                   Hand the task actor a session start or restart: 202 with the task's `BASIC` view and `etag` once it has
                   the request. `:restart` takes a busy session: the actor keeps that restart, writing nothing, until the
                   session's settle with no background task running, and refuses no turn end of that holder meanwhile. It
                   then posts the checkpoint comment, stops the session and resumes it; a session that ended or did not stop
                   is said on the task, and one that did not resume moves it to Needs attention, or is said on the task in a
                   lane that parks no failed start. A `:start` naming another harness than that of the Task's running
                   session moves the Task to it ("Moving a Task to another harness" in `serving.md`). 409
                   (`SWITCH_REFUSED`, with why) when that session is at work, another running session or no session of the
                   Task holds it, no account's adapter opened the session, or the lane takes no dispatch and no usage
                   limit stopped it
POST /api/v1/tasks/{id}:link, :unlink
                   Link a pull request to the task, or remove the link
POST /api/v1/tasks/{id}:take
                   `{session, harness, account, requestId}`: a session a person opened asks to hold the Task, on its own
                   report of itself, so no harness is asked whether it runs. `session` is a UUID, `harness` one StarPulse
                   names or null, and `account` the harness's account. 200 with the session's row (as
                   `/api/v1/sessions` lists it) once the task actor holds the Task for it. 409 (`TAKE_REFUSED`, in the
                   actor's words) while the Task names another holder, which a session's end clears, or the Task is frozen or
                   outside the lanes a session is dispatched in, or the session has had another task: a session keeps the
                   row of its first one, so a second task needs a new session; 503
                   (`TAKE_UNCONFIRMED`) when the actor does not answer in 10 seconds, and asking again is safe
POST /api/v1/tasks/{id}:switchAccount
                   `{account, requestId}`, both optional: restart a held Task's session on another account, `account`
                   when named, else the one the pick chooses. 200 with the new session's row once it holds the Task; its
                   row's reason is `switch` and it names the session it replaces. 409 (`SWITCH_REFUSED`, with why) when
                   no other account has room, `account` is the one it runs on, the Task is frozen or in a lane that
                   takes no dispatch, no account's adapter opened its session, or
                   the dispatch of the new session does not hold, which closes it; 503 (`SWITCH_UNCONFIRMED`) when the actor does not answer in 60
                   seconds, so read the Task's sessions before asking again.
GET /api/v1/tasks/{id}/comments
                   `{comments, nextPageToken, totalSize}`, oldest first, each `{id, n, at, actor, text}`. It takes `pageSize`
                   (default 50, at most 250), `pageToken` (of the same task and `filter`) and `filter`, which compares
                   `actor` with `=` or `!=`
GET /api/v1/tasks/{id}/checkResults
                   `{checkResults, nextPageToken, totalSize}`: what `run_command` actions naming a `result` recorded for
                   the Task, oldest first, each `{id, taskId, pullRequestId, name, verdict, headSha, current,
                   recordedOn}`, and `details` in the `FULL` view. `verdict` is `PASS`, `FAIL` or `ERROR`. `current`
                   marks the one that counts: the newest of its `name` for its pull request, while `headSha` is that
                   request's head. It takes `pageSize` (default 50, at most 250, or 100 in `FULL`), `pageToken` (of the
                   same task) and `view` (`BASIC`, the default, or `FULL`). Read only
GET /api/v1/tasks/{id}/workspace
                   {id, kind, folder, madeOn, readyOn, removedOn}: the Task's workspace record, a removed one too; 404 for
                   a Task with none, as every Task has under `[workspace]` kind `none`
GET /api/v1/tasks/{id}/record
                   {task, rows, moves, milestone, docs, faults}: what a Task's open draws but its spend, which the open asks
                   of `/spend` beside it: the `FULL` view, `rows`, the Task's row on each machine but the Board, each with its
                   whole `trail` and `finishedRounds`, `moves`, the verdict on each column the Task may move to, `milestone`
                   as `{title, description, specs}` (null for none), `docs` as `{key, title, type}` for each board doc the
                   Task or its milestone's specs name ([] for none) and `faults` as `{reason, startedOn}` for each task
                   actor failure that moved no task, oldest first; 404 for a task the board does not hold
GET /api/v1/spend
                   What each finished Task spent beside its norm: `{spend, nextPageToken, totalSize}`, oldest finish
                   first, a record per finished Task with stored spend, each `{id, taskId, key,
                   keyLabel, keyZeros, keyNumber, keySuffix, title, kind, size, profile, completedOn, sessions, steps, wte, normWte, normRatio, stepsRatio,
                   wtePerStepRatio}`. The totals cover every phase; `profile` is the model and effort that spent the most
                   building `wte` (not its reviewers'), else, with no building spend, the one whose phases sum the most.
                   The norm is the one its kind and size have now: `normWte` and the ratios are null for a Task with no
                   kind or size, or with no norm to weigh it against. `view` is `BASIC` (default), those fields, or
                   `FULL`, which adds `phases` (`{phase, steps, input, output, cacheRead, cacheWrite, wte, compactions,
                   models, backgroundModels, overcounted, phaseNormWte, normProfile, noNormReason, phaseAboveNorm}`). A record's `id` is its stored row's UUID, null for an open Task; a phase has no
                   row of its own. It takes `pageSize` (default 50, at most
                   250, and 50 under `FULL`), `pageToken` (of the same `filter`) and `filter`, which compares `completedOn`
                   and `normRatio`; 501 on a server with no harness telemetry.
                   `filter=taskId=<key or id>` answers one Task instead, open (`completedOn` null) or finished, read as it
                   stands now: a list of one, its figures zero for a Task that spent nothing, or an empty list for a Task
                   the board does not hold. `taskId` takes `=` alone and joins no other comparison, else 400
```

See [Switching accounts](../serving.md#switching-a-task-to-another-account).

# Docs and milestones endpoints

```text
GET /api/v1/docs, /api/v1/milestones
                   `{docs | milestones, nextPageToken, totalSize}`: `view` (`BASIC` by default; a single read's is `FULL`),
                   `pageSize` (default 50; at most 250, or 100 `docs`), `pageToken` and `filter`, which compares a
                   doc's `id` and `type` and a milestone's `id`, `archived` and `closed` with `=` or `!=`. The list keeps the
                   open records, closed milestones included, and reaches archived ones by an `archived` term or by naming
                   them by `id`. A milestone's `closedOn` is when its last open task ended, null while a task in it has
                   not ended or it never had one, and `closed=true` keeps those that have it
GET /api/v1/docs/{id}, /api/v1/milestones/{id}
                   One record, archived or open; 404 for none
POST, PATCH, DELETE, :undelete
                   `POST` creates one and answers 201 with its `BASIC` view; a doc's retry key is `requestId`, and a
                   milestone's create has none. `PATCH` takes `{etag, fields}` (a doc's `title`, `type`, `body` and
                   `folder`; a milestone's `title`, `outcome`, `adrs` and `retro`) and answers 409 for a stale `etag` or an
                   archived record. `DELETE` archives it, keeping a `reason` it sends as the record's `archiveReason` (null
                   for none or a blank one), and `:undelete` clears that and restores it: a doc to the folder it was
                   archived from, a milestone with its specs. They name the writer in `X-StarPulse-Writer`, and a
                   request with no body still says `Content-Type: application/json`
```

# Documents endpoints

A document belongs to one task or one milestone, which its path names by UUID or key; no write changes it, and a
document is not found under another parent. There is no list of every document.

```text
GET, POST /api/v1/tasks/{taskId}/documents, /api/v1/milestones/{milestoneId}/documents
                   `GET` answers `{documents, nextPageToken, totalSize}`: `view` (`BASIC` by default), `pageSize`
                   (default 50; at most 100), `pageToken` (of the same parent and `filter`) and `filter`, which compares
                   `id`, `type` and `archived` with `=` or `!=`; archived documents are left out unless it names
                   `archived` or only `id`. A milestone's spec is `filter=type="SPEC"`. `POST` files one and answers
                   201: `{title, type, folder, body, extension, target}`. `type` is `SPEC`, `POSTMORTEM`, `REFERENCE` or
                   `OTHER`; a task takes neither `SPEC` nor `POSTMORTEM` (400), and a milestone one open `SPEC` (409)
                   unless `one_spec_per_milestone` is false. A `REFERENCE` has no body and a `target` of exactly one of
                   `path`, `url` and `documentId`, the UUID of another document. A `POST` sent again under its retry
                   key within an hour, after a restart too, answers the document it filed; another key files another
GET, PATCH .../documents/{documentId}
                   One document, `view` `FULL` by default. `PATCH` takes `{etag, fields}` (`title`, `body`, `folder`,
                   `target`) and answers 409 for a stale `etag` or an archived document
POST .../documents/{documentId}:archive, :unarchive
                   Archives the document, or restores it to the folder it was archived from, and answers it in `view`.
                   Neither takes a body or a reason, and there is no `DELETE`
```

A write takes its retry key in the `Idempotency-Key` header (1 to 128 characters). Every `/api` write that a
`requestId` replays takes the header too.
