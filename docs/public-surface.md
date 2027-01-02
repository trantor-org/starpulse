# Compatibility

## Public surface

What a release keeps compatible; a minor `0.y` release may break it, and its notes say so. Everything else in the package is
internal and can change in any release. StarPulse's Python modules are internal: a program reaches StarPulse through
what this page lists, and imports none of them.

- **Command line.** The `starpulse` command: its verbs, their JSON output and their exit codes ([each verb](cli.md)).
  They include `starpulse import-history` and the JSON Lines it reads, one `{event_id, task, lane, time}` object per
  line ([format](cli.md#importing-a-boards-history)); `starpulse migrate --revision --config FILE`, which prints one JSON
  line, `{store, revision}`, the schema revision the store records (null for a store that is missing or never migrated),
  reading the store only; `starpulse openapi`, which prints the HTTP API's description; `starpulse tables`, which prints
  the tables the store declares as JSON, `{name, columns, fks}` each, with no store open (which tables exist is
  internal); `starpulse restart-needed OLD NEW`; `starpulse wait-ready`; and `starpulse reload`, which signals `serve`.
- **HTTP API.** Every operation `GET /api/openapi` describes, as a whole: the `/api/v1` routes and the intake routes
  ([endpoints](endpoints/)). From version 1.0.0 an operation is removed or renamed only after a release marked it
  deprecated; before 1.0.0 a minor release may remove or replace an operation, field or value, deprecating nothing
  first. A write or list filter of `/api/v1` takes a value of a fixed
  set, and a lane, state, task type or task kind of the board, in any spelling: case is ignored and each character that
  is not a letter or digit reads as `_`, so `sign-off` and `SIGN_OFF` are one value. A run or step status and an
  action's `outcome` are the exception, in a run event and in a list filter: each is taken only as declared, such as
  `SUCCEEDED` or `WAITING`. An answer holds the declared spelling. A [condition](#board-guards) compares a fixed-value
  field in any spelling too; every other lane, type or kind a policy or machine document names is read as written. A
  machine file's values of a fixed set and the config file's, with the lanes it names, are taken in any spelling too. A
  type or kind list naming two keys that share one spelling is refused.
- **Agent tools.** The MCP tools StarPulse serves to the sessions that work a board, their arguments and their answers
  ([Serving a lane's tools](cli.md#serving-a-lanes-tools-to-the-session-that-holds-it)).
- **Events.** The events StarPulse publishes and the ones it takes in, with the JSON Schema file of each record
  ([Build a consumer](consumers.md), [Connect sources](sources.md)).
- **Machine and policy formats.** The machine YAML with its JSON Schema (`machine.schema.json`, and
  [its keys](#machine-format)) and the policy document ([Policies endpoints](endpoints/policies.md)).
- **Configuration file.** The config file's keys, among them
  `start_stored_adapters` (false serves a store without starting its stored adapters or binding their ports, for a copy of
  another server's store), the `[analytics]` table's `roots`, `injected_openings`, `operator_tools`, `claims`,
  `completion_skill`, `completion_call`, `command_runner`, `commands`, `eval_attribute`, `ladder`, `phases`, `reviewers`, `default_repo`, the `[analytics.weights]` table, the optional `[analytics.labeller]` table's `url`, `model`, `instructions`,
  `criteria` and `timeout` ([Config file](serving.md#config-file)), `[project]`'s `always_load`, the names of the tools
  the MCP server marks to load up front ([cli.md](cli.md)).
- **Metrics endpoint.** The series `GET /metrics` serves and their labels ([metrics](#metrics-endpoint)).

The config key `reload_port` and the `claude_code` setting `port` load with a deprecation warning until release 0.7.0.

### Machine format

- A machine state's optional `label` (the name a person reads, the id when absent) and `aliases` (names retired from the state that
  history still holds), which the `machine_lanes` board tool returns.
- A machine state's optional `role` key: the key of a role on the owner's list ([`/api/v1/roles`](endpoints/machines.md),
  seeded with `ready`, `waiting`, `working`, `review`, `attention` and `done`), which a machine write refuses when the list
  lacks it. Each is optional and a role no state declares answers none; a state flagged `initial` has that role already, and one flagged `final` has it unless it declares a role. StarPulse code reads roles,
  never a deployment's state names. The snapshot serves it as the `role` of each `Machine.states` entry in
  the OpenAPI document (`null` when none), and the Kanban draws it on each column header. A state the machine's `rests`
  names ends the lifecycle though an event leaves it: the machine read lists it in `layout.rests` and flags only a
  declared `final` state `final`, `GET /api/v1/board` answers `ended: true` for both, and the page draws both as final.
- A phase machine state's optional `outcome` key: the one value that ends the phase, which
  [`POST /api/v1/tasks/{id}:finishPhase`](endpoints/tasks.md) takes. Its optional `pulls` key says the task's own pull
  requests report it instead: the `outcome` is then an event leaving the state, which the task actor sends once they
  are `ready`, or `resolved` (ready with no unresolved thread), and the call refuses the phase. The loader refuses
  `pulls` without such an event. Its optional `skill` key names the skill the phase runs, which the task's card shows;
  a phase state without one takes the skill of its `submachines` link. The snapshot serves all three keys on the state.
- The board machine's `mainLine` and `tiers` in the `Machine` record of the OpenAPI document: `tiers` is a list of
  tiers, each a list of state ids, that the Star Map draws left to right, one grid cell per tier with a tier's states
  stacked in its cell. A tier of one state beside another such tier sits high or low by its state id, so the state
  keeps its side when a neighbouring tier or state is added or removed. A state no tier names is drawn with the tier at
  the mean of the tiers its transitions join it to, stacked in that tier or in a tier of its own right after it,
  whichever lets the sun draw larger; one with no transition to a state a tier names takes a tier of its own after the
  last. An id no state has is ignored, and a machine with no `tiers` (or an empty list) draws the Board's own columns,
  as before. The Star Map draws one row unless a second row makes the sun more than 5% larger, and keeps each state's
  footprint the same whatever it holds.

### Metrics endpoint

The task actor's series, on the `/metrics` of the process that runs it, are
`starpulse_task_actor_refusals_total`, `starpulse_task_actor_latency_seconds`, `starpulse_task_actor_projection_seconds`,
`starpulse_task_actor_handoff_seconds`, `starpulse_task_merge_move_seconds`, `starpulse_task_park_release_seconds`, `starpulse_task_receipt_done_seconds`, `starpulse_task_actor_pin_held`,
`starpulse_task_actor_recovery_finished` and `starpulse_task_actor_merged_review_waiting`.
The board-flow series carry no task id: `starpulse_board_{lane_moves,created,followups,started,completed,reopens}_total`
and `starpulse_board_sendbacks_total{lane}`
count each lane move when it is appended (`started` counts a task's first entry into In Progress, `completed` counts each entry into Done, `reopens` Done back to an open lane,
`sendbacks` Review back to work or Ready, by the lane entered), `starpulse_board_{cycle,merge_latency,working,lead}_seconds`
are histograms observed at each entry into Done (first In Progress, last Review entry, time In Progress, and first lane entry to
Done), all served at 0 before the first event, and `starpulse_board_open_tasks{lane,held_by_person,dependency_gated}`, `starpulse_board_waiting_depth_tasks{depth}`,
`starpulse_board_waiting_depth_max`, `starpulse_board_stale_waiting_tasks` and `starpulse_board_open_asks` (open tasks holding an operator ask) count the open board at the scrape. The counters carry on across a worker replacement.
`starpulse_task_phase_seconds{phase,size,effort,model}` is a histogram observed once when a task reaches Done: the
seconds it held the working lane since its last Done in each phase of the `[board] phase_machine` (`implement`, `qa`,
`deliver`, `review_fix`; a resumed task continues in the phase it left), and in `ci_wait` instead the silent time
(below) the task's pull request had no verdict on its checks and in `red_checks` instead the rest of the time from a
failed check to the next push (the `ci` machine's `failing`), under the task's `size` and `effort`
fields and the `model` that spent most outside `qa`, each `unknown` when unrecorded. At start, each phase, declared size
and `low`, `medium` and `high` effort is served at 0 for every model the main work of a session bound in the last 30 days
ran on, so `increase()` counts its first task; any other series starts at its first task. A board naming no phase machine
has none.
`starpulse_task_phase_time_seconds{phase,kind,size,effort,model,time}` is a histogram observed with it that splits each
phase's seconds by `time`: `silent` inside a silence over 60 s of the holder session's OTel records with no background job
of it running (a park, a stop or an idle wait), else `working`; the two sum to the phase's seconds. A task whose session
records were not all noted observes no split.
`starpulse_task_step_seconds{phase,step}` is a histogram observed with `starpulse_task_phase_seconds`: the seconds of the
`qa` and `deliver` phases per `step`, a state of the machine named as the phase, as its definition names it. A state's
stays are clipped to the time the task held the working lane in that phase, and a `deliver` stay opened during `build` (a
mid-build lint) is booked to none.
`starpulse_task_lens_seconds{lens}` is a histogram observed with it: the seconds each lens of the `qa` machine ran, from
its `<LENS>_STARTED` event to its own `<LENS>_ENDED`. Lenses run in parallel, so they can sum to more than the `qa`
phase, and a lens with no end recorded observes nothing.
`starpulse_in_progress_idle_seconds{event}` is a histogram observed when an In Progress stay moves to Review: each silence over 60 s
between the events of the `harness`, `in-progress`, `build`, `deliver`, `review-fix` and `qa` rows (and the tail to Review),
by the event before it, or `CLAIMED` for the claim; `starpulse_in_progress_review_seconds_total` adds those stays' seconds.
`starpulse_task_budget_total{kind,size,budget}` counts each task once, at the move that first takes it from the working lane
to review or done: `budget` is `within` or `over` the `[board.time_budgets]` minutes of its kind and size, by its
working-lane seconds till then less its CI wait, or `none` for a cell with no budget. A park is no such move. Nothing is backfilled.
`starpulse_task_attention_total{step}` counts each entry into the attention lane by the delivery step the task was in:
`review` from the review lane, the last `machine:state` of the `deliver`, `pull-request` or `ci` machine from the
working lane, else `(none)`. `starpulse_task_reached_total{flow,state}` counts, as a task reaches done, each state of
those machines it reached since its last done. Nothing is backfilled.
No series names a task or a session; one task's figures are read from the HTTP API.
`starpulse_autopilot_enabled` (0/1), `starpulse_autopilot_switch_changed_timestamp_seconds` (when the `scheduler_settings.enabled`
switch was last written), `starpulse_autopilot_runs_total`, `starpulse_autopilot_run_seconds` and the `starpulse_autopilot_run_peak_{cpu,memory}_percent` histograms (each ended run, by `tier`, `points` and `outcome`) and
`starpulse_autopilot_decisions_total{verdict="admitted|refused"}` (verdicts the loop has logged, kept in the store), `starpulse_autopilot_held_starts{verb}` (session starts
waiting for room) and `starpulse_autopilot_held_start_since_timestamp_seconds{verb}`
(when the verb's oldest start held since the last capacity sample was first refused, else its oldest), and `starpulse_autopilot_sampled_timestamp_seconds` (the last capacity sample; no series before the first) read the store on each scrape.


### Changes in 0.y

Release note: run and step statuses, a job's `phase` and an action's `outcome` are uppercase in answers and in the store,
such as `SUCCEEDED`, `RUNNING` and `WAITING`. A run event with a lowercase `status` and a filter on a lowercase
`outcome` are refused, so move senders and clients to uppercase. The release before this one does not serve a migrated
store: before you go back to it, take the store back with this release's `starpulse migrate --downgrade REV`.

Release note: `GET /api/v1/taskSpend`, `/api/v1/tasks/-/spend` and `/api/v1/tasks/{id}/spend` are removed, the last with
its `items`. Read `GET /api/v1/spend`, with `filter=taskId=<key or id>` for one task and `view=FULL` for its `phases`.
The figures each task settled with, which `/api/v1/taskSpend` listed, are dropped with their table: `/api/v1/spend`
weighs each task against the norm its cell has now.

Release note: `GET /api/v1/tasks/{id}/rows`, `/api/v1/tasks/{id}/moves`, `/api/v1/machines/{name}/rows` and
`/api/v1/machineRowCounts` are removed. Read `/api/v1/machines/{name}/history`,
`/api/v1/machines/{name}/transitions` and `/api/v1/machineStateCounts`; a task's rows are in its
`/api/v1/tasks/{id}/record`. A task's `PATCH` and `:batchUpdate` refuse `moveTo`, `changes.status` and `reason` with
422: move a task with `POST /api/v1/machines/board:transition`, its why as `comment`, and archive one with `DELETE`,
its why as `reason`.

Release note: `GET /api/v1/spend` takes `filter=taskId=<key or id>`, which answers one task's record, open or finished.

Release note: `GET /api/v1/actor/history` answers what the task actor did under `history`, each entry naming its
`action`.

Release note: `GET /api/v1/actionRuns` and `GET /api/v1/alertOwnerTasks` are removed. Read `/api/v1/actor/history`, and
`/api/v1/tasks` with `filter=ended=false AND labels:<prefix><alert>`, `<prefix>` being `alert_owner_prefix`; unlike the
removed list, it does not answer an open task that a closed owner task only references. `/api/v1/accounts`,
`/api/v1/roles`, `/api/v1/taskKinds`, `/api/v1/taskTypes` and `/api/v1/admin/adapters` answer and take their records
under their own name alone, not `items`.

Release note: `GET /api/v1/spend` answers one record per finished task, beside its norm, in place of a row per task, model
and effort: a row's `model`, `effort` and `firstSpendOn` are gone, `pageSize` holds at most 250, and a server with no
harness telemetry answers 501.

Release note: the `filter` of each list describes its fields and comparisons on the parameter, with named `examples`, and
not in the operation's description, so a list tool tells them on its `filter` argument. A View in a Board file may filter
`/api/v1/sessions` and `/api/v1/spend` by the fields each takes.

Release note: Python modules are no longer a public surface. An adapter or consumer that imports StarPulse has no
compatibility promise: it runs as its own process and uses the command line, the HTTP API, the events and their schema
files.

Release note: the routes outside `/api/v1` are removed, but `GET /api/openapi`, the two intake routes under `/intake`, `GET /metrics`, `GET /swagger` and the page and file routes ([Page and stream endpoints](endpoints/page.md)). A client reads and writes `/api/v1`, a refusal is AIP-193's alone, an edit takes the `etag` read in place of a `base`, and a Board file's `views` name `/api/v1` reads and filter them by `filter` fields.

Release note: `POST /graphql` and its schema are removed. A client reads the REST resources that `GET /api/openapi` lists (`/api/v1/tasks`, `/api/v1/tasks/{id}`, `/api/v1/board`, `/api/v1/jobs`, `/api/v1/scheduler`, `/api/v1/health`) and follows changes by asking the same read with `Accept: text/event-stream`.

Release note: a rule decides every message the task actor sends on its own, the operator's answers included, on the
`session_due` causes `answer`, `question`, `blocker_done`, `criteria_owed` and `review_refused`. The upgrade adds their
rules to a board with a lost-session or `wake` rule. **A board with neither stops delivering answers** until its owner
adds an `answer` rule, and says so in a comment on each answered task; so does a board whose owner applies a policy file
saved before this release. Such a board also stops the other four messages, without a comment. `starpulse init` writes
the five rules, which a board can copy ([Policies](endpoints/policies.md)).

Release note: task search by meaning is not a StarPulse surface: the `board_search` tool reads the task search at `task_search_url`, and is not listed without one; it no longer reads `MEMORY_SEARCH_URL`.

Release note: the task list's `completedOn >=` filter keeps the tasks completed at or after an instant; the `doneWithinDays` filter is removed, as are `phase`, `substate`, `skill`, `kind`, `impact`, `urgency`, `finishedDependencies`, `waitingForRoom`, `worked`, `criteria` and `sessionActivity` from a listed task, each still on `GET /api/v1/tasks/{id}`.

Release note: `board_move` moves a task and `board_moves` lists the moves it may make, through
`POST /api/v1/machines/{name}:transition` and `GET /api/v1/machines/{name}/transitions`; `board_edit` and `board_batch` no
longer offer `moveTo` or `changes.status`.

Release note: the board tools and CLI verbs call `/api/v1`, and a tool takes its fields: a list takes `filter`,
`pageSize` and `pageToken`; `board_edit` sends the `etag` it read in place of `base`; `move_to` is `moveTo` and
`request_key` is `requestId`; `changes.archived` goes alone; `board_batch` sends `creates` and `patches` as two
all-or-nothing requests; a refusal prints its cause and message. A session holding an older tool list lists the tools again.

Release note: a task's read, a list and a create answer no `previousLane`, `stateTimes`, `dependencies`, `followsKey`,
`lensNotes`, `tier`, `definitionOfDone`, `timeBudget`, `riskState` or `blockedReason`, and a create or edit refuses
`tier`, `definitionOfDone` and `lensNotes`. Read what a task waits on or follows from `GET /api/v1/taskRelations` (the
`board_relations` tool) and a kind's time limits from `GET /api/v1/taskKinds`. The change stream keeps `dependencies`,
and an edit still sets `dependencies` and `relations`.

Release note: the settings file moved from `starpulse.toml` to `.starpulse/starpulse.toml`, and every command, step and
library helper refuses one left at the root. With StarPulse stopped, move the file, then rewrite the relative paths in it
(`[board] path` and `machine`, `tls_cert`, `tls_key` and the like), which are read from the file's own folder:
`machine = "board.yaml"` becomes `machine = "../board.yaml"`, and `path = ".starpulse/board"` becomes `path = "board"`.
An install with no `database_url`, `[bridge] store_dir` or `sessions_dir` also moves `starpulse-history.sqlite` (with its
`-wal` and `-shm` files), `starpulse-nats` and `starpulse-sessions` into `.starpulse/`; StarPulse refuses to start while
one is left behind and prints the `mv` command. Sessions and `[workspace]` commands still run in the project folder, as
do policy commands unless the settings file is itself a link (`serving.md`). A branch cut before the move gets it by rebasing.

## Board types

A task carries an optional `type`, a free string the board gives no meaning: `starpulse` ships no built-in names.
`[board] types` in the config file (the native board's `types` setting) is an optional list of the names it may take.
With the list declared, a write that sets a type outside it is refused with the list in the reason, whichever writer
makes it: `board_create` and `board_edit`, the page, `POST /api/v1/tasks`, `POST /api/v1/tasks:batchUpdate` and `PATCH /api/v1/tasks/{id}`; a task whose type is
unchanged is not refused, so narrowing the list never blocks an edit to a task already of another type. With no list,
any non-empty string lands. A task query filtered by `type` keeps only the tasks of that type, and each task the board
reports carries its `type` (empty when it has none).

## Board guards

The `board-rules` policy declares the record-level rules every task write must pass, whichever writer makes it: the
board tools, the page or a workflow. A tool's move and the same move from the page meet the same rule and are refused
with the same `reason` and `skill`, and nothing is written. The `warn_actors` setting (a list of actors, empty by
default) is the one exception: a move by an actor it lists that breaks a lane rule (a hook with `to` or `from`) lands,
and the answer carries `"ok": true` and `warnings`, the `reason` of each rule it broke. A `write` or `create` rule still
refuses that actor. `GET /api/v1/machines/board/transitions?key=` carries the board's guarded verdict on every move one
task may make, for the caller it names, and `POST /api/v1/machines/board:transition` makes one under the same rules.

`[[board.entry]]` declares what entering a lane does to a task, for every writer: `{ lane, set }` fills the fields the
task holds none of, with `{ matrix = true }` (`model` and `effort` from `[board.default_profiles]` by the task's kind and
size), before the lane's rules judge the write. A criterion opening with `[board] render_approval` lifts a `standard`
cell to `deep`, `high`; an edit adding it in a lane with an entry effect re-fills a task still on its plain cell. A config file that still has `[[board.guards]]` or `[[board.rules]]` is
refused at startup.

A rule is a binding of:

| Key | Holds |
|---|---|
| `hook` | `{ point = "write" }` with `to` and/or `from` (a write that enters `to`, from one of `from`), `to` with `while = true` (also a write that leaves the task there), `write = true` (every write) or `create = true` (a create only) |
| `condition` | a group of blocks; the write is refused when it holds |
| `refuse` | `reason` (required, the text the CLI and the page show), `skill`, and `unless_actor`, the actors the rule does not judge |

A group is one of `all`, `any` or `none` over a list of blocks. A block is a further group or a clause
`{ subject, field, op, value }`. A clause holds when any record of its subject passes it; a subject with no record reads
as one whose fields are empty. A rule with an unknown subject, operator or key, or a bad pattern, is refused when saved.

| `op` | Holds when |
|---|---|
| `is`, `is_not` | the field equals `value`, or does not |
| `in`, `has` | the field is one of the list `value`, or the list field holds `value` |
| `all_match` | the list has items and each finds the pattern |
| `set`, `unset` | the field holds something, or nothing |
| `matches`, `no_match` | the text, or an item of the list, finds the pattern, or none does |
| `at_least` | the list has `value` items, or `{ count, matches }` items that find the pattern |
| `unchanged` | the field equals the one before the write; false on a create |
| `no_more` | no more items, or finds of the pattern in `value`, than before; false on a create |
| `retained` | every earlier item is still there; true on a create |
| `last_after` | in a machine's trail, the last of the events `last` (each with an optional `from` list of states) comes after the last `after` event, or `after` never happened |

`unchanged`, `no_more` and `retained` compare a field of `task`.

`is`, `is_not`, `in`, `has`, `unchanged` and the `from` states of `last_after` read a fixed-value field in any spelling:
a task's `status`, `type`, `kind`, `model`, `effort`, `profile_model`, `tier`, `priority`, `impact`, `urgency`,
`risk_state`, `stuck_lifts` and `requests`; a pull request's `state`, `checksVerdict` and `conflictVerdict`; a
session's `state`; a criterion's `kind` and `proof`; and the `kind` of a dependency or a workspace. Every other field,
and every pattern, compares the text exactly.

| `subject` | Records |
|---|---|
| `task` | the task as the write leaves it |
| `task_before` | the task before the write; none on a create |
| `dependency_link` | each dependency: `done` (Done or archived), `own` (it names this task), `closes_loop` (empty when the write adds none) |
| `added_dependency` | each dependency the write adds: `kind` (empty once that task has ended), `implied` (already reached through another) |
| `named_task` | each other task the needs-attention reason names: `done` |
| `pull_request` | each pull request the task delivers |
| `linked_pull_request` | each pull request the task delivers or cites |
| `added_pull_request` | each pull request the write adds to `references` |
| `referenced_pull_request` | each pull request the task delivers, cites or names in `references` |
| `trail` | the task's machine trails; the field is the machine's name |

Beside its stored fields, `task` holds `waits` (Start Criteria of kind event or milestone), `last_comment`,
`same_source_tasks` (other open tasks with its `source`), `profile_model` (the matrix's model for its kind and size) and
`off_profile` (its model or effort differs from the matrix). A pull request holds `number`, `state` (`OPEN`, `MERGED`,
`CLOSED`), `failing` (open with failed checks), `ready` (merged, or open, not a draft and with passed checks), `clear`
(merged, or with no unresolved thread and no conflicted or unknown merge verdict), `ended` (merged or closed),
`delivered` (merged, or closed with another of them merged from its branch and landed on `main`) and `comment_lines` (the task's comment lines
that name it). `ready` and `clear` are empty for a closed one while another is not closed. `ready`, `clear`, `ended` and
`delivered` are false for one the store does not hold.

On each of the four pull request subjects, `checkResult.<name>` is the verdict (`PASS`, `FAIL` or `ERROR`) that counts of
the task's named result `<name>` at the pull request's current head, read in any spelling; it is empty when none counts:
never recorded, or the newest is for another head. As with every field here, a clause holds when any record passes, so a
rule that needs every pull request to pass refuses when one `is_not` `PASS`.

`task` and `task_before` take the same field as one verdict over the task's work pull requests, each it delivers, else,
on a task an `await_merge` binding holds from done, each it cites that no other open task delivers: `FAIL` if any is
`FAIL`, else `ERROR` if any is `ERROR`, else `PASS` only where there is one and every one is `PASS`, else empty. A closed
one is left out while another is not closed. A write records no result, so the two differ only where the write changes which pull requests are the
task's work; `unchanged` on `task` compares them.

A task is written by `POST /api/v1/tasks`, `PATCH` and `DELETE /api/v1/tasks/{id}`, and at most 25 at once by
`POST /api/v1/tasks:batchCreate` and `:batchUpdate`, which land whole or not at all ([Tasks endpoints](endpoints/tasks.md)).
The creates of a batch are filed in one write transaction; a create's `dependsOnNew` lists the positions of earlier
creates it waits on, each below its own. Each `blocks` and `claim` runs after that commit, and a park's holder is told
after the batch commits. A create sent again is known by what was stored, so a restart between the two sends files
nothing: a task the same `session` filed under the same title in the last hour that already waits on every task its
`dependsOnNew` names answers it, then its `blocks` and `claim` run, and a doc create (`POST /api/v1/docs`) answers the doc
of the same title and owner filed in the last hour, whoever filed it. One archived since is not answered (a Done task
is), and two creates of one batch are never matched to each other. Any other task create, with a `session` or none, alone
or in a batch, whose `title` and `description` equal those of a task neither Done nor archived answers 409 (`OPEN_TWIN`),
naming that task. A `PATCH` sends only the changed fields, with the `etag` read, and what it does follows from the field:
`dependencies`, `ask` or `startCriteria` alone with no `etag` parks; `status` of the working or ready lane with `reason`
reopens a Done task (into the ready lane when a pull request of it is open, else the working lane, whichever the patch
names); `frozen` (`{reason}` or `null`) freezes or unfreezes, and a freeze from the session that holds the task answers 409 (`FREEZE_REFUSED`); `archived: false` restores; `assignee` is refused, since `POST /api/v1/tasks/{id}:start` pins the session it
starts. A change the board's rules refuse answers 409 with the reason, the task actor moves the lane after the answer,
and `PUT` on a task answers 405.

A write names its actor, which `unless_actor` matches. `POST /api/v1/tasks`, `POST /api/v1/tasks:batchUpdate` and `PATCH /api/v1/tasks/{id}`
take an optional `actor`, `session` and `harness`, each non-empty text (anything else is a 400). Every write parses its body through the request model of its route, so a body that is not a JSON object, names a key the route does not take or holds a field of the wrong type is a 400 `invalid request: <field>: <reason>` for its first fault, a key the route does not take before any other, followed by each fault of the [validation profile](serving.md#checking-a-write) beside it. The page names
`operator`; `starpulse` verbs name `agent`, their session and their harness. A write naming no actor is `agent` when it
names a session. One with no agent key that names no one, in its body or its `X-StarPulse-Writer` header, is the
operator's: StarPulse has no sign-in, and knows an agent rather than the operator.

A session StarPulse launches holds its own key in `STARPULSE_AGENT_KEY`, which its tool calls, hooks and command line
send as `X-StarPulse-Agent-Key`. A write with a key is that session's whatever writer it declares, so it never passes an
operator-only guard. A key the server did not sign, one of another store or of a replaced secret among them, is refused
401, so a program that holds one and calls another StarPulse leaves it off. The MCP endpoint also refuses (403) a call
whose `X-Starpulse-Session` names another session than its key's, and answers an error to a tool call whose `session`
argument does; `board_session_records` takes the session whose records to read.

The secret that signs keys is the `<store file>.agent-key` file beside the store, made by the first `serve` of that
store. Every `serve` whose `database_url` names the store reads it, a second one on another port and one started from
another checkout or worktree included, and each takes the keys the others issued; the account check of `starpulse init`
reads it too. A server of any other store, a test run's among them, holds a secret of its own and refuses those keys.
Replacing the file and restarting every `serve` of the store revokes every key. A key is not isolation: a program that
leaves it off is not known as an agent.

An MCP tool task write, but a restore, names `agent` whatever `actor` the call sends, or `quoted-by-agent` for a `board_comment` that passes `quotesPerson: true`; a direct HTTP write is judged by the actor
it names. The write's `board:lanes` row carries all three.

Every task, doc, milestone, machine and policy row holds `created_by` and `updated_by`: `operator`, `<harness>:<session>`, a
workflow's actor name, or `anonymous`. A task write names its writer in its body, as above; every other write names it in the
`X-StarPulse-Writer` header (`operator`, `<harness>:<session>` or `agent`), which the page and the command line send, and a
request with neither it nor an agent key is the operator's. A write no request makes (an import, a scan, the task actor's own) leaves `updated_by` empty, and
`created_by` empty unless it passes one, as a policy's filed task does. A row older than these columns holds neither.

`POST /api/v1/tasks/{id}:start` takes an optional `actor` and calls a board writer's
`assign` with it only when named. It answers 202 with the task's `BASIC` view, `etag` included, before the session launches: the task actor launches it outside the request and pins it as the task's holder, so no second write claims the task, and the session's link reaches callers as that dispatch. A launch that fails parks the task with the reason.

Every task answer names its holding session twice: `assignee`, the harness's session id, and `sessionId`, the UUID of
that session, null when none holds it. `sessionId` is output only, and the list filter `sessionId` takes that UUID, or
`""` for tasks with no session (`!=""` for any).

The `assignee` filter of `GET /api/v1/tasks` keeps the tasks a session holds under any id the harness knows it by (its
session id, or one a branch or resume gave it). `POST /api/v1/tasks/{id}:restart` hands the restart of the session holding
the task to the task actor, which comments a `Restart checkpoint` as the holder, ends the session's process and reopens
it under the same session id through its account's `adapter`; a busy session is restarted at its
next settle. A session on an account with no `adapter`, or on none that can be told, is left running. Only Claude Code sessions are restarted: Cursor Agent does not list its running sessions.

A task, doc and milestone answer with `id` (its UUID, never changed by a rename) and `key` (the handle it is filed
under). Every `{id}` path (`/api/v1/tasks/{id}`, `/api/v1/docs/{id}`, `/api/v1/milestones/{id}`) takes the UUID, the key
or an alias. A task answers the key's parts beside it (`docs/endpoints/tasks.md`). A doc or milestone read answers the
item itself, with no `doc` or `milestone` wrapper.

The OpenAPI document is generated from the routes and not tracked, and lists every JSON route. `/api/openapi`, `/metrics` and `/swagger` are served but are no JSON API route, so the document does not name them. `GET` and `PATCH /api/v1/admin` and `/api/v1/harnesses`, `GET /api/v1/doctor`, `GET /api/v1/health`, `GET /api/v1/board`, `GET /api/v1/scheduler` and `GET /api/v1/sessions` answer the models the document declares for them.

A task's pull request link is keyed by the task's UUID (`task_links`, events `link-written` and `link-removed` on the
`task-link` stream), so a renamed task keeps its links. No HTTP route writes or removes one. A session publishes a
`link-requested` CloudEvent to the bridge's ingest, whose data names the `task`, the `session` and `harness` asking, a `role`
(`delivers` or `cites`) and exactly one of `ref` (`change:<adapter>:<id>`) and `url`, which the configured forge turns into a
`ref`. The task actor writes it only for the session that holds the task, and answers `link-written` or `link-refused` on
`starpulse.<board>.task.<uuid>.<event>`, naming the request. A refusal carries its `reason`: `not-holder`, `unrecognised-url`,
`unknown-adapter`, `delivered-elsewhere`, `pull-missing`, `pull-merged`, `pull-unreadable`, `unknown-task`, `links-moved`, `no-such-link` or `invalid-request`. A pull request GitHub does not know is refused `pull-missing`, and a merged one asked for as `delivers` is refused `pull-merged`: a merged one is linked only as `cites` (the pull store answers; GitHub is read for a pull request the store lacks, and a failed read is `pull-unreadable`). A link already stored for a pull request that may still be linked is answered
`link-written` and writes nothing. A `delivers` ask for a pull request another task delivers is refused `delivered-elsewhere`, unless the pull request's head branch names the asking task and no running session holds the other one: its link is then removed and the asking task's written. The holder removes a link the same way with a `link-unrequested` CloudEvent of the same data, answered `link-removed`, or `link-refused` with `no-such-link` for a link the task lacks.

A hand-started session takes its task the same way: the project's start command publishes a `start-requested` CloudEvent
whose data names the `task` and the `session` (its harness id), which the ingest appends to `task:intents`. The task
actor adopts the session as the task's holder once the harness confirms it live, replacing a holder the harness no
longer confirms, and answers `start-adopted` on `starpulse.<board>.task.<uuid>.<event>`, naming the request. It answers
`start-refused` with an `error` when a live session holds the task, the task is frozen or unknown, the harness does not
confirm the session, or the board refuses the write that makes the session the holder; `start-adopted` means the task
already names it. A resent intent is adopted once the holder's session ended.

Only a rule of the owner's policy ends a task's session.

## Versioning

StarPulse is versioned `0.y.z` until its interfaces settle: a minor version can break the config file, the HTTP API,
the events or the command line, and a patch release never does. Each release is a
[GitHub Release](https://github.com/trantor-org/starpulse/releases) whose notes list the pull requests it contains. It publishes
the image `ghcr.io/trantor-org/starpulse`, the only published install.
