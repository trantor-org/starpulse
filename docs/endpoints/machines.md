# Machines endpoints

```text
GET /api/v1/machines
                   `{machines, nextPageToken, totalSize}`: the machines by name, the store's active ones and the ones the
                   server serves that the store holds none of (`ci`, the session table, the task actor's failures), each of
                   those read from its machine document. It takes `view` (`BASIC`, the default), `pageSize` (default 50; at
                   most 250, or 25 in `FULL`), `pageToken` and `filter`, which compares `name` with `=` or `!=` and reaches
                   retired machines by an `archived` term or by naming them. `type` is `machine`, `phase machine` or
                   `sub-machine`; `parents` the links that run it, each `{machine, state, exits, routes, when, skill}`
GET /api/v1/machines/{name}/history
                   `{position, history, nextPageToken, totalSize}`: what happened in a machine, the Board included, newest
                   first, one entry an event: `{machine, key, taskId, from, to, event, by, occurredOn, latest, final}`. A
                   `name` of `-` reads every machine the server serves (AIP-159). `key` is the task's key, or the thing's own
                   id where there is no task (`taskId` null). `from` is null when no earlier state is kept, `to` when the
                   event recorded none, and `by` when no sender was; `latest` marks a thing's newest entry in its machine,
                   `final` a `to` that ends it. It takes `pageSize` (default 50, at most 500, or 100 on `-` with
                   no `taskId`, `key` or `open`), `pageToken` and `filter`:
                   `taskId =` a task's UUID or key, `key =`, `state =` (the `to`), `event =`, `occurredOn` (joined by `AND` alone),
                   `final = true`, `latest = true` and `open = true`, which keeps open tasks'; `OR` joins a field only with itself.
                   An event of no task keeps only its newest entry, save on the machines whose runs keep a trail, and an
                   agent session or a pull request's checks have one entry, where it is now, with no `by`. `totalSize` is an estimate for `latest = true` with
                   nothing beside it but `final = true` or `occurredOn`, across every machine: it counts the things that
                   are somewhere now, and a few keep no entry. With `final = true` it can read a few percent high, and more
                   over events recorded before StarPulse stored an event's state. A machine the server does not serve
                   is 404
GET /api/v1/machineStateCounts
                   `{position, counts, nextPageToken, totalSize}`, each count a `{machine, state, count, runs}`: how many
                   things are in each state of each machine but the Board, `runs` those that are no task's. It takes
                   `pageSize` (at most 500) and `pageToken`
GET /api/v1/machines/{name}/rows
                   Deprecated: read `history` with `latest = true`.
                   `{position, rows, nextPageToken, totalSize}`: the rows a machine other than the Board holds, none with a
                   trail. A `name` of `-` reads every such machine's rows in one answer (AIP-159), one machine after
                   another. It takes `pageSize` (default 50, at most 500), `pageToken` and `filter`: `taskId =` a task's
                   UUID or key, `machine =` a machine's name (each joined by `OR` with its own field alone) and
                   `open = true`, which keeps the rows of tasks neither archived nor done. A machine the server does not
                   serve, or a task it does not hold, is 404
POST /api/v1/machines/{name}:transition
                   `{key, event, to, comment}`: send a task (its key, an alias or its UUID) or a run (its own id) one event
                   of the machine. The machine's definition says where the event leads and who may send it, and
                   `X-StarPulse-Writer` names the caller: `operator`, or a session, which is the actor `agent`. `to` is
                   needed on the Board when the event leads to several states. `comment` says why and is kept as a
                   comment on the task. The operator's wakes the session that runs the task, unless the task is in a
                   lane that closes its session: that one, like one that ended, reads it when it resumes. On the Board
                   the task's `moved` event is that wake, sent once the move and its comment are written. A session's
                   move the task actor makes needs a `comment`. The answer is the move, `{machine, key, taskId, from, to,
                   event, by, occurredOn, latest, final, warnings}`: 200 once it is made, 202 with `occurredOn` null
                   while the task actor has to make it. A Board move is judged as the same edit of the task's `status` or
                   `moveTo` is, and refused in the same words. The phase machine takes only the event `:finishPhase`
                   would record. Refused: 404 for an unknown machine or thing, 422 (`UNKNOWN_EVENT`, `SEVERAL_TARGETS`)
                   for an event the machine does not declare or one whose target is not settled, 422 too for a `comment`
                   on a run no task holds or a session's move that needs one and has none, 409
                   (`NO_SUCH_TRANSITION`) for one it does not take from here, 403 (`NOT_A_WRITER`)
                   for an actor it does not name, 502 (`TRANSITION_NOT_APPENDED`) when the event log refused it. A
                   transition whose `if` asks for a fact about the event is never taken: the call states none
GET /api/v1/machines/{name}/transitions
                   `{transitions, nextPageToken, totalSize}`: each event the thing `key` names may be sent from the state it
                   is in, as `{event, to, allowed, sendable, writers, reason, skill, warnings}`. `sendable` false says the
                   machine leaves the event to its `writers` (empty: anyone), so no change to the thing allows it. It takes `pageSize` (default 50, at most 500)
                   and `pageToken`, which holds only while the thing stays in that state. Each is judged for the caller `X-StarPulse-Writer` names. `warnings` are the
                   rules (`{reason, skill}`) the move breaks though the caller may still make it. Rules that ask about a
                   pull request, another task, a link or the model and effort matrix are not checked, so `allowed: true`
                   does not promise the move is made. An unknown machine or thing is 404
GET /api/v1/machineRowCounts
                   Deprecated: read `machineStateCounts`.
                   `{position, counts, nextPageToken, totalSize}`, each count a `{machine, state, count, runs}` of the rows
                   `machines/-/rows` holds, `runs` those of no Task. It takes `pageSize` (at most 500) and `pageToken`
GET /api/v1/machines/{name}
                   One machine's definition in the structured shape the writes take: `{name, type, skill, source, states,
                   transitions, writers, launches, parents, children, layout, next}`, each state, event row, writer and
                   launch a row with its `id`, `event` or `name`, and `parents` and `children` the links both ways. `skill`
                   is the one its first parent link runs it with (empty when none names one). `starMap` and `unstepped`, each
                   absent when the machine declares none, and `stateOnly`, true only on a machine that keeps no
                   history (`harness`, `pr-checks`), are read only. `etag` is the store's active
                   version. `geometry` is deprecated and on no list: read `machines/{name}/drawing`. An unknown name is 404
GET /api/v1/machines/{name}/drawing
                   Where the page places the machine: `{steps, levels, review, skills}`. `steps` is the machine drawn alone, a sun
                   for each state; `levels` is on the Board's and the phase machine's alone, `review` on the Board's and `skills`
                   on the phase machine's. `{}` for a machine the Board does not draw. A
                   retired machine is answered too. An unknown name is 404
POST /api/v1/machines, PATCH /api/v1/machines/{name}
                   Write a machine in that same shape: `POST` creates it (201; 409 when the name is taken), `PATCH` writes a
                   new version over what it names, with the `etag` read (200; 409 for a missing or stale one or a stranded
                   live task, 404 for an unknown name). A definition the machine file schema refuses, or a parent link its parent does
                   not hold, is 422
DELETE /api/v1/machines/{name}, POST /api/v1/machines/{name}:undelete
                   Archive a machine, keeping every version (404 with no active version; 409 for the Board's machine or one an
                   active machine lists as a submachine), and make its last version active again. A `reason` the `DELETE`
                   sends is its `archiveReason` until then
GET /api/v1/roles  `{roles, version}`: the owner's role list, the roles a machine state's `role` names, each
                   `{key, label, retired}`, the listed ones in their order, then the dropped ones (`retired`). `items`, the
                   deprecated name of `roles`, holds the same records
PATCH /api/v1/roles
                   `{roles}`, each `{key, label}`: apply the whole list, which a body may still name `items` but not under
                   both names, and answer it, `version` one higher. A key never
                   changes; its label can, and listing a dropped key again restores it, so a list read back is sent
                   without its `retired` entries, and without the `retired` and `version` fields. 409 (`ROLE_IN_USE`), with
                   nothing written, for a list that drops a role a state of an active machine names, one the state of a
                   task neither archived nor ended names, or one a policy's `roles` names. 422 for a key named twice, or
                   `initial` or `final`, which a state's flags give it
```
