# Compatibility

## Public surface

What a release keeps compatible; a minor `0.y` release may break it, and its notes say so. Everything else in the package is
internal and can change in any release.

- The `starpulse` command line: its verbs, their JSON output and their exit codes ([each verb](cli.md)).
- `starpulse import-history`, and the JSON Lines it reads: one `{event_id, task, lane, time}` object per line ([format](cli.md#importing-a-boards-history)).
- `starpulse migrate --revision --config FILE`, which prints one JSON line, `{store, revision}`, the schema revision the store records (null for a store that is missing or never migrated), reading the store only ([cli](cli.md)).
- The documented entry point `python -m starpulse`, the `starpulse` command line above.
- The documented entry point `python -m starpulse.views.adapters.inbound.fastapi_document`, which writes the OpenAPI
  document of every JSON route, not tracked, to `starpulse/schemas/openapi.json` in a source checkout.
- The documented entry point `python -m starpulse.event_log.schema_document FILE`, which writes the tables the table
  models declare to `FILE` as JSON, `{name, columns, fks}` each, with no store open. Which tables exist is internal.
- The documented entry point `python -m starpulse.runtime.claude_code`, which receives Claude Code's OTLP log
  exports and hooks.
- `starpulse reload`, which signals `serve`; the config key `reload_port` and the `claude_code` setting `port` load with a
  deprecation warning until release 0.7.0.
- The `spend` field of `GET /api/tasks/{id}` (`SpendPhase` in the OpenAPI document): the task's tokens by phase with the weighted total and
  norm flag (see [Connect sources](sources.md#report-each-tasks-spend-by-phase)).
- Task search by meaning is not a StarPulse surface: the `board_search` tool reads the task search at `task_search_url`, and is not listed without one. The task list's `completeTime` filter keeps the tasks completed at or after an instant; the `doneWithinDays` filter is removed, as are `phase`, `substate`, `skill`, `kind`, `impact`, `urgency`, `finishedDependencies`, `waitingForRoom`, `worked`, `criteria` and `sessionActivity` from a listed task, each still on `GET /api/tasks/{id}`.
- The board machine's `mainLine` and `tiers` in the `Machine` record of the OpenAPI document: `tiers` is a list of
  tiers, each a list of state ids, that the Star Map draws left to right, one grid cell per tier with a tier's states
  stacked in its cell. A tier of one state beside another such tier sits high or low by its state id, so the state
  keeps its side when a neighbouring tier or state is added or removed. A state no tier names is drawn with the tier at
  the mean of the tiers its transitions join it to, stacked in that tier or in a tier of its own right after it,
  whichever lets the sun draw larger; one with no transition to a state a tier names takes a tier of its own after the
  last. An id no state has is ignored, and a machine with no `tiers` (or an empty list) draws the Board's own columns,
  as before. The Star Map draws one row unless a second row makes the sun more than 5% larger, and keeps each state's
  footprint the same whatever it holds.
- The config file's keys, among them
  `start_stored_adapters` (false serves a store without starting its stored adapters or binding their ports, for a copy of
  another server's store), the `[analytics]` table's `roots`, `injected_openings`, `operator_tools`, `claims`,
  `completion_skill`, `completion_call`, `command_runner`, `commands`, `eval_attribute`, `ladder`, `phases`, `default_repo`, the `[analytics.weights]` table, the optional `[analytics.labeller]` table's `url`, `model`, `instructions`,
  `criteria` and `timeout` ([Config file](serving.md#config-file)), the `[project.tools.<name>]` tables' `description`,
  `schema` and `argv`, which the MCP server serves as tools ([cli.md](cli.md)), `[project]`'s `always_load`, the names
  of the tools it marks to load up front,
  and the machine YAML with its JSON Schema (`machine.schema.json`).
- A machine state's optional `label` (the name a person reads, the id when absent) and `aliases` (names retired from the state that
  history still holds), which the `machine_lanes` board tool returns.
- A machine state's optional `role` key: the key of a role on the owner's list ([`/api/v1/roles`](endpoints/machines.md),
  seeded with `ready`, `waiting`, `working`, `review`, `attention` and `done`), which a machine write refuses when the list
  lacks it. Each is optional and a role no state declares answers none; a state flagged `initial` has that role already, and one flagged `final` has it unless it declares a role. `Compiled.roles` maps every state id to its role (`None` when it declares none) and
  `role_of(compiled, state)` answers it, raising `KeyError` for a state the machine lacks. StarPulse code reads roles,
  never a deployment's state names. The snapshot serves it as the `role` of each `Machine.states` entry in
  the OpenAPI document (`null` when none), and the Kanban draws it on each column header. A state the machine's `rests`
  names ends the lifecycle though an event leaves it, so it is served as `final`.
- A machine state's optional `waits` key: a map from a fact kind (`pr_terminal`, `pr_merged`, `pr_closed_unmerged`, `pr_closed_unmerged_complete`, `pr_merged_unfinished`, `pr_ready`, `pr_failing`, `pr_draft`, `pr_conflicting`, `deps_done`,
  `deps_done_with_pr`, `deps_done_unasked`, `deps_unresolved`, `answer_recorded`, `owner_stale`, `criteria_met` or `overdue`) to the event that leaves the state when that fact holds. The loader refuses an
  unknown fact kind and an event that is not a transition out of the declaring state, naming the state and event, and
  exposes the declared map as `Compiled.waits` (`{state id: {fact kind: event}}`; a child flow's states carry their
  `<state>_<child state>` id). Declaring `waits` fires nothing by itself: the board hands the Board machine's map
to the server as `NativeBoard.waits`, and the task actor (`[board.actor]`, [Task actor](serving.md#task-actor)) fires the event
of the first fact that holds in its own fixed order, where a declared entry names that fact's event and `pr_terminal`,
`pr_failing`, `pr_draft` and `pr_conflicting` move a task only where declared; the actor reads the work a merged task still has (its Modified Files, and the forge's pushed branches under `[board.actor] branches`), which holds `pr_merged_unfinished`. The actor's series, on the `/metrics` of the process that runs it, are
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
`deliver`, `review_fix`; a resumed task continues in the phase it left), under the task's `size` and `effort`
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
between the events of the `harness`, `in-progress`, `build`, `deliver`, `review-fix` and `qa` machines (and the tail to Review),
by the event before it, or `CLAIMED` for the claim; `starpulse_in_progress_review_seconds_total` adds those stays' seconds.
`starpulse_task_budget_total{kind,size,budget}` counts each task once, at the move that first takes it from the working lane
to review or done: `budget` is `within` or `over` the `[board.time_budgets]` minutes of its kind and size, by all its
working-lane seconds till then, or `none` for a cell with no budget. A park is no such move. Nothing is backfilled.
`starpulse_task_attention_total{step}` counts each entry into the attention lane by the delivery step the task was in:
`review` from the review lane, the last `machine:state` of the `deliver`, `pull-request` or `ci` machine from the
working lane, else `(none)`. `starpulse_task_reached_total{flow,state}` counts, as a task reaches done, each state of
those machines it reached since its last done. Nothing is backfilled.
The open tasks are also exported one series each, labelled `task` and `lane` as `starpulse_alert_owner_task` is, so a task that is Done or
Archived has none: `starpulse_board_task_info{task,lane,title,gate,held_by_person,waiting_on}` (1; a table joins the rest to it on `task`),
`starpulse_board_task_{wait_seconds,age_seconds,waiting_depth,open_dependencies,dead_dependencies,downstream_points,waiting_behind,deepest_chain,sessions}`
(seconds in the lane, seconds since the task first entered the working lane, open dependencies down to a root, a Waiting task's open and
missing dependencies, the size points of the longest chain behind an attention task (3 when unsized), the Waiting tasks and the
longest chain behind a task with no open dependency, and the sessions ever pinned) and `starpulse_board_task_{backward_moves,rework_moves}`
(moves to an earlier lane, and send-backs out of Review or Done, in the trailing 30 days).
`starpulse_autopilot_enabled` (0/1), `starpulse_autopilot_switch_changed_timestamp_seconds` (when the `scheduler_settings.enabled`
switch was last written), `starpulse_autopilot_runs_total`, `starpulse_autopilot_run_seconds` and the `starpulse_autopilot_run_peak_{cpu,memory}_percent` histograms (each ended run, by `tier`, `points` and `outcome`) and
`starpulse_autopilot_decisions_total{verdict="admitted|refused"}` (verdicts the loop has logged, kept in the store), `starpulse_autopilot_held_starts{verb}` (session starts
waiting for room) and `starpulse_autopilot_held_start_since_timestamp_seconds{task,verb}`
(when each was first refused), and `starpulse_autopilot_sampled_timestamp_seconds` (the last capacity sample; no series before the first) read the store on each scrape.

The modules an adapter may import. A context package exports exactly the names in its `__all__`; a `runtime` module
is public for the names listed on its context package's page, `public-surface/<package>.md`; a new module is listed on that page, never here.

### Moved in 0.y

Release 0.y deleted the top-level facade modules and the `_internal` package; a context's package is its public path. Update each import as the table says. `python -m starpulse.claude_code` is now `python -m starpulse.runtime.claude_code`. The `starpulse.board_feed` logger is now `starpulse.board.model.board_feed`. `python -m starpulse.mermaid_import` is `python -m starpulse.machine_engine.adapters.mermaid_import`.

`starpulse.github.adapters.outbound.facts` (`SUBJECT_PATHS`, `dig`) is deleted: a consumer that needs where a GitHub payload names its subject reads the payload itself.

| Old path | New path |
| --- | --- |
| `starpulse.adapter_kit` (the kit) | `starpulse.runtime.adapter_kit` |
| `starpulse.adapter_kit` (`WriteInstance`, `write_instance`) | `starpulse.runtime.write_instance` |
| `starpulse.board_feed` | `starpulse.board` |
| `starpulse.config` (`Config`, `ConfigError`, `load`, `runs_adapter`) | `starpulse.runtime.config` |
| `starpulse.config` (`restarts_serve`) | `starpulse.runtime.closure` |
| `starpulse.config` (`CommitKeys`) | `starpulse.board` |
| `starpulse.config` (`RunsInstance`) | `starpulse.runs` |
| `starpulse.conformance` | `starpulse.machine_engine` |
| `starpulse.machine_definition` | `starpulse.machine_engine` |
| `starpulse.mermaid_import` | `starpulse.machine_engine` |
| `starpulse.snapshot` | `starpulse.machine_engine` |
| `starpulse.flow_metrics` | `starpulse.history` |
| `starpulse.metrics` | `starpulse.history` |
| `starpulse.harnesses` | `starpulse.harness` |
| `starpulse.otlp` | `starpulse.harness` |
| `starpulse.harness_telemetry` | `starpulse.harness` |
| `starpulse.claude_code` | `starpulse.runtime.claude_code` |
| `starpulse._internal.*` | not public; use the context packages above |

Release note: `POST /graphql`, its schema `starpulse/schemas/tasks.graphql` and `starpulse.cli.agent_wire.graphql` are removed. A client reads the REST resources that `GET /api/openapi` lists (`/api/tasks`, `/api/tasks/{id}`, `/api/board`, `/api/jobs`, `/api/scheduler`, `/api/health`) and follows changes by asking the same read with `Accept: text/event-stream`.

Release note: `board_search` has no built-in search address and no longer reads `MEMORY_SEARCH_URL`: set `task_search_url` in the config, or the tool is not listed.

Release note: the in-memory events stream fake moved out of the event log package to `starpulse.testing.memory_stream`; an adapter test that imports the old path must change it.

Release note: the board seam is gone and `native` is StarPulse's only board. `starpulse.board` no longer exports `Board`, `DEFAULT_TYPE` or the writer, reader, task, milestone and doc protocols (`MoveWriter`, `TaskEditor`, `DocCreator` and the rest); a consumer types against `NativeBoard`, whose methods keep each callable's name and signature. `starpulse.board.adapters.native.board(settings, base)` is `NativeBoard(settings, base)`, the seam module is now `starpulse.board.model.writes` and holds only `Written`, `LaneRequest` and the write constants, and `Config.board_type` is deleted. The adapter kit's `refusing` is `NullBoard`, a board that holds no tasks. The admin record's `Board` schema in the OpenAPI document is now `BoardKeeps`, its fields unchanged. An adapter or consumer that implemented or built a `Board` must change it; no board type other than the native one has been supported since the `[board] type` key was deprecated.

Release note: the GitHub polling adapter moved from `starpulse.pulls.adapters.outbound.github` to `starpulse.github.adapters.outbound.github`; a consumer that imports the old path must change it.
Release note: four modules left this list and are no longer public: the GitHub events port, the GitHub events and delivery models, and the views spend response. An adapter or consumer that imports one has no compatibility promise for it.

Release note: the board tools and CLI verbs call `/api/v1`, and a tool takes its fields: a list takes `filter`,
`pageSize` and `pageToken`; `board_edit` sends the `etag` it read in place of `base`; `move_to` is `moveTo` and
`request_key` is `requestId`; `changes.archived` goes alone; `board_batch` sends `creates` and `patches` as two
all-or-nothing requests; a refusal prints its cause and message. A session holding an older tool list lists the tools again.

## Board types

A task carries an optional `type`, a free string the board gives no meaning: `starpulse` ships no built-in names.
`[board] types` in the config file (the native board's `types` setting) is an optional list of the names it may take.
With the list declared, a write that sets a type outside it is refused with the list in the reason, whichever writer
makes it: `board_create` and `board_edit`, the page, `POST /api/tasks`, `POST /api/tasks/batch` and `PATCH /api/tasks/{id}`; a task whose type is
unchanged is not refused, so narrowing the list never blocks an edit to a task already of another type. With no list,
any non-empty string lands. A task query filtered by `type` keeps only the tasks of that type, and each task the board
reports carries its `type` (empty when it has none).

## Board guards

`[[board.guards]]` in the config file (the native board's `guards` setting) declares record-level rules every task write
must satisfy, whichever writer makes it: `board_edit` and the other board tools, the page, and a workflow.
They are enforced where the native board lands a task write, so a move from a tool and the same move from the page
meet the same rule and are refused with the same `reason` and `skill`, and nothing is written. The `warn_actors` setting
(a list of actors, empty by default) is the one exception: a move by an actor it lists that breaks a lane rule (`on` with
`to` or `from`) lands, and the answer carries `"ok": true` and `warnings`, the `reason` of each rule it broke. A `write`
or `create` rule still refuses that actor. `GET /api/tasks/{id}/moves` carries the board's guarded verdict on every lane for one task, that
actor's with the same rules as `warnings` (`reason`, `skill` each); the stream's snapshot leaves its `moves` unguarded
(judging every card each cycle costs seconds), and the task's Detail carries none. The kanban calls the route when a
card is dragged, dropped or opened, and lists the warnings in a confirm box before it posts the move; Cancel writes
nothing.
`[[board.entry]]` declares what entering a lane does to a task, for every writer: `{ lane, set }` fills the front matter
fields the task holds none of, with `{ matrix = true }` (`model` and `effort` from `[board.default_profiles]` by the
task's `kind-*` and `size-*` labels), before the lane's rules judge the write. A criterion opening `Operator approved the render:` lifts a `standard` cell to `deep`, `high`; an edit adding it in a lane with an entry effect re-fills a task still on its plain cell. A board with no rules accepts every write it accepted
before, and a rule it cannot read (an unknown key or primitive, a missing `reason`, a bad pattern) is a startup error
naming `guards[N]`.

Release note: guards were `[[board.rules]]`. A config that still has that table is refused at startup with an error naming
`[[board.guards]]`; rename the table, nothing else changes. Every entry path is judged by the same enforcement point: the
config file's table, the task write verbs, the page, and `POST /api/tasks`, `POST /api/tasks/batch` and `PATCH /api/tasks/{id}`.

A rule is a table of:

| Key | Holds |
|---|---|
| `on` | which writes it judges: `{ to, from }` (a write that enters `to`, from one of `from` when given; either is a state name or a list), `{ to, from, while = true }` (also a write that leaves the task in a `to` state), `{ write = true }` (every write, create and archive included) or `{ create = true }` (a create only; an edit, move or archive is never judged) |
| `require` | one primitive the task as it will be after the write must satisfy |
| `reason` | the refusal text the CLI and the page show (required) |
| `skill` | the skill that satisfies the rule, carried with the refusal (optional) |
| `unless_actor` | actors the rule does not judge: `operator`, `agent` or `<instance>/<workflow>` as a machine's `writers` spell them (optional) |

A primitive is a one-key table naming its kind (`require = { label = { contains = "adr-needed" } }`); the table gives
the value under that key:

| Primitive | Value under the key | Holds when |
|---|---|---|
| `field` | `{ field = "references", matches = "/pull/\\d+$", in = [...], min = 1 }` | a scalar or list front matter field has at least `min` (default 1) items that match the pattern and are in the set; one of `matches`, `in` or `min` is required |
| `label` | `{ contains = "adr-needed" }`, `{ starts_with = "board-lint-" }` or `{ prefix = "size-", in = [1, 2, 3, 5, 8] }` | the task has the label, has a label that starts with the text, or has a label with the prefix and every such label is the prefix and a value of `in` |
| `section` | `{ heading = "Needs attention", nonempty = true }` or `{ heading = "Needs attention", not_matching = "\\bTASK-\\d+\\b", except_self = true }` | the body has a `## <heading>` section (up to the next `##`); with `nonempty` it is not blank; with `not_matching` its text, an absent section's counting as empty, does not match, `except_self` first dropping the task's own id and `except_in = ["Done"]` passing a match that names a task in one of those states |
| `dependencies` | `{ all_in = ["Done"] }` | every task in `dependencies` is archived or in one of the named states; a dependency with no task file is neither, and no dependencies holds |
| `checklist` | `{ sections = ["acceptance_criteria", "definition_of_done"], all_checked = true }` or `{ sections = ["acceptance_criteria"], min_items = 3 }` | every item of the named lists is checked (an empty or absent list holds), and/or the named lists hold at least `min_items` items between them; `all_checked` and `min_items` combine |
| `unique` | `{ field = "source" }` | no other open task (under `tasks/`, not in the Done state) holds a value the task's scalar or list front matter `field` holds; a task with no value holds. A task's own id is not another task |
| `names_ids` | `{ from = "dependencies", matches = "TASK-\\d+", in = "source" }` | every match of the pattern in the values of front matter field `from` is also a match in the values of field `in` of `named` (optional, default the `matches` pattern), compared without regard to case; a `from` with no match holds, and a refusal names the IDs left out |
| `retained` | `{ region = "acceptance_criteria", matches = "^- \\[[xX]\\] " }` | every line of the region that matches the pattern before the write (a checked criterion) is still there, unedited, after it; a create holds |
| `no_implied_dependency` | `{}` | no dependency the write adds is already reached through another entry of `dependencies` (through the dependencies of the tasks it names, `TASK-N#K` counting as `TASK-N`); an edge recorded earlier is not judged |
| `no_added_dependency` | `{labelled}` | no dependency the write adds names an open task carrying the label `labelled`, or, for a label that names a typed field (`kind-decide`), holding that value in the field (`TASK-N#K` counting as `TASK-N`); an edge recorded earlier is not judged |
| `pull_proof` | `{ region = "comments", matches = "^Merge proof" }` | each pull request URL in `references` is named by a line of the region (`region` defaults to `comments`) that the pattern selects: by its URL, by `owner/repo#N` or `repo#N`, or by a bare `#N` when no other cited pull request has that number; a task citing none holds |
| `matrix_profile` | `{}` | the task's `model` and `effort` are the ones the board's `default_profiles` give its `kind` and `size` fields; a task lacking either field, or a cell, holds. A criterion opening `Operator approved the render:` lifts a `standard` cell to `deep`, `high` (see `[[board.entry]]`); no other lift is expressed |
| `before` | `{ section = { heading = "Needs attention", not_matching = "\\?" } }`, any primitive | the task as it was before the write satisfies the nested primitive; a create had no earlier task, so it holds |
| `body` | `{ region = "description", matches = "AGENTS\\.md\\b" }` | the regular expression is found in the body, or in one region of it (`description`, `plan`, `acceptance_criteria`, `definition_of_done`, `final_summary`, each between its `<!-- ...:BEGIN -->` and `:END -->` markers); an absent region holds nothing |
| `block` | `{ heading = "Start Criteria", key = "start_criteria" }` | the section under the `## ` heading holds a fenced `yaml` block that parses to a mapping whose `key` is a non-empty list; an absent section, fence or list fails |
| `readable` | `{ headings = [{ name = "Outcome", max_sentences = 1 }, { name = "Terms", optional = true }, { name = "Scope", no_paths = true }], commands = ["uv run", "git"], max_paths_per_sentence = 2, blast_radius = { heading = "Blast Radius", stops = "Stop Conditions", rollback = "Rollback" } }` | the description (the `DESCRIPTION` region, else the body) opens with its first `## ` heading and holds the `headings` in order, each required unless `optional`; in a section, a line starting with a `commands` prefix sits in a fenced block, the sentences number at most `max_sentences`, a `no_paths` section names no path, a path in prose sits in backticks, and no sentence names more than `max_paths_per_sentence` paths; the `blast_radius` section opens with `reach N · data N · undo N · detect N. <sentence>`, N 0 to 3, an axis at `stop_at` (default 3) or more is named in a `stops` section line, and `undo` at `rollback_at` (default 2) or more needs the `rollback` section. `board_written` lists `## ` headings the board writes (`Needs attention`, `Start Criteria`), which are stripped before the older-description comparison and the judging, in any position. The refusal is the rule's `reason`, a colon and the first broken rule with its line in the description |
| `qa_verdict` | any table, ignored | retired: it loads, so a policy chain that once named it still replays, and never holds |
| `pulls_linked` | `{}` | the task has a `delivers` link to a pull request, whatever its `references` say; a task with none, or only `cites` links, fails. It reads the links, never GitHub or the PR store |
| `pulls_ready` | `{}` or `{added: true}` | `added: true` judges only the pull request URLs the write adds to `references` over the task's earlier ones, so an earlier red one never refuses a ready addition; otherwise every pull request URL in `references` is in the PR store and is either merged, whatever its `checks`, or open and not a draft with a `passed` checks verdict (a pull request closed without merging is skipped while another cited one is not closed, and fails only when every cited one is closed); a task citing none holds. A pull request the store lacks, or a board not yet started, fails the rule; `starpulse pull show OWNER/NAME#N` tells which cause refused it. Only a URL of the form `https://github.com/OWNER/NAME/pull/N` counts as a citation: one with a suffix such as `/files` or `#fragment` is not read. It reads the pull request's verdict record, never GitHub, so the standing verdict leaves it out; a pull request no event has judged reads as pending checks |
| `pulls_failing` | `{}` or `{delivered: true}` | some pull request URL in `references` has a verdict record that is `open` with a `failed` checks verdict, settled or not; a task citing none, or only pending, passing or merged ones, fails. `delivered: true` judges only the pull requests the task delivers, never one it only cites |
| `pulls_merged` | `{}` | some pull request the task links with the `delivers` role has a verdict record whose state is `merged`; a task delivering none, or only open, closed or unstored ones, fails, and a pull request it only `cites` never counts. It reads the store, never GitHub |
| `pulls_clear` | `{}` | every pull request URL in `references` is in the PR store and either `merged` or has no unresolved review thread and a `mergeable` conflict verdict (an open `conflicted` or `unknown` one fails: a new head's conflict verdict is unknown until the forge adapter answers for it); a closed unmerged one is skipped while another cited one is not closed, as in `pulls_ready`; a task citing none holds. It reads the verdict record, never GitHub; the standing verdict leaves it out. Paired with `pulls_ready` on `to = "Review"`, a ready pull request with a finding is refused and the task actor hands the holder the refusal through the `REVIEW_REFUSED` machine event |
| `lens_verdict` | `{ machine = "qa", state = "ui", started = "UI_STARTED", passed = "LENS_PASSED", matches = "Operator approved the render:" }` | a qa lens ran on the task and gave no pass, with no checked criterion carrying the evidence: the rule holds when a checked `- [x]` line of the task body matches `matches` (a regular expression), when the task's row on `machine` records no `started` event (the lens was never launched, so nothing it judges changed), or when its last `passed` event, recorded while the round stood at `state` (or its `_dirty` wait), or its last `repassed` event (a pass recorded after the round closed, at any state), follows the last `started` one. A task with no row on `machine` holds. `repassed` is optional and the other five keys are required; it reads the qa machine's row, never GitHub or a pull request. The standing verdict a task's Detail and moves carry judges it too, reading that row again on each read, so a lens step shows on the next one |
| `archive_cited` | `{ prefixes = ["Archive requested:", "Archived:"], exempt = ["done"] }` | the task's last comment is not an archive comment (one starting with a `prefixes` entry), the task's state is in `exempt`, or it cites no pull request that is open or merged; otherwise no cited pull request is merged and text follows the prefix. Both keys are required, and the retired `superseded` and `obsolete` keys are ignored; it reads the store, never GitHub |
| `all_of`, `any_of`, `exactly_one`, `none_of` | a non-empty list of primitives | all, at least one, exactly one or none of them hold |

`readable` counts and prefix-matches; it judges no meaning. Its blind spots: a command outside the `commands` prefix list
passes; a path is a token with two or more slashes, a leading `/`, `.` or `~`, or a file extension, so `docs/specs` and
`and/or` pass; a sentence count cannot tell a summary from a second sentence; a well-formed `Blast Radius` with a wrong
score passes. Each board task also carries the rules' standing verdict as `readable` on its snapshot, feed and
`task show` record: empty when its description reads well (or the task is settled), else the first broken rule with
its line, so a page can badge a description written before the rules without refusing it until its next edit.

A task has three write paths: `POST /api/tasks` creates it, `PATCH /api/tasks/{id}` changes or archives it (`changes.archived`) and `POST /api/tasks/batch` carries `{creates, patches, request_key}`, at most 25 of each and at least one in
all (every create names its `kind` and `size`, else 422), answering 200 with `{creates, patches}`, one result per item in order. The creates are filed first, in one write
transaction under one write lock with a savepoint each, so a refused one leaves the others filed; a create's
`dependsOnNew` lists the positions of earlier creates it waits on, each below its own, and is refused naming a position
whose create was refused. Each `blocks` and `claim` runs after that commit. The patches then run as
`PATCH /api/tasks/{id}` does, in a second write transaction under one write lock with a savepoint each, so a refused
one leaves the others written and a later one reads what an earlier one wrote; a park's holder is told after it commits. A single `POST /api/tasks` is filed the same way, as a list of one. A create sent again is known by what was
stored, so a restart between the two sends files nothing: a task the same `session` filed under the same title in the last
hour that already waits on every task its `dependsOnNew` names answers it, then its `blocks` and `claim` run, and a doc create (`POST /api/docs`) answers the doc of the same title
and owner filed in the last hour, whoever filed it. One archived since is not answered (a Done task is), two creates of
one batch are never matched to each other. Any other task create, with a `session` or none, alone or in a batch, whose `title` and `description` equal those of a task neither Done nor archived answers 409 `open_twin`, naming that task. A `PATCH` sends only the changed fields, each with the value read in `base`, and what it does follows from the field:
`dependencies`, `ask` or `startCriteria` alone with no `base` parks; `status` of the working or ready lane with `reason`
reopens a Done task (into the ready lane when a pull request of it is open, else the working lane, whichever the patch
names); `frozen` (`{reason}` or `null`) freezes or unfreezes; `archived: false` restores; `completed: true`
completes; `retired: true` retires; `assignee` is refused, since `POST /api/tasks/{id}/start` pins the session it starts. A change the board's rules refuse answers 409 with the
reason, the task actor moves the lane after the answer, and `PUT` on a task answers 405.

A write names its actor, which `unless_actor` matches. `POST /api/tasks`, `POST /api/tasks/batch` and `PATCH /api/tasks/{id}`
take an optional `actor`, `session` and `harness`, each non-empty text (anything else is a 400). Every write parses its body through the request model of its route, so a body that is not a JSON object, names a key the route does not take or holds a field of the wrong type is a 400 `invalid request: <field>: <reason>` for its first fault, a key the route does not take before any other. The page names
`operator`; `starpulse` verbs name `agent`, their session and their harness. A write naming no actor is `agent` when it
names a session and `anonymous` when it names none, never `operator`, so an unnamed write is not judged as the
operator's. The write's `board:lanes` row carries all three.

Every task, doc, milestone, machine and policy row holds `created_by` and `updated_by`: `operator`, `<harness>:<session>`, a
workflow's actor name, or `anonymous`. A task write names its writer in its body, as above; every other write names it in the
`X-StarPulse-Writer` header (`operator` or `<harness>:<session>`), which the page and `agent_wire` send, and a request without it
is recorded `anonymous`. A write no request makes (an import, a scan, the task actor's own) leaves `updated_by` empty, and
`created_by` empty unless it passes one, as a policy's filed task does. A row older than these columns holds neither.

`POST /api/tasks/{id}/start` takes an optional `actor` and calls a board writer's
`assign` with it only when named. It answers `{task, at}` before the session launches: the task actor launches it outside the request and pins it as the task's holder, so no second write claims the task, and the session's link reaches callers as that dispatch. A launch that fails parks the task with the reason.

The `assignee` filter of the task list, in `GET /api/tasks`, keeps the tasks a session holds under
any id the harness knows it by (its session id, bridge id or Remote Control URL). `POST /api/tasks/{id}/restart` takes an
empty object and restarts the session holding the task: it comments a `Restart checkpoint` as the holder, ends the session's
process and runs `[bridge] resume` under the same session id, with `{why}` reading `restart`. It answers
`{task, session, checkpoint, cwd}`; 409 before anything is written when no running session holds the task, the session is
mid-turn or running a background shell, or `start_sessions` is false. It checks the session again after the checkpoint: one that
ended or turned busy since is left alone, with a 409 and a `Not restarted:` comment. 502 when the process does not stop or resume. Only
Claude Code sessions are restarted: Cursor Agent keeps no process registry.

A task, doc and milestone answer with `id` (its UUID, never changed by a rename), `key` (the handle it is filed under) and `aliases` (its retired keys). Every `{id}` path (`/api/task/{id}`, `/api/tasks/{id}`, `/api/docs/{id}`,
`/api/milestones/{id}`) takes the UUID, the key or an alias. A Task read is the exception: its `id` stays the key, the name every board page draws, so a tab on an older bundle never shows a UUID on a card; its UUID is `uuid`.
`GET /api/docs/{id}` and `GET /api/milestones/{id}` answer the item itself, with no `doc` or `milestone` wrapper; a doc write (`POST` create, `PATCH`, `DELETE`) or milestone write (`POST` create, `PATCH`, `DELETE`) answers `{accepted, id, key}`, and the OpenAPI document declares both.

The OpenAPI document is generated from the routes and not tracked, and lists every JSON route. `/api/openapi`, `/metrics` and `/swagger` are served but are no JSON API route, so the document does not name them. `GET` and `PUT /api/admin` and `/api/harnesses`, `GET /api/doctor`, `GET /api/health`, `GET /api/board`, `GET /api/scheduler` and `GET /api/sessions` answer the models the document declares for them.

A task's pull request link is keyed by the task's UUID (`task_links`, events `link-written` and `link-removed` on the
`task-link` stream), so a renamed task keeps its links. No HTTP route writes or removes one. A session publishes a
`link-requested` CloudEvent to the bridge's ingest, whose data names the `task`, the `session` and `harness` asking, a `role`
(`delivers` or `cites`) and exactly one of `ref` (`change:<adapter>:<id>`) and `url`, which the configured forge turns into a
`ref`. The task actor writes it only for the session that holds the task, and answers `link-written` or `link-refused` on
`starpulse.<board>.task.<uuid>.<event>`, naming the request. A refusal carries its `reason`: `not-holder`, `unrecognised-url`,
`unknown-adapter`, `delivered-elsewhere`, `pull-missing`, `pull-merged`, `pull-unreadable`, `unknown-task`, `links-moved`, `no-such-link` or `invalid-request`. A pull request GitHub does not know is refused `pull-missing`, and a merged one asked for as `delivers` is refused `pull-merged`: a merged one is linked only as `cites` (the pull store answers; GitHub is read for a pull request the store lacks, and a failed read is `pull-unreadable`). A link already stored for a pull request that may still be linked is answered
`link-written` and writes nothing. A `delivers` ask for a pull request another task delivers is refused `delivered-elsewhere`, unless the pull request's head branch names the asking task and no running session holds the other one: its link is then removed and the asking task's written. `starpulse.bridge.link_ask.ask` publishes an ask and waits for its answer. The holder removes a link the same way with a `link-unrequested` CloudEvent of the same data (`link_ask.unlink`), answered `link-removed`, or `link-refused` with `no-such-link` for a link the task lacks.

A hand-started session takes its task the same way: `agent-cmd start` publishes a `start-requested` CloudEvent whose data
names the `task` and the `session` (its harness id), which the ingest appends to `task:intents`. The task actor adopts the
session as the task's holder once the harness confirms it live, replacing a holder the harness no longer confirms, and answers
`start-adopted` on `starpulse.<board>.task.<uuid>.<event>`, naming the request. It answers `start-refused` with an `error`
when a live session holds the task, the task is frozen or unknown, the harness does not confirm the session, or the board
refuses the write that makes the session the holder; `start-adopted` means the task already names it. A resent
intent is adopted once the holder's session ended. `starpulse.bridge.link_ask.start` publishes an intent and waits for its answer.

Whether a task's session ends is the task actor's decision. The program that finds a session that looks ready to end
publishes a `session-end-requested` CloudEvent to the bridge's ingest, which appends it to `task:session-ends`
(`SessionEndRequest`). Its data fields are:

- `task`: the task key whose session it is.
- `idle`: a boolean, true for a finished turn or a bare shell and false while the session is mid-turn.
- `operator_at`: when the operator last wrote to the session, in epoch seconds; absent when they never did.

The task actor answers on `starpulse.<board>.task.<uuid>.<event>`, naming the `request` (the CloudEvent id):
`session-end`, or `session-keep` with its `reason`. It keeps a session whose task is in a lane outside `[bridge] end_lanes`,
is unknown or is frozen, one that is mid-turn, and one the operator wrote to under 30 minutes ago; the last answer also
carries `until`, the epoch seconds at which that window ends. The actor arms no timer for it: the sender signals again.
A signal appended while the actor was down gets no answer, and no answer means keep.
`starpulse.bridge.link_ask.session_end` publishes a signal and waits for its answer.

## Versioning

StarPulse is versioned `0.y.z` until its interfaces settle: a minor version can break the config file, the adapter
contract or the command line, and a patch release never does. Each release is a
[GitHub Release](https://github.com/trantor-org/starpulse/releases) whose notes list the pull requests it contains.
