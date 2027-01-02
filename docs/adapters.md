# The native board

StarPulse serves its own Markdown board directly: the server, the page and the task actor call the `NativeBoard`
class's methods, with no board adapter contract between them, and a `[board]` table can no longer name an outside module.
`native` is the only board type, so the table sets no `type`. The runs and machine-events
contracts are unchanged (see the adapter-writing skill). Pluggable boards, a Jira or Linear board for example, are
withdrawn until a second tracker is planned (see ADR Pluggable boards are withdrawn).

The `starpulse.board.NativeBoard` the server holds says:

- which lifecycle machines the page draws (`machines`),
- how its tasks reach the page (`start`, which feeds each task as it changes, and `keys`, the task keys it
  recognizes),
- a `writer(task, status, actor)` for moves made on the page or by an agent (each task's `moves` may list the
  `writers` the machine declares per event), an `assign` for assignee changes, a `read`, `edit` and `archive` for the
  full task record and guarded edits and archives, a `restore(task)` that returns an archived task to
  the board (`PATCH /api/v1/tasks/{id}` with `archived: false`), and a `create(title, details)`
  that makes a task whole, in one write, in the board's starting lane or the lane a `status` detail names, with the
  details the page filled (description, priority, impact, urgency, labels, milestone, dependencies,
  acceptance criteria, type, references, documentation) and answers with its id
  (`POST /api/v1/tasks` for one, `POST /api/v1/tasks:batchCreate` for many),
- milestone records: `milestones()`, `read_milestone(id)`, `create_milestone(title, details)` (answering with the new
  id), `edit_milestone(id, changes)`, `archive_milestone(id, reason)`, which refuses a milestone holding an open task, and
  `restore_milestone(id)`, which a task leaving Done runs on its archived milestone (served by
  [`/api/v1/milestones`](endpoints/tasks.md)),
- and doc records the same way: `docs(type)` (every doc of a type, without bodies), `read_doc(id)`, `create_doc(title, details)`,
  `edit_doc(id, changes)`, `archive_doc(id, reason)` and `restore_doc(id, folder)` (served by
  [`/api/v1/docs`](endpoints/tasks.md)).

`serve` records every machine event (task- and run-keyed) and each Board lane change it
  places into StarPulse's own store (`machine_events`, the `board` machine for a lane change), and the page reads that
  store: a `NativeBoard` has no history of its own.

`starpulse.board.adapters.native.board`, which holds `NativeBoard`, holds a task only in its History (the `task` event stream) and writes no
task file: a move, assignee change, new task, edit or archive appends to that stream, and a task is read back for the task
view (priority, description, acceptance criteria, plan and notes) from it alone, on the board page, the
API and the `board_task` of a task as markdown. Nothing writes under the board's `tasks/`, `completed/` or
`archive/tasks/`. An archive appends `Archived` after a reason is added to
the task's comments; a restore returns the task to the board's tasks and never replaces a task there.
A task's state alone says it is archived: an archive moves a task that is not Done to the Board machine's final state, keeping the lane it left
as `previous`, and a restore returns it there. An archive of a Done task is refused until it is reopened. A Done task holds no archive time, whether
its History archived it while Done or before it got there. `archived_on` records when a task was archived. A Board with no final State leaves an
archived task in its lane: a task not Done with an archive time is archived there, and a restore returns it from that lane. An archive keeps no copy of the task's text: its row stays in `tasks`.
A new task numbers past every task the store holds, and a restore returns an archived task to the board without replacing one there.
An import keeps a file a client held the same way, accepting the same text again and refusing other text under a
kept number or a task still on the board.
Every task write is one append to the task's History: an edit applies all its changes and every comment it carries (one text
or a list, in order) at once, and a create also sets any further field an edit sets (`status`, `type`, `references`,
`documentation`, `plan`, `notes`) in the same write, refusing the whole create on a field it cannot set. Each write stamps
`updated_date`, and a create `created_date`, in UTC as `YYYY-MM-DD HH:MM`.
The `[board] task_file_name` setting is retired: a config that still sets it loads, and the setting does nothing.
A task's front matter `aliases` list holds the keys it was known by before. A lookup by an alias finds the task, a new id never
reuses one, and the feed holds one card for the task.
The `[board]` section accepts no hook key: a config that sets `holds`, `holds_labels`, `unfinished`, `unpublished`, `closed`,
`archived`, `frozen`, `halted`, `faulted`, `idle`, `released`, `alive`, `owned`, `returned`, `enqueued`, `parked`,
`entered`, `entered_labels`, `milestone_closed`, `validate` or `python_path` is refused at load, naming the key. A policy
(`PATCH /api/v1/policies/<name>`) binds the behavior a hook command used to perform.
With `[[board.guards]]` set, the board judges each task write against those rules first, as the actor that makes it, and
a rule broken refuses the write with its `reason` and `skill` (see Board guards in
[public-surface.md](public-surface.md)); the `edit`, `archive`, `create` and `assign` writers take that actor as a
keyword, `edit(task, changes, comment, actor="agent")`, which the server always passes on `edit`, `archive` and `create`
(`operator` when a request names none and carries no agent key); a `create` writer's `details` also carry `created_by`, who makes the task
(`operator`, `<harness>:<session>`, an actor name or `anonymous`), to stamp in it.
A task record also carries `start_criteria`: each start-gate entry of the task's Start Criteria field in the authored
form (`id`, `kind`, `expr`, and `status` `met` or `unmet` where the entry holds a `met` state), never evaluated; a Done
task's is empty. `startCriteria` carries every typed entry, `{id, kind, gate, subject, met, evidence}`: besides the
`event` waits a `task edit --start-criteria` writes, an `operator_answer` entry a park for the operator stores (met by
the answer comment) and a `check` entry of gate `stop` per item under `## Stop Conditions` in the task's description. A write replaces only the
entries of the kinds it carries, `[]` the event waits; a task edit, whose list is sent over the field as read, also removes each `event` or `milestone` wait kind the list leaves out, unless it holds only pushbacks; an edit whose new description names no stop condition drops the `check` stop entries. A write that replaces a met `operator_answer` entry must carry it exactly as held, or it is refused; a new ask still replaces it, keeping it as a `past_answer` entry (`id` `past-answer-<n>`, the question, ask and answer as they were) that no write can add or change and that `start_criteria` leaves out. A `rejected_finding` entry records a review finding (`subject`) rejected `by` someone for the reason in `evidence`; it is no condition, so `start_criteria` leaves it out too. A Waiting task waits on events: each `kind: event` entry names an event subject (`subject`), and the task actor releases the task on
the first event of any of them (see Serving). The `[board] criteria` key is still read and does nothing.
An acceptance criterion names its `proof`: the agent's `word` (checked with `board_check`), a machine `event` or the operator's `sign-off`. The task actor meets an open `event` criterion once every run of its `machine` the task delivers has posted `event` since the task last opened; a frozen task waits. For the `pull-request` machine the runs are the pull requests the task delivers, else every one it cites, and `PR_MERGED` also needs each merge on the default branch. A pull request closed unmerged holds these criteria, unless another of those runs, in its repository and from its head branch, merged onto the default branch. To keep a task from done until its work merges, bind `await_merge` (Serving, Task actor) rather than give it a `PR_MERGED` criterion: criteria name what its agent builds. A `sign-off` is met by the operator's approval, which names the criterion's number and text as read: an edit's `approve: {n, text}`, or `approvals`, a list of them, taken only from `operator`, or `answer.approves` of a recorded answer. Text that no longer matches is refused 409. A met or struck `event` or `sign-off` criterion is read with its `evidence` (`by`, `at`, `refs`, `citation`, `words`), which no write can set; a strike's `by` is the actor of the edit. No edit deletes a criterion that is no sign-off or rewords an open one, the operator's included; only the task actor is exempt. It is struck instead, `~~<its text>~~ <reason>`, and any new wording is a new item. The strike's `evidence` may send `to`, the criterion it went to (`{n}` on the same task, which rewrites it, or `{task, n}` on another, which holds it now; left out for one dropped), and the `citation` and `words` of the operator's approval. A read answers them with who struck it and when, and the page draws them as a Dropped, Rewritten or Moved tag. The task page draws what met a criterion under it, beside the Markdown link its text ends with, so end a sign-off's text with the link to what is approved. An event of any machine but `pull-request` reads `Waiting for the event`, then `Event arrived`, so its text says what happens.
Each open task in the snapshot carries `workable` and `workable_since` (`workable_since` in ISO 8601 text with its offset, null when not workable). A task is
not workable while a dependency has not ended (archived, or in a state the Board machine marks as an end) or while it is Waiting on an event its
Start Criteria name; a Waiting task with neither is workable. It is workable since the latest of when it entered its lane
and when each dependency was done.
A milestone is a row of `milestones` written in the transaction that appends its `milestone-created`,
`milestone-edited`, `milestone-archived` or `milestone-restored` event to the `milestone` stream; a new one takes the
next number past every row. The board reads and writes no milestone file: a file in `milestones/` or
`archive/milestones/` is ignored, and before the board is attached to its event log it holds no milestone and refuses
every milestone write. Its description is the stored prose, then the `## Outcome`, `## Spec`, `## ADRs` and `## Retro`
sections it fills.
The native board keeps docs in Backlog.md's format too: `docs/<folder>/doc-N - slug.md`, with the front matter `id`, `title`, `type`
(`specification`, `postmortem`, `other` or `reference`), `created_date` and `updated_date` and the doc's text after it.
The store's row of a `reference` holds its one target, a file path, a URL or another doc's UUID, which no other type
holds and no `create` or `edit` takes. A doc's task or milestone is set when it is filed and never changes. A
subfolder of `docs/` such as `specs/` is part of the doc's path and stays through every edit. The slug is the title
with `<>:"/\|?*` read as a space, `'(),` dropped and runs of space made `-`, its case kept. A new doc takes the next
number past every file in `docs/` and `archive/docs/`; an update rewrites only the front matter lines it changes (and
`updated_date`) and the body it is given, renames the file when the title changes, and writes nothing when it
changes nothing; an archive moves the file to `archive/docs/` under the same folder, and a restore moves it back
unchanged into the folder it names under `docs/` (the one it was archived from by default), never replacing a file
there.

Each entry of a task's `references` and `documentation` and of a milestone's `adrs` is also a document of that task or
milestone, changed in the transaction of the write that changes the list. A path, a URL or a doc's id is a `reference`
to it (an id to that doc's UUID), a task key a `reference` to the task's page, and a parent with an entry that is none
of these has one `other` document titled "References" that lists them. Their rows lie under `docs/listed/` and have no
file; the per-task and per-milestone document routes answer them and refuse to write them, and other reads of docs
leave them out. For a task's `reference` filed or edited through those routes to a pull request's URL, the server asks
the task actor to link the task to that pull request (`task:cite-requests`); a server with no task actor links nothing,
and neither does an entry added to a list.

The native board's task `edit` appends every field of Backlog.md's task record and only the one it is given: the front
matter's `title`, `type`, `status` (spelled as the board's lane), `priority`, `impact`, `urgency` (each `low`, `medium` or `high`, or empty), `milestone`, assignee (`model` and `effort`),
`labels`, `dependencies`, `references`, `documentation` and `modifiedFiles` (an empty one of the last three leaves its
key out), and the body's description, plan, notes, final summary and acceptance criteria (an item
with its `n` keeps it, one without takes the next after the highest `n` given, so a list given without numbers is
numbered from 1). `appendNotes` adds a line to the end of the notes, a non-blank
`comment` adds a comment, and `read` returns the comments as `{created, text}`, which an edit cannot set.
`starpulse.board.adapters.native.scan` is the one-shot scan of the legacy task files: no directory watch runs (the `interval` setting is retired). It puts every task in the team named by its `config.yml`'s
`project_name` (a project that sets none is refused, so no task lands in a default team), takes
the machine from the project's own statuses (any lane reaches any other, unless `machine` names a machine file
whose states are those lanes and whose `writers` reserve a move to an actor, such as `operator`). The native board
constructs no scan: each task is its History, the feed reads it from the History store's read model, and its writer
lands the moves, so a restart has no saved Board or file fingerprints to resume.

## Your own adapter

An adapter of your own is a separate program. It runs as its own process and sends events by command
(`starpulse event emit`) or by HTTP (an intake route that `GET /api/openapi` describes), and never imports StarPulse or
its adapter kit ([Connect sources](sources.md#post-machine-events-as-cloudevents)). The rest of this section is about the
adapters StarPulse ships.

## Run and workflow events

A runs adapter reports the changes it observes, not whole workflow lists. Its sink (`RunEventsSink`) takes two kinds of event through `emit`, each a `RunEvent` without its `instance`, which the sink adds:

- A run event (`StepStarted` or `StepFinished`, with `run_id` and `status`, and `step` and `depends` when it is a step's) carries each fact a Jobs row draws that the adapter knows: `task`, `pr`, `commit`, `attempt`, `failure`, `url`, `raw` (the engine's own status), `params` and, for a step, `started`.
- A workflow event (`WorkflowDeclared`, which sets what it carries and resets the rest, or `WorkflowChanged`, which sets only what it carries) names the workflow, no run, and carries `schedule`, `pool`, `rerun` and `start_url`.

`emit` appends the event to the Run History in the transaction that publishes it to `runs:events`, so an event the stream holds is one the history holds. It is true when the store took the event and false when it did not: the adapter then keeps what it last emitted, shows the error with `set_error`, and emits the change again on its next reading of that workflow: the systemd and GitHub Actions adapters ask the resync follower for that reading, which lists again after its gap, and the Temporal adapter waits for its next resync signal. Its event id comes from the event's content, so one emitted twice is kept once, and an event that would leave every row of the read model as it is appends nothing, so an adapter's reading that says nothing new writes nothing. The adapter adds no re-poll to catch what it missed.

The systemd, Temporal, GitHub Actions and Woodpecker adapters emit this way. GitHub Actions and Woodpecker read a workflow as a `Dag` record and emit the run entries `job_rows.report_entries` draws from it that they have not emitted for that workflow (`Emitted`), after a `WorkflowChanged` that carries nothing, so an instance's start page an earlier import gave a workflow stays.

The Temporal adapter diffs each listing against what it last emitted and emits only the runs that changed. A step an active run no longer shows is finished as the run's status once the run is over and as `SUCCEEDED` before, since the server does not say how it ended, so a closed run's steps can show more than the whole-list report drew. The completion callback records a run's close under the same instance, workflow and run id, so it is one `runs` row; when the callback and the listing disagree (the callback reports a termination as `FAILED`, the listing as `ABORTED`), the one recorded later stands.

StarPulse's own tests check each in-tree events adapter with `RunEventsAdapterKit`: `produce()` returns the events the adapter emitted on a scheduler fixture and `reported()` the whole-list `Dag` records the same fixture shows. The kit folds both to Jobs rows and fails an adapter whose events draw other rows than the report, and one whose scheduler shows a run that no event recorded, naming the run.

A change the adapter does not observe leaves no event, and the kit cannot see it: a `failure` known only on a later reading, or a run that starts and ends between two readings and is replaced by a later run (the systemd and GitHub Actions adapters read each timer's or workflow's latest run only). Known gaps of the in-tree adapters:

- GitHub Actions: a run read while still open and replaced by a newer run of its workflow before it is read ended stays open in the history, since only the latest run of a workflow is read.
- GitHub Actions and Woodpecker: a workflow first read after the import has no `start_url`, since the adapter is not given the instance's.
- Woodpecker learns a pipeline's `failure` in the reading that shows it closed, so it has no later-reading gap.

## Sessions on another machine

The SSH multiplexer adapter starts, watches and closes a session on an account's machine and runs a command there,
with the account's host, user, port and key (`ssh`'s own default for a user, port or key left unset), over one
connection it keeps. A Claude Code session is held in Claude Code's own background mode (`claude --bg`); any other
session is a detached tmux session. An account names it with `adapter = "ssh"` ([settings](serving.md)), and the
built-in starter opens, watches and closes that account's sessions through it.

The account's `project_dir` is where the project is on that machine, which you put there yourself. Its sessions and
`[workspace]` commands run in it, so the scaffolded `workspace.sh` makes a task's worktree beside it. Unset, they run in
the settings file's project folder, which that machine then has to hold at the same path.

A message for a session on an account that names an adapter is written into the session's inbox by a command the adapter
runs on that machine, and is never typed into the session. The token goes on the command's input. That machine needs
`python3`, or an `nc` with `-N` and `-U`; with neither, or with the route down, the message fails with that reason.
Cursor has no inbox. While its turn runs, its [hooks](cli.md) are answered with what waits for it: the next tool call's
`postToolUse` with `additional_context`, and the turn's `stop` with a `followup_message`, which starts another turn in
the same process. A `stop` that was aborted or failed, or that follows five follow-up turns, is given nothing, since
Cursor would drop it. What a hook gave up on before its answer was sent waits for the next one. Once the session is
idle, its chat is closed and resumed there with what waits as the prompt. Its transcript says when a turn ended,
read on the machine of its account, so the account must name an adapter.

A long Cursor turn that writes no text slows each of its own steps, since Cursor redraws every tool call made since
the turn's last text at every update. So the `postToolUse` answer of every 25th finished tool call of a session also asks
it to write one short line of text and carry on in the same turn. A failed call counts too, but Cursor reads no answer to
it, so a request due there goes with the next successful one. No turn is ended for it, and a session may pass a request
over.

Cursor keeps only the last `followup_message` its `stop` hooks answer, and StarPulse counts a message as delivered once
it has answered with it. So where a `stop` hook of your own answers a `followup_message` too, register one command for
both in place of StarPulse's: it posts the input to StarPulse as StarPulse's command does, runs yours, and answers one
`followup_message` holding both. A later `starpulse init` that adds StarPulse's hooks adds its `stop` one back, so
remove that again.

The first line of a launched or reopened Claude Code session is held until the session
posts its inbox, then written the same way; one the route cannot write then is queued for the session like any other
message and tried again until its inbox takes it. When the event log refuses to queue it, the line is kept only for the
next time the session posts its inbox.

The same connection carries the way back. The adapter takes StarPulse's own addresses, each under the variable a session
reads it from, opens each on the far machine's loopback, and gives the session the address there. The far port is the
same across reconnections and restarts and differs between accounts, so two share a machine. Whichever command makes the
connection again opens the way back again; until one does, a session there does not reach StarPulse.

The built-in starter opens the way back to StarPulse (`STARPULSE_URL`) and, with the `claude_code` adapter enabled, to
its telemetry intake (`OTEL_EXPORTER_OTLP_ENDPOINT`), and sets the variables that turn Claude Code's telemetry on. For an
account with no `starpulse_url`, those two addresses replace any the account's `env` gives.

That machine needs an SSH server, `tmux` or `claude` on the `PATH` of a non-interactive SSH command, and, for Claude
Code, the session's folder already trusted. A launched Claude Code session also needs `curl` there: its hooks post the
session's inbox to StarPulse with it. StarPulse offers only the account's key and refuses a host that the
`known_hosts` file beside the settings file does not name. Its SSH server must allow remote forwarding (`AllowTcpForwarding`
`yes` or `remote`, `GatewayPorts` not `yes`), or every command of the account fails naming the setting. Set
`ClientAliveInterval` there, so the port of a lost connection is freed for the next one.

A policy's [`freeze`](serving.md#freezing-a-session) halts a session opened this way on its own machine: the freezer is
sent there and run by its `python3` (3.10 or newer), so StarPulse need not be installed there. Only Claude Code on Linux
is offered it, and the SSH adapter holds its sessions in background mode, so the freeze halts one only on a machine that
gives each session a control group of its own.
