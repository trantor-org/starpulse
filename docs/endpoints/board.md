# Board, scheduler and sessions endpoints

```text
GET /api/v1/board  {taskPrefix, roles, phaseMachine, states, views}: the prefix of the board's task keys, which State
                   plays which part, the machine `[board] phase_machine` declares (null for none), every State of the
                   Board machine in the order the machine lists them, each `{id, label, ended}` (`id` as a Task's
                   `state` holds it, `label` the name a person reads, `ended` true for a State the machine marks as an
                   end, `final` or named in `rests`), and the Board file's Views, each list's fixed filters as one
                   `filter` string, left out when it sends none; the machines are `GET /api/v1/machines`
GET /api/v1/scheduler
                   The scheduler's status (see Scheduler), its reading time `sampledOn`, and the stream position it was read
                   at; 404 on a server that runs no scheduler. With `Accept: text/event-stream` and `from=<position>`: a
                   `next` event for each status published after it; 422 for no usable `from`, and 410 (reason `REREAD`) when
                   the position is no longer held, on which the client reads the status again
GET /api/v1/taskKinds
                   `{taskKinds, version}`: the owner's task kinds, each `{id, key, label, retired, path, timeBudgets,
                   defaultProfiles}` (the last the default `{model, effort}` by size, from `[board.default_profiles]`), the
                   listed ones in their order, then the dropped ones (`retired`). `path` is the phases the kind's tasks
                   take, in order. `timeBudgets` is the seconds they are meant to take in the working lane by size
                   (`{"3": 1200}`), from the config's `[board.time_budgets]`; empty for a kind with none
PATCH /api/v1/taskKinds
                   `{taskKinds}`, each `{key, label, path}`: apply the whole list and answer it, `version` one higher. A key
                   never changes; its label can, and listing a dropped key again restores it. 422 `undeclared_phase` for a
                   new or changed path naming a phase that is neither `start` nor a state of the board's phase machine.
                   409 `list_name_in_use`, with nothing written, for a list that drops a kind an open task or a
                   governing policy names
GET /api/v1/taskTypes
PATCH /api/v1/taskTypes
                   The task types, read and applied as the kinds are but under `taskTypes`, each `{id, key, label}` with no path
GET /api/v1/sessions
                   `{sessions, nextPageToken, totalSize, position}`: each harness's sessions bound to an open Task, as
                   `{id, session, harness, taskId, state, lastTurnOn, replacesId, dispatchedOn, model, effort, reason,
                   profileChanges, offDefault}`: `id` the session's UUID and `session` the id its harness gives it, a
                   value external to StarPulse; `model` and `effort` the pair it runs on, `reason` why it started,
                   `profileChanges` each `{id, previousModel, previousEffort, model, effort, changedOn, reason}` oldest first,
                   and `offDefault` whether the pair is not the one the kind and size default gives on its harness today
                   (false with no task or no default). `state` is the session row's: `working`, `settled`,
                   `stopped` (ended while its Task kept it) or `ended`, which the harness's session events set. It takes
                   `pageSize` (default 50, at most 250), `pageToken` and `filter`, which compares `session`, `harness`,
                   `state` or `lastTurnOn` with `=`, `!=`, `<`, `>`, `<=`, `>=` or `:` (contains), and `taskId` (a task's
                   UUID or key) with `=`, `!=` or `:` (the same as `=`), and `id` with `=` or `!=`, joined by `AND` and `OR`,
                   `OR` binding tighter. `session =` matches the id the session was listed under or the one its harness
                   gives it now. Sessions of an archived task are read only when the filter names the task (`taskId =`) or
                   the session (`id =` or `session =`). With `stream=true`: a `next` event
                   holding each session as it stands, then one for each whose state a harness event changes, the change
                   that takes a session it sent out of the filter included; turns send nothing. It takes no `from`: a
                   reconnect is sent the sessions as they stand. A Cursor session publishes no turn event, so it keeps the
                   state its end or another session's binding last gave it
GET /api/v1/sessions/{id}
                   The session with that UUID, an ended one's and an archived task's too; 404 for an unknown one
POST /api/v1/sessions/{id}:changeProfile
                   `{model, effort, reason, requestId}`, naming a `model`, an `effort` or both: the task actor restarts the
                   holding session on that pair, the other one kept. `reason` left out is stored as `unspecified`. Answers
                   202 with the session as it stands, as the actor has still to restart it; 404 for a session the board
                   holds no record of, 409 for one that holds no running task, 422 for neither field or a pair its
                   harness does not offer. A start that replaces the session before then runs on the pair instead
POST /api/v1/sessions/{id}:report
                   `{id}` is the session's UUID, here and for `:collect`; only a session bound to a task has one.
                   `{event, at, requestId}`, `event` one of `opened`, `settled`, `ended` or `active` (still at work after
                   its turn, as while a job it started runs on) and `at` when it happened, now by default. 202 with no
                   body once the event stream holds it; the session's row follows. The same `at` sent again counts once.
                   503 `sessions_unavailable`, with nothing recorded, while the stream does not answer
POST /api/v1/sessions/{id}:collect
                   `{messages}`, each `{id, text, sentOn}`: up to 100 waiting for the session, oldest first, marked
                   delivered once the answer is sent; a client that closed the connection before then leaves them
                   waiting. None for a session no subscription covers. A call sent again with its `requestId` answers
                   the same messages, for a client whose first answer was lost. It takes no body, but like every write it
                   must be sent as `Content-Type: application/json`
POST /api/v1/sessions:hook?harness=<name>
                   A harness's hook input, as it wrote it. `harness` is `claude-code`, `cursor` or `grok`, and says
                   how the post is read, whatever its event's spelling; any other is 422. With
                   `X-Starpulse-Inbox-Token`, the token of the inbox
                   socket `X-Starpulse-Inbox` names, it registers that inbox for the input's `session_id`, records
                   nothing else and answers `{}`. `X-Starpulse-Entrypoint` beside it gives the session's
                   `CLAUDE_CODE_ENTRYPOINT`. A value of `sdk-cli` marks a Remote Control session, which may claim no
                   task. Without `X-Starpulse-Inbox-Token`: `UserPromptSubmit` (Cursor's `beforeSubmitPrompt`) records
                   `opened`, and a `beforeSubmitPrompt` whose `prompt` opens with no automated notice of the board and
                   that StarPulse put on no command of the session is kept as the operator's, a row or none; `Stop` (`stop`) records `active` while a background task of the session runs, else
                   `settled`; Cursor's `sessionEnd` records `ended`. `PostModelSwitch` records the session's change to `to_model`, and a
                   Cursor hook that names another model the change to it. Cursor's `preToolUse`, `postToolUse` and `postToolUseFailure` note a call opening or closing,
                   and its `duration`, on the task of the session, or of the launch `X-Starpulse-Session` names (a
                   subagent posts an id of its own), and answer `{}`, on no task too. Cursor's `postToolUse` answers
                   `{additional_context}` when messages wait for the session or a line of text is due from it
                   ([adapters](../adapters.md)), and its `stop` `{followup_message}`,
                   recorded as `active`, unless its `status` is not `completed` or its `loop_count` is 5 or more; they
                   are marked delivered once the answer is sent, and wait for a later call when the hook closed the
                   connection before then. A Grok post spells its events as Claude Code does and carries
                   `session_id`. Its prompt is recorded and kept as Cursor's is, its tool calls noted with their
                   `duration_ms`, and `SessionEnd` records `ended`. Its `PostToolUse` answers
                   `{hookSpecificOutput: {hookEventName, additionalContext}}` when messages wait, and a `Stop` whose
                   `reason` is `end_turn` `{decision: "block", reason}`, recorded as `active`; Grok ends a turn after 8
                   such continuations without asking again. A `Stop` of another `reason`, sent as the session ends,
                   records nothing. The running subagents of `backgroundTasks` keep the session `active` and are
                   followed until their turns close. A post with `agent_type` is a helper's own: its calls are noted on
                   the launch's task, and its prompt, turn end and exit record nothing. Other events record nothing. A report of
                   a session that holds no row under `harness` is accepted with `{}`, records nothing and is counted
                   unrecorded as `unknown_session`.
                   503 `sessions_unavailable` for a report while the stream does not answer, with nothing recorded.
                   Before a `board_take` call (`PreToolUse`, Cursor's `preToolUse`) the answer is the tool's input with
                   `session` and `harness` added, else `{}` (Grok's under `hookSpecificOutput.updatedInput`, with
                   `permissionDecision: "allow"` and the two inside `tool_input.tool_input`, where Grok puts the
                   tool's arguments); with a non-empty `X-Starpulse-Session` header, which a
                   launched session's hooks send, `{}`. A body it cannot read is answered 200. Both unrecorded
                   posts count in `starpulse_harness_hooks_unrecorded_total{reason}`. It is sent as
                   `Content-Type: application/json` and takes no `requestId`
POST /api/v1/accounts/{name}:reportUsage
                   The JSON a harness hands its status line, for the `[[accounts]]` row `name`: 202, and its
                   `rate_limits` windows (`five_hour`, `seven_day`, each `used_percentage` and `resets_at` epoch
                   seconds) become the usage of the account's `usage_meter`, which every account naming it reads, as do
                   the named `pools` of a body, each `usedPercentage` and, where known, `resetsOn` (RFC 3339); a
                   pool with none takes the next reset of a monthly `usagePeriod`, else is 422. A post replaces the
                   meter's usage, and a body with neither `rate_limits` nor `pools` changes nothing. 404 `not_here` for
                   a `name` no row has. It takes no `requestId`
POST /api/v1/incidents
                   Ask the task actor to open an incident: 202
```

A task's `kind` and `type` are keys of these lists: a write that sets either to a key its list lacks is refused, and
one that leaves a dropped key alone stands. A task filed with no type takes `chore`. A task's phases still come from
`[sequences]`.
