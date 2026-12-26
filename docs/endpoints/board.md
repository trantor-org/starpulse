# Board, scheduler and sessions endpoints

```text
GET /api/board     {taskPrefix, roles}: the prefix of the board's task keys and which State plays which part; the machines
                   are `GET /api/machines`
GET /api/scheduler {position, status}: the scheduler's status (see Scheduler) and the stream position it was read at; 404 on
                   a server that runs no scheduler. With `Accept: text/event-stream` and `from=<position>`: a `next` event
                   for each status published after it; 422 for no usable `from`, and 410 `{error, code: "REREAD"}` when
                   the position is no longer held, on which the client reads the status again
GET /api/sessions  {position, items}: each harness's sessions bound to an open Task, as `{session, harness, task, state,
                   lastTurnAt}`, `task` a `{uuid, key}` and `state` the session row's: `working`, `settled`, `stopped`
                   (ended while its Task kept it) or `ended`, which the harness's session events set; `?task=` (key or
                   UUID) keeps one Task's, archived too. With `stream=true`: a `next` event holding each session as it
                   stands, then one for each whose state a harness event changes; turns send nothing. It takes no `from`: a
                   reconnect is sent the sessions as they stand. A Cursor session publishes no turn event, so it keeps
                   the state its end or another session's binding last gave it
GET /api/v1/taskKinds
                   `{items, version}`: the owner's task kinds, each `{key, label, retired, path}`, the listed ones in their
                   order, then the dropped ones (`retired`). `path` is the phases the kind's tasks take, in order
PATCH /api/v1/taskKinds
                   `{items}`, each `{key, label, path}`: apply the whole list and answer it, `version` one higher. A key
                   never changes; its label can, and listing a dropped key again restores it. 422 `undeclared_phase` for a
                   new or changed path naming a phase that is neither `start` nor a state of the board's phase machine.
                   409 `list_name_in_use`, with nothing written, for a list that drops a kind an open task or a
                   governing policy names
GET /api/v1/taskTypes
PATCH /api/v1/taskTypes
                   The task types, read and applied as the kinds are, each `{key, label}` with no path
```

Filing, the write rules and the model and effort table still read the kinds and types built into StarPulse, and a
task's phases still come from `[sequences]`.
