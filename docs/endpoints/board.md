# Board, scheduler and sessions endpoints

```text
GET /api/board     {taskPrefix, roles}: the prefix of the board's task keys and which State plays which part; the machines
                   are `GET /api/machines`
GET /api/scheduler {position, status}: the scheduler's status (see Scheduler) and the stream position it was read at; 404 on
                   a server that runs no scheduler. With `Accept: text/event-stream` and `from=<position>`: a `next` event
                   for each status published after it; 422 for no usable `from`, and 410 `{error, code: "REREAD"}` when
                   the position is no longer held, on which the client reads the status again
GET /api/sessions  {position, items}: each harness's sessions bound to an open Task, as `{session, harness, task, state,
                   lastTurnAt}`, `task` a `{uuid, key}` and `state` one of `working`, `idle`, `ended` (no process runs it) and
                   `unknown` (its adapter reports none); `?task=` (key or UUID) keeps one Task's, archived too. With
                   `stream=true`: a `next` event holding each session as it stands, then one for each whose state a harness
                   event changes; turns send nothing. It takes no `from`: a reconnect is sent the sessions as they stand. A
                   Cursor session publishes no turn event, so the stream hears it only when its Task's harness machine moves
```
