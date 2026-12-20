# Compatibility

## Public surface

What a release keeps compatible; a minor `0.y` release may break it, and its notes say so. Everything else in the package is
internal and can change in any release.

- The `starpulse` command line: its verbs, their JSON output and their exit codes ([each verb](cli.md)). The task write
  verbs are `task create TITLE [--description --priority --impact --urgency --tier --kind --size --mode --milestone --model --effort --status --type --label --dependency --blocks
  --ac --reference --documentation --dod]`, which
  returns `{task}`; `task edit TASK [--title --type --priority --impact --urgency --tier --kind --size --mode --milestone --label --dependency --reference
  --documentation --modified-file --description --plan --reason --notes --append-notes --final-summary --ac --reword-ac
  --remove-ac --check-ac --uncheck-ac --dod --reword-dod --remove-dod --check-dod --uncheck-dod --comment --base]`,
  which returns
  `{task, changed}` and is refused whole (exit 1) when a field it changes is stale against its base;
  `task profile TASK PROFILE`, which returns `{task, profile, changed}`; `task archive TASK... [--reason]`, which archives
  every key in one batch of `PATCH` items and returns `{archived}`, or is refused (exit 1) with `{archived, refused}`
  when any key was refused, the others still archived (an agent's archive of an open task is a request the task actor carries out); `task restore TASK`, which returns `{task}` and is refused (exit 1) for a task that is open, not archived or
  whose file name is taken; `task retire TASK`, which returns `{task}` and is refused (exit 1) for a task that is open;
  `task retired TASK`, `--milestone` or `--ids` (a call giving none is a usage error), which returns `{tasks}`, each `{task, name, text}`, or `{task, dependencies}` with `--ids`; `task cold-done`, which returns `{tasks}`, every Done task past its hot day, newest first; `task complete TASK`, which returns `{task}` and is refused (exit 1) for a task that is not Done;
  `task park TASK`, which returns `{ok, task, to, assignee, reason, skill}` ([cli](cli.md)) and is refused (exit 1) with the reason and skill of the guard or rule that judged it; and
  `task checkpoint-ac TASK CRITERION EVIDENCE`, which returns `{task, criterion, changed}` and is refused (exit 1) for a
  criterion the task lacks. Each exits 0 on success, 1 refused, 2 usage, 3 when the board cannot write tasks and, for
  every verb but `create`, 4 for an unknown task.
- `starpulse import-history`, and the JSON Lines it reads: one `{event_id, task, lane, time}` object per line ([format](cli.md#importing-a-boards-history)).
- `starpulse migrate --revision --config FILE`, which prints one JSON line, `{store, revision}`, the schema revision the store records (null for a store that is missing or never migrated), reading the store only ([cli](cli.md)).
- The documented entry point `python -m starpulse`, the `starpulse` command line above.
- The documented entry point `python -m starpulse.views.adapters.inbound.fastapi_document`, which writes the OpenAPI
  document of every JSON route, not tracked, to `starpulse/schemas/openapi.json` in a source checkout.
- The documented entry point `python -m starpulse.runtime.claude_code`, which receives Claude Code's OTLP log
  exports and hooks.
- `starpulse reload`, which signals `serve`; the config key `reload_port` and the `claude_code` setting `port` load with a
  deprecation warning until release 0.7.0.
- The `spend` field of `GET /api/tasks/{id}` (`SpendPhase` in the OpenAPI document): the task's tokens by phase with the weighted total and
  norm flag (see [Connect sources](sources.md#report-each-tasks-spend-by-phase)).
- Task search by meaning is not a StarPulse surface: the `board_search` tool reads memory-search's task index. The task list's `completeTime` filter keeps the tasks completed at or after an instant; the `doneWithinDays` filter is removed, as are `phase`, `substate`, `skill`, `kind`, `impact`, `urgency`, `finishedDependencies`, `waitingForRoom`, `worked`, `criteria` and `sessionActivity` from a listed task, each still on `GET /api/tasks/{id}`.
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
  `schema` and `argv`, which the MCP server serves as tools ([cli.md](cli.md)),
  and the machine YAML with its JSON Schema (`machine.schema.json`).
- A machine state's optional `label` (the name a person reads, the id when absent) and `aliases` (names retired from the state that
  history still holds), which the `machine_lanes` board tool returns.
- A machine state's optional `role` key: `ready`, `waiting`, `working`, `review`, `attention` or `done`, each optional and
  a role no state declares answers none; a state flagged `initial` has that role already, and one flagged `final` has it unless it declares a role. `Compiled.roles` maps every state id to its role (`None` when it declares none) and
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
when the fact holds; the actor reads the work a merged task still has (its Modified Files, and the forge's pushed branches under `[board.actor] branches`), which holds `pr_merged_unfinished`. The actor's series on `GET /metrics` are
`starpulse_task_actor_refusals_total`, `starpulse_task_actor_latency_seconds`, `starpulse_task_actor_projection_seconds`,
`starpulse_task_actor_handoff_seconds`, `starpulse_task_merge_move_seconds`, `starpulse_task_park_release_seconds`, `starpulse_task_receipt_done_seconds`, `starpulse_task_actor_pin_held`,
`starpulse_task_actor_recovery_finished` and `starpulse_task_actor_merged_review_waiting`.
The board-flow series carry no task id: `starpulse_board_{lane_moves,created,followups,started,completed,reopens,sendbacks}_total{lane,type,kind,size}`
count each lane move when it is appended (`started` counts a task's first entry into In Progress, `completed` counts each entry into Done, `reopens` Done back to an open lane,
`sendbacks` Review back to work or Ready), `starpulse_board_{cycle,merge_latency,working,lead}_seconds{type,kind,size}`
are histograms observed at each entry into Done (first In Progress, last Review entry, time In Progress, and first lane entry to
Done), and `starpulse_board_open_tasks{lane,held_by_person,dependency_gated}`, `starpulse_board_waiting_depth_tasks{depth}`,
`starpulse_board_waiting_depth_max` and `starpulse_board_stale_waiting_tasks` count the open board at the scrape. The counters carry on across a worker replacement.
`starpulse_task_phase_seconds{phase,kind,size,effort,model}` is a histogram observed once when a task reaches Done: the
seconds it held the working lane since its last Done in each phase of the `[board] phase_machine` (`implement`, `qa`,
`deliver`, `review_fix`; a resumed task continues in the phase it left), under the task's `kind`, `size` and `effort`
fields and the `model` that spent most outside `qa`, each `unknown` when unrecorded. A board naming no phase machine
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
is public for the names listed here:

- `starpulse.board`: the board the server calls directly (`NativeBoard`, whose methods are the writes and reads of tasks, milestones and docs, `Written`, and the `NativeScan` scan), the feed the board places tasks on (`BoardFeed`, `BoardStore`, `Followed`, `Resumable`) and `CommitKeys`.
- `starpulse.contracts`: the board (a `BoardTask` carries `acceptance_criteria` with `acceptance_checked`, `pause_reason` and `notes` beside its `description`), machine-event, CloudEvent (`CloudEvent`, the ingest's and `starpulse event emit`'s model), run-event (`RunEvent`), lane-event (`LaneEvent`), verdict-event (`VerdictEvent`), bridge-message (`BridgeMessage`, the body of every message the NATS bridge publishes), runs (`Dag`, `RecentRun`) records, their JSON Schemas, `EVENT_STREAMS` (the record of each event log stream), `RunEventsSink` (where an adapter emits the run and workflow events it observes), and `NO_PROGRESS`, `SPENT_NUDGE` and `SPENT_RESUME` of `operator_ask`, the blocker openings of the task actor's no-progress asks, for a board rule that lets a wait replace one.
- The `Task` model in `starpulse/contracts/task.py`, internal to StarPulse and no adapter import, defines once every field a task's requests, Events, read-model rows and responses carry. `ALIASES` maps each name a surface gives a field other than its canonical one (a body's camel-case `finalSummary` is `final_summary`), and `tests/unit/contracts/test_task_model.py` fails when a surface names a field `Task` lacks or types one differently.
- `starpulse.event_log`: the database event log, whose entries readers consume from the events stream; [Build a consumer](consumers.md) shows a reader that keeps its place in its own consumer.
- `starpulse.history`: the history store, and placing a task's events on a machine.
- `starpulse.harness`: loading the harness file or a config in its shape and the tiers and efforts an agent profile names, and decoding Claude Code's OpenTelemetry log export.
- `starpulse.machine_engine`: loading and validating a machine and the `Registry` of guards and actions, replaying event traces (`conform`, `replay`, `runs`) against it, the paths and gate `bypasses` it generates, how it is described to the page and its workflows are named, and drafting one from a Mermaid state diagram (`draft_machine`).
- `starpulse.runs`: the runs instance a config file declares (`RunsInstance`).
- `starpulse.sessions`: what an agent session did: the Activity each tool call performed (`activities`, labels with no arguments).
- `starpulse.runtime.adapter_kit`: the test kit an adapter author runs against their work, and the helpers that serve it.
- `starpulse.runtime.ephemeral_board`: `ephemeral_board(seeds)`, which opens a task per `TaskSeed` on a scratch board and returns their records (`id`, `key`, `title`, `state`, `labels`, `description` and `criteria`) with the `WriteInstance` that wrote them, so a project tests against a board without a harness of its own; a record is read after the Board writer has folded every write sent through the instance.
- `starpulse.runtime.write_instance`: `write_instance(base)`, which serves the write routes over the board a config file names so a test writes tasks through StarPulse (`WriteInstance.create`, `.edit` and `.read` send to the write and read routes).
- `starpulse.runtime.config`: loading the config file and the runs adapter a `type` names.
- `starpulse.runtime.rehearse`: `stop(server)`, which kills a `serve` a tool started with `start_new_session=True` on a throwaway board, and every process it started, without waiting out a graceful shutdown.
- `starpulse.runtime.closure`: `restarts_serve` (whether a change to the raw tables needs `serve` itself restarted).
- `starpulse.runtime.machine_files`: `import_definitions(config, base, paths=None)` and `export_definitions(config, base, out)`, which activate machine definitions from files and write the active ones out, for a project that keeps them in its repository.
- `starpulse.runtime.nats_server`: `DEFAULT_PORT`, the port the bridge's NATS server listens on when `[bridge] port` names none, for a test that must pick another. `server_command(binary, port, store_dir, config_file=None)`, its command line, with `ensure_binary()` for the binary and `BridgeError` for a start that fails, for a test that starts a server of its own.
- `starpulse.runtime.placed`: `Placed(machines=None)`, a read model over a temporary database whose `put(task)` places a `BoardTask` and whose `draw(**settings)` returns the `BoardFeed`, for a test that serves or starts a board over placed tasks. The database lives in a `placed-<pid>-*` directory under the system temp directory, removed when the read model is collected or closed; a SIGTERM or SIGKILL skips that, so each new `Placed` first removes the directories whose process is gone.
- `starpulse.runtime.session_delivery`: `line_for(event)`, the line the bridge writes into a holding session for a delivered event, for a consumer that checks what a session reads.
- `starpulse.runtime.serve_events`: `await_event(port, board, after, left)`, the first `serve.ready` or `serve.crashed` event of a `serve` start at or after `after` (`READY` and `CRASHED` name them), for a deploy that waits on the start it made instead of polling `/api/health`.
- `starpulse.runtime.assembly`: `declared(config, base)`, the board, machines, domains and stored policy a config file declares, `documents(config, base)`, its machine documents as `put_policy` reads them, and `history_store(config, base, machines)`, the store `serve` records into, for a seeder that writes beside a running server.
- `starpulse.bridge.subjects`: `subject_for(board, entry)`, the subject the bridge publishes an event-log entry on, or `None`.
- `starpulse.bridge.subscriptions`: `parse_rules(table)`, the rules of each task kind from the `[bridge.subscriptions.<kind>]` tables, and `expand(board, templates, **values)`, their full subjects, for a consumer that checks its own subscription rules.
- `starpulse.bridge.delivery`: `Event`, the delivered event (`subject` and `payload`) that `line_for` renders.
- `starpulse.runtime.follow`: `follow(config, subject, durable, handler, stop, *, deliver, batch, concurrency, ack_wait_s, max_deliver, fetch_s, retry_s, started)`, which follows a subject of the change stream with a durable consumer and hands each batch of `Entry` (`subject`, `event_id`, `fields`) to `handler`, whose `Outcome` (`DONE`, `RETRY`, `DROP`) it acks, naks with a delay or terminates ([Follow a subject](consumers.md#follow-a-subject)).
- `starpulse.testing.follow`: `ScriptedFollow(entries)`, a `follow` that delivers scripted entries for a test of a consumer that needs no NATS server.
- `starpulse.bridge.ingest`: `Producer(url, board, token)`, which publishes a CloudEvent to the board's ingest stream, for a tool that sends its events through the queue; `post(event)` returns 201 once the stream holds it, 413 over the payload limit, 0 when the server is unreachable.
- `starpulse.intake.envelope`: `encode`, below, and `decode(raw)`, the CloudEvent of a message on the `intake` stream, for a consumer outside the package that pulls its own durable consumer.
- `starpulse.intake.port`: `Delivery(id, type, subject)`, a verified POST, for a test that builds a stream message with `envelope.encode(adapter, delivery, body, content_type)`.
- `starpulse.intake.declaration`: `Kept`, a mapping of each kept payload path or field to the reader that needs it, and `project(payload, kept)`, the payload cut to those paths, for a consumer that checks what an adapter keeps against what it reads.
- `starpulse.intake.stored`: `FIELDS`, the `data` fields the intake stores for each machine's events, and `STORED`, the same grouped by the adapter that feeds each machine, for a producer that checks the events it writes against them.
- `starpulse.github.model.keeps`: `KEEPS`, the payload paths the GitHub adapter keeps for each event type it accepts, for a consumer that checks the paths it reads against them.
- `starpulse.pulls.adapters.outbound.pulls`: `PullStore`, the store the webhook deliveries and lifecycle events save to.
- `starpulse.github.adapters.outbound.github`: `GitHubAdapter`, whose `change_ref(url)` names a GitHub pull request URL as the `change:<adapter>:<id>` reference a task link stores.
- `starpulse.views.adapters.inbound.fastapi_document`: `render()`, the OpenAPI document of every JSON route as JSON text, for a project that checks the routes its clients name against it.
- `starpulse.views.application.commands.policies`: `put_policy(request, name, documents, machines, registry)`, the write `PUT /api/policies/{name}` makes, for a project that checks each policy it declares writes over its own machine files.
- `starpulse.views.application.commands.tasks`: `create_task`, `patch_task` and `Onto`, the writes `POST /api/tasks` and `PATCH /api/tasks/{id}` make, for a test that checks a project's declared policy over those writes.
- `starpulse.actor.adapters.inbound.task_actor`: `ACTOR`, the writer name the task actor's moves and refusals carry, for a test that publishes as it.
- `starpulse.actor.adapters.inbound.actor_metrics`: `LOCK_BLOCKED_METRIC`, the series of the seconds callers wait on the task actor's lock, for a dashboard that checks the series it queries.
- `starpulse.cli.agent_subscribe`: `subscribed(session, subject, config=None)`, whether a session is subscribed to a subject, for a command that must not subscribe it twice, and `register(args, environ)`, which records a session's inbox in the local registry.
- `starpulse.cli.agent_wire`: `CliError`, `server_url(flag, environ)`, `auth(base)`, `get(base, path, timeout=10.0)`, `get_pages(base, path, params)`, `post(base, path, body)`, `patch(base, path, body)`, `delete(base, path, body=None)`, `put(base, path, body)` and `put_keyed(base, method, path, body)`, the server address, its credential headers, and the reads and writes a command or consumer makes on the server.
- `starpulse.board.model.markdown`: `render(record)`, a task record as markdown.
- `starpulse.board.model.plain_text`: `render(record, *, done)`, a task record as the plain-text page `task show --text` prints.
- `starpulse.board.model.view`: `read_lane(state, phase=None, *, archived=False, done=None)`, the lane a task reads in.
- `starpulse.machine_engine.model.board_lanes`: `lane_id(name)`, the lane id of a column name.
- `starpulse.sessions.identity`: `same_session(held, name)`, whether two names are one session.
- `starpulse.cli.lane_mcp`: `lane_server`, the lane MCP server, whose source a test reads for the `/api/` paths it names, for that check.
- `starpulse.views.adapters.outbound.request_durations`: `CALLERS`, the first-party client names `X-StarPulse-Client` carries, for a dashboard that checks it lists each.
- `starpulse.bridge.publisher`: `Publisher(url, stream, subjects)`, which creates a stream and publishes to it, for a test that needs a stream to consume; `Unavailable`, raised when NATS cannot take a publish.
- `starpulse.bridge.link_ask`: `ask(url, board, token, source, data)`, which publishes a `link-requested` ask and returns the task actor's answer event and data, `unlink(url, board, token, source, data)`, which publishes a `link-unrequested` ask and returns `link-removed` or `link-refused`, and `start(url, board, token, source, data)`, which publishes a `start-requested` intent and returns the answer, and `WAIT_S`, how long either waits for one.
- `starpulse.event_log.link_events`: `REFUSED`, the event name of a refused link ask.
- `starpulse.bridge.worker`: `run(log, publisher, board, subscriber, stop)`, the bridge loop, and `CHECKPOINT`, the name its log checkpoint is saved under, for a test that drives the bridge against its own server.
- `starpulse.bridge.consumers`: `Consumers(link, stream)`, whose `get(session)` reads a session's subscription, for that test.
- `starpulse.bridge.subscriber`: `Subscriber(board, rules, store, feed)`, which keeps each holding session's subscription from the log, for that test.
- `starpulse.testing`: `until(condition, within=)`, the one bounded wait a test makes on a condition, returning as soon as it holds, and `HANG_GUARD_S`, the bound it and a test's own waits keep.
- `starpulse.testing.contracts`: `created_size(body)`, `listed(query)` and `policy_names(document)`, which hold a client's create body, task-list query or policy document to what the server validates and raise `ValueError` when it would refuse.
- `starpulse.testing.declared_board`: `declared_board(base, host, bindings)`, the board `host/starpulse.toml` declares with the policy `bindings` as its rules, answering `create(body)` and `patch(path, body)` with the server's handlers and no HTTP, and `records()` of the tasks created.
- `starpulse.testing.event_log`: `migrated(url)`, `scratch_log(base)` (an event log over a migrated SQLite store) and `publish_machine_event(log, machine, event, actor=, task=, data=)`, which appends a machine event and returns its entry (inside `streamed()`).
- `starpulse.testing.history`: `lane_history(base, task, moves)`, a history store in which `task` entered each lane of `moves` (epoch seconds, lane id), for a test of a reader of a task's trajectory.
- `starpulse.testing.ingest`: `applying(nats, board, log, source=, token_env=, token=, machines=, actors=)`, which applies the board's ingest stream to a log for the block, and `pipeline_change(log, repository, pipeline)`, the entry the runs adapter logs for a Woodpecker pipeline.
- `starpulse.testing.machines`: `table(file)` (a machine's `place`, `target` and `moves`), `document(file)`, `shared_document(file)`, `lanes(file)` and `hidden(file)` of a Board machine, `digests(files)` and `active(config)`, the machine definitions a file holds and a store has active.
- `starpulse.testing.policies`: `fresh_config(base, host)` and `written(base, host, policies)`, which write policy documents over a fresh store holding the host's machine files, as an apply step does.
- `starpulse.testing.policy`: a declared board policy judged as the write path judges it: `policy(bindings)`, `guards(bindings)`, `refusal(guards, before, after, actor)`, `created_refusal(guards, front, body, board=)`, `filled(board, front)`, `broken(bindings, before, after, body)` (the reasons of the rules a write breaks), `standing(bindings, front, body, lane)`, `standing_without_markdown(bindings, front, lanes)`, `ask_text(happened, blocker, options, question)`, and `SPENT_NUDGE` and `SPENT_RESUME`.
- `starpulse.testing.review`: `review_after_push(base, config, bindings, conflict=, trail=, ...)`, the move of a task to Review judged by the policy's pull request rules over a native board and a migrated store.
- `starpulse.testing.served`: `served_board(base, tasks)` and `served_policies(base)`, a server over a native board of seeded task files (`LANES`), or over an empty board that takes policies, yielding `Served(address, settle)`.
- `starpulse.testing.sessions`: `registered_socket(base, sessions_dir, session)`, the inbox socket the bridge's registry holds for a session.
- `starpulse.testing.subjects`: `payload(entry)` and `token(value)`, the bridge's message body and subject token.
- `starpulse.testing.memory_stream`: `streamed()`, which gives every event log opened inside it an in-memory events stream fed from its own outbox, and `appended(log, stream)`, the entries of `stream` the log took, for a test that reads the log without a NATS server.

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

A package test pins this list and each module's names, so adding or removing one is a reviewed change.

Release note: `POST /graphql`, its schema `starpulse/schemas/tasks.graphql` and `starpulse.cli.agent_wire.graphql` are removed. A client reads the REST resources that `GET /api/openapi` lists (`/api/tasks`, `/api/tasks/{id}`, `/api/board`, `/api/jobs`, `/api/scheduler`, `/api/health`) and follows changes by asking the same read with `Accept: text/event-stream`.

Release note: the in-memory events stream fake moved out of the event log package to `starpulse.testing.memory_stream`; an adapter test that imports the old path must change it.

Release note: the board seam is gone and `native` is StarPulse's only board. `starpulse.board` no longer exports `Board`, `DEFAULT_TYPE` or the writer, reader, task, milestone and doc protocols (`MoveWriter`, `TaskEditor`, `DocCreator` and the rest); a consumer types against `NativeBoard`, whose methods keep each callable's name and signature. `starpulse.board.adapters.native.board(settings, base)` is `NativeBoard(settings, base)`, the seam module is now `starpulse.board.model.writes` and holds only `Written`, `LaneRequest` and the write constants, and `Config.board_type` is deleted. The adapter kit's `refusing` is `NullBoard`, a board that holds no tasks. The admin record's `Board` schema in the OpenAPI document is now `BoardKeeps`, its fields unchanged. An adapter or consumer that implemented or built a `Board` must change it; no board type other than the native one has been supported since the `[board] type` key was deprecated.

Release note: the GitHub polling adapter moved from `starpulse.pulls.adapters.outbound.github` to `starpulse.github.adapters.outbound.github`; a consumer that imports the old path must change it.
Release note: four modules left this list and are no longer public: the GitHub events port, the GitHub events and delivery models, and the views spend response. An adapter or consumer that imports one has no compatibility promise for it.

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
(judging every card each cycle costs seconds), and the task's `record` carries none. The kanban calls the route when a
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
| `pulls_failing` | `{}` | some pull request URL in `references` has a verdict record that is `open` with a `failed` checks verdict, settled or not; a task citing none, or only pending, passing or merged ones, fails |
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
`unknown-adapter`, `delivered-elsewhere`, `pull-missing`, `pull-merged`, `pull-unreadable`, `unknown-task`, `links-moved`, `no-such-link` or `invalid-request`. A pull request GitHub does not know or has merged is refused `pull-missing` or `pull-merged` (the pull store answers; GitHub is read for a pull request the store lacks, and a failed read is `pull-unreadable`). A link already stored for an unmerged pull request is answered
`link-written` and writes nothing. A `delivers` ask for a pull request another task delivers is refused `delivered-elsewhere`, unless the pull request's head branch names the asking task and no running session holds the other one: its link is then removed and the asking task's written. `starpulse.bridge.link_ask.ask` publishes an ask and waits for its answer. The holder removes a link the same way with a `link-unrequested` CloudEvent of the same data (`link_ask.unlink`), answered `link-removed`, or `link-refused` with `no-such-link` for a link the task lacks.

A hand-started session takes its task the same way: `agent-cmd start` publishes a `start-requested` CloudEvent whose data
names the `task` and the `session` (its harness id), which the ingest appends to `task:intents`. The task actor adopts the
session as the task's holder once the harness confirms it live, replacing a holder the harness no longer confirms, and answers
`start-adopted` on `starpulse.<board>.task.<uuid>.<event>`, naming the request. It answers `start-refused` with an `error`
when a live session holds the task, the task is frozen or unknown, the harness does not confirm the session, or the board
refuses the write that makes the session the holder; `start-adopted` means the task already names it. A resent
intent is adopted once the holder's session ended. `starpulse.bridge.link_ask.start` publishes an intent and waits for its answer.

## Versioning

StarPulse is versioned `0.y.z` until its interfaces settle: a minor version can break the config file, the adapter
contract or the command line, and a patch release never does. Each release is a
[GitHub Release](https://github.com/trantor-org/starpulse/releases) whose notes list the pull requests it contains.
