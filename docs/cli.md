# Agent command line

An agent reads and works the board through `starpulse` verbs, each printing one JSON document.

```sh
starpulse board --milestone launch --label api   # tasks per column, with dependencies and pull requests
starpulse search "signing keys" --limit 5        # tasks holding every word in title, description, criteria, notes or comments, best first
starpulse task show PROJ-45                      # one task: lane, what it waits on, pull requests, moves
starpulse task find --source rotate-key          # the open tasks filed under that source key; none exits 0
starpulse task moves PROJ-45                     # every column it may move to, allowed or refused to the agent
starpulse task move PROJ-45 <state>              # move it as the agent; a refusal is the verdict, exit 1
starpulse task trace PROJ-45 --machine in-progress  # where the task has been: Board lanes, or one machine's events
starpulse task create "Rotate the secret" --priority high --label ops --ac "It rotates"  # open a task; its id
starpulse task edit PROJ-45 --title "Rotate the signing secret" --label ops   # one write, refused whole when stale
starpulse task show PROJ-45 --markdown          # the task rendered as markdown, in `markdown`
starpulse task edit PROJ-45 --check-ac 2 --remove-dod 1 --append-notes "Verified."  # items by number, a notes line
starpulse task profile PROJ-45 @agent-standard-high  # route it to an agent profile
starpulse task archive PROJ-45 --reason "superseded"  # archive it from any lane, with the reason as a comment
starpulse task restore PROJ-45                   # return an archived task to the board, unchanged
starpulse task retire PROJ-45                    # take a finished task off the board into the history store
starpulse task retired PROJ-45                   # read a retired task's file name and text back
starpulse task complete PROJ-45                  # move a Done task to the completed tasks
starpulse task reopen PROJ-45 --reason '<why>'  # return a Done task, completed or not, to In Progress
starpulse task checkpoint-ac PROJ-45 2 "pytest exits 0"  # check criterion #2 and record the evidence
starpulse machine show in-progress               # a machine's states, transitions and the tasks now in each
starpulse milestone list                         # every open milestone: title, outcome, specs and ADRs
starpulse milestone add "Launch" --outcome "Shipped" --spec doc-1 --adr docs/adr/a.md
starpulse doc create "Plan" --type specification --folder specs --body "# Plan"
starpulse runs list                              # each workflow as <instance>/<workflow> with its latest status
starpulse watch --task PROJ-45                   # one JSON line per change, until you stop it: wait without polling
starpulse snapshot                               # everything the page draws, as one document
starpulse doctor                                 # does this install work: each check passes or fails, with why
starpulse rehearse --config starpulse.toml --database-url copy.sqlite  # start serve on a COPY of the store and wait for /api/health
starpulse skills install --claude        # copy the bundled skills into .claude/skills
starpulse help --agent                           # every verb with its arguments, output keys and exit codes
```

Four verbs work on files; each writes one JSON document the same way:

```sh
starpulse machine validate .starpulse/machines/*.yaml   # schema and compile errors, each with its file and line
starpulse machine import mermaid flow.mmd               # draft a machine file from a stateDiagram-v2 diagram
starpulse config check --config starpulse.toml          # unknown keys by name, and the effective config with defaults
starpulse session records <session-id>                  # a session's transcript records grouped by task, read from the files
```

These verbs read the running server (`starpulse serve`) over HTTP: `--server URL`, else `STARPULSE_URL`, else
`http://localhost:8766`. When that default answers 400 (a TLS server refusing plain http), the verb exits 3 naming
the unset `STARPULSE_URL`. `STARPULSE_TOKEN`, when set, is sent as a bearer token on every request.
These verbs also send `X-StarPulse-Client: cli`, so the server's latency metric labels their caller `cli`; `starpulse event` does not.
Each writes one JSON document to stdout and nothing to stderr, except `watch`, which writes
one JSON line per change; an error is `{"error": "...", "code": "..."}`. A write the server refuses is one typed status: 400, 403, 404, 409 or 422 (a body its request model refuses: `milestone`, `doc` and `task` verbs add the `model` and its `schema` to the error), each exiting 1 with code `refused`. The exit code is 0 for success, 1 for a refused or invalid request, a refused move or a failed `doctor` check, 2 for a usage
error, 3 when the server is unreachable (the error names the address tried) or has no board writer and 4 for something not found and 5 when a `command run` child ended pending. A write the server answers `503` with `Retry-After` while it restarts or replays its feed fails with code `unavailable` and a
`retry_after` key (seconds) in the error, for a caller to send it again. A task create or edit, or a `doc create`, that got no answer from a server that may have received it (a timeout, a reset) fails with code `unavailable` and `outcome: "unknown"`: the write may have landed, so read the task (or list the docs) before sending it again. A verb
reads the server on every call and keeps nothing, and `help --agent` is generated from the command parser, so it
lists exactly the verbs there are.

| Verb | Arguments | Document |
|---|---|---|
| `snapshot` | | the server's board state, read through the task query (`POST /graphql`, [Cold done tasks](serving.md#cold-done-tasks)): `flows`, `dags`, `pulls`, `settled` (each Done task archived in the last day, by id, as `{state, at, created, title, model, milestone, labels}`, `at` its epoch seconds), `roles`, `error`, `cues`, `domains` and `now`; each `flows` entry but the Board's also carries `ties` (`{kind, machine, state, dag, when}`: `declared` or `dag`), `parent`, `depth`, `chain`, `nested`, `last` and `stuck` (`{machine, state, since}`, a task idle over 2 h), rolled up from the machines nested below it |
| `board` | `--state`, `--milestone`, `--no-cold`, `--limit`, `--label`, `--profile`, `--assignee`, `--type`, `--pull` | `columns`: each `{state, name, tasks}`; a task is `{id, title, lane, phase, substate, done_at, profile, assignee, milestone, type, labels, dependencies, waiting_on, criteria, pause_reason, source, follows, prs}`, `phase` the state of an `in_progress` task's In Progress machine and `substate` the state of that phase's submachine (null when it has none; only the current phase's submachines count); while a submachine holds the task and the In Progress machine has no state for it, `phase` is the state that submachine is linked to, `done_at` the ISO time a `done` task entered the lane (null otherwise), `profile` the agent profile it is routed to and `assignee` the session that last claimed it (empty when none has), `criteria` each acceptance criterion as `{text, checked}`, `pause_reason` why a `needs_attention` task waits for a person (empty otherwise), `--profile` keeping only tasks routed to that profile, `--assignee` only that session's tasks (`--holder` and a `--assignee` value starting with `@` are the one-release aliases of the old keys) `--type` only tasks of that type and `--pull owner/name#N` only tasks with a `delivers` or `cites` link to that pull request; `--milestone` also lists the milestone's done tasks past their hot day (cards with no `dependencies`, `criteria` or `prs`), and `--limit N` at most N of those that every flag keeps. Each of those flags narrows the server's task filter (`tasks(filter:)`), so a filtered read carries only the matching tasks; `--assignee` reads ids and assignees first, since one session answers to several, then those tasks' cards. It reads the board's stored cards, so it lists no task's `moves` or `readable` verdict: `task show` gives both and `task moves` the moves |
| `search` | `QUERY...`, `--limit`, `--label`, `--finished-within-days`, `--before`, `--similar` | `query` and `hits`: each task the index ranks nearest the words as `{task, title, lane}`, best match first, at most `--limit` (1 to 100, default 10); each `--label` keeps only the tasks carrying it, and `--finished-within-days N` drops a task that finished more than `N` days ago; `--before TASK` keeps only tasks of `TASK`'s prefix with a lower number; the server ranks 100 tasks and these narrow them; a blank query, a limit out of range or a window that is not a positive integer or a `--before` that is no task key exits 1, and a server that keeps no index exits 3 |
| `task show` | `TASK` | a task as above plus its `readable` verdict and `moves`, with `created_at` (UTC ISO) and `created_by` (the session that filed it, else the actor of its `TaskCreated` Event; both null when its History records no creation), its `description`, in which each bare `TASK-N` is a link to the task's card on the Board and each `#N` (three digits or more) a link to the task's pull request of that number, while code spans, existing links and bare URLs stay as written; a task done over 24 h ago is read whole from its board record, lane `done` with its `done_at` and merged `prs` (a settled row reads `archived` only when its file is not Done); a completed or archived task has only its `id` and where it settled as `lane` |
| `task find` | `--source`, `--done` | `source` and `tasks`: each open task filed under the key as `{id, title, state}`, an empty list when none (exit 0); with `--done`, each Done task filed under it, archived or not, as `{id, state}` |
| `task moves` | `TASK` | `task`, `lane` and `moves`: each column the task may move to as `{allowed, reason, skill}`, as the agent meets it |
| `task move` | `TASK...`, `TO`, `--session` | `ok`, `task`, `to`, `reason`, `skill` and `advice`: the move made, or the refusal and the skill that satisfies it (exit 1); exit 3 when the board has no writer. Several tasks move one `PATCH /api/tasks/{id}` each, judged on its own: the output is `moved` and `refused`, each refused task with its reason, and a refused task exits 1 while the others stay moved. An agent session that does not hold an In Progress task another session holds is refused, naming the holder; the operator, a workflow and a write naming no session are not |
| `task trace` | `TASK`, `--machine` | `task`, `machine` (null without `--machine`), `path` and `steps`, and with the Board's lane changes `plan_revisions`, the count of `PlanRevised` Events; the Board's `{at, from, to}` lane changes, led by the creation entry `{at, event: "created", from: null, to: null, by}` when the task's History records one (a reader of lane moves skips it), or with `--machine` that machine's `{at, event, state}`, oldest first; an unknown flow exits 4, a task never seen has an empty `path` |
| `task create` | `TITLE` or `--batch FILE`, `--brief FILE`, `--priority`, `--impact`, `--urgency`, `--tier`, `--kind`, `--size`, `--mode` (each refused outside its allowed values), `--milestone`, `--profile` (alias `--assignee`), `--status`, `--type`, `--label`, `--dependency`, `--blocks`, `--ac`, `--reference`, `--documentation`, `--dod`, `--follows`, `--claim` | `task`: the new id (the next number past every open, completed, archived and retired task); `--brief` is the task's description as a JSON object (`outcome`, `why`, `current_state`, `scope`, `out_of_scope`, `blast_radius`, `stop_conditions`, optionally `rollback`, `terms`, `example`, `open_questions`, `cited`; `-` reads stdin), which the server renders to the template's `## ` sections (StarPulse owns this one template for every board: its section names, order and the Rollback rule; a section is free-form Markdown with no length cap), and a `--brief` that is no JSON object or a `--description` exits 2, and a create with no brief or with a raw `description` is refused naming the field; the task is written whole in one write, in the board's first lane or the lane `--status` names, so no second write is needed to finish it and a refused create leaves no task; each `--blocks` task gains the new task after its dependencies, a Ready one moving to Waiting and a started one getting the write `park --until-task` makes; a `--blocks` task that is Done, archived, not on the board or closes a cycle refuses the create, and one whose write fails exits 1 with the created `task` and, by new task, the `unblocked` tasks and why; `--label`, `--dependency`, `--blocks`, `--ac`, `--reference`, `--documentation` and `--dod` repeat, the criteria and Definition of Done items numbered in order; a `--documentation` naming a board doc, by id (`doc-12`) or by its file's path, is stored as the id, and an id no open or archived doc has exits 1 naming the field; `--follows` records the id of the finished task this one follows up as the task's `follows` field, and a blank value removes it; `--priority`, `--impact` and `--urgency` are each `high`, `medium` or `low` (Impact and Urgency set the task's Priority weight in the scheduler's admission order); `--tier` is `regression`, `bug`, `leverage`, `standard` (a create that names none takes it) or `decide`, and an unknown tier exits 1; a blank title or an unknown priority exits 1; a board that cannot create tasks exits 3; `--batch FILE` (`-` for stdin) takes a JSON list of task specs (`title`, the detail fields, an optional `ref`) and creates them in one `POST /api/tasks/batch` request, where one create posts `/api/tasks` (a board whose `[board]` sets `cohort_milestone = true` refuses a spec with no `milestone` in a batch of two or more, and a lone spec needs none), a spec's dependency `ref:<label>` becoming the new id of the earlier spec with that `ref`; `task` is then the list of new ids, and a refused spec leaves the others created, exits 1 and names each refused spec's position and reason in `refused`; `--claim` files the task as held by the calling session, files nothing when that claim would be refused (a session already holding a task, a `--status` no dispatch takes, a board with no Ready lane), is refused beside `--batch` (give one spec `claim: true`), and a task filed but not held answers `unheld` with why |
| `task edit` | `TASK`, `--title`, `--type`, `--priority`, `--tier`, `--kind`, `--size`, `--mode` (a blank removes one), `--profile` (alias `--assignee`), `--milestone`, `--label`, `--dependency`, `--reference`, `--documentation`, `--follows`, `--modified-file`, `--description`, `--start-criteria` (the Start Criteria as a JSON list of `{id, kind, subject}` entries, replacing those of the same kinds, `[]` clearing the event waits), `--plan`, `--reason`, `--notes`, `--append-notes`, `--final-summary`, `--ac`, `--reword-ac`, `--remove-ac`, `--check-ac`, `--uncheck-ac`, `--dod`, `--reword-dod`, `--remove-dod`, `--check-dod`, `--uncheck-dod`, `--comment`, `--base` | `task` and `changed`, the fields whose value differs, in the record's field names (`labels`, `modifiedFiles`, `finalSummary`); every field given is written in one write, or none: `--base` is a JSON object of the values the caller read, else the task is read at the call, and the edit is refused whole (exit 1, the error naming the stale fields) when any field it changes no longer has its base value; a list flag given at all replaces that whole list, a blank value clears the field, and a change that changes nothing writes nothing, except that a non-blank `--comment` is still written and `changed` is `[]`; `--ac` and `--dod` add an unchecked item, `--reword-ac N:TEXT` and `--reword-dod N:TEXT` replace the wording of item `#N`, and `--remove-*`, `--check-*` and `--uncheck-*` take an item's number as the task shows it before the edit, each repeatable and applied to the list as read (a removal renumbers the items from 1; a number the task lacks exits 1 and writes nothing, a reword with no `N:` exits 2); `--append-notes` adds a line to the end of the Implementation Notes whatever they hold when the write lands, leaves the text before it as written, is not checked against `--base`, and reports as `notes`; `--reason TEXT` says why `--plan` rewrites the plan: once the task is past the unstarted lanes (the Board's initial, ready and waiting) a `--plan` that replaces an existing, different plan is refused without it, and with it appends a numbered `PlanRevised` Event (`ordinal`, `reason`); the first plan of a started task and any plan written while unstarted record nothing, `--reason` without `--plan` exits 2, and it is not checked against `--base`; naming no field (a lone non-blank `--comment` counts) or a `--base` that is no JSON object exits 2, a `--base` key the record does not hold (a whole task record, or the change-only `appendNotes` or `planReason`) exits 1 naming it and writes nothing, a blank title exits 1, an unknown task exits 4, a board that cannot read or edit tasks exits 3 |
| `task archive` | `TASK...`, `--reason` | `archived`: each task named, archived by one `DELETE /api/tasks/{id}` each; from an agent session an open task only gets the comment `Archive requested: <reason>` and the task actor moves it, so `archived` means requested there, a key the board refuses leaving the others archived and the verb refused (exit 1) with `archived` and `refused`, each refused key with its reason; a non-blank `--reason` recorded on it as the comment `Archived: <reason>`; each open (not Done) task that lists it as a dependency has that dependency removed with a comment saying why, a Waiting one left with no dependency and no Start Criteria moves to Ready, and the output names them; an unknown task exits 4, a board that does not archive tasks exits 3 |
| `task restore` | `TASK` | `task`: the archived task's file moved back to the board's tasks, byte for byte; a task whose number is already open, whose file name is taken or that is not archived exits 1, a retired task is returned the same way; a board that does not restore tasks exits 3 |
| `task retire` | `TASK` | `task`: a finished task (Done, in the completed tasks or archived) taken off the board into the server's history store, its file kept byte for byte under its name, so the board's reads and numbering scan fewer files while a new task still numbers past it and a transition rule's dependency on it keeps the state it was retired in; an open or unknown task, a number already kept with other text, or a board not yet started on its store exits 1 and keeps the file; a board that does not retire tasks exits 3 |
| `task retired` | `TASK`, `--milestone`, `--ids` (at least one) | `tasks`: the retired task `TASK` names (matched ignoring case) or `--milestone`'s, each `{task, name, text}` with its file name and text; with `--ids`, each as `{task, dependencies}`, every one when nothing else is given; an unretired task gives `[]`; a call giving none of the three exits 2; a board that keeps no retired tasks exits 3 |
| `task cold-done` | none | `tasks`: every Done task past its hot day, newest first, each card from the task query (`archived: true`), paged until the server has no more; exit 3 when the server cannot list them |
| `task complete` | `TASK` | `task`: a Done task moved to the board's completed tasks, where it is still read and edited; a task that is not Done (or already completed) is refused with the board's reason and skill (exit 1), an unknown task exits 4, a board that does not complete tasks exits 3 |
| `task reopen` | `TASK` | `task`: a Done task, in the board's tasks or its completed ones, returned to In Progress with `--reason` as a `Reopened from Done:` comment written by the task actor; a task that is not Done, or one a merged pull request cites, is refused with the reason (exit 1), a board that does not reopen tasks exits 3 |
| `task start` | `TASK`, `--profile`, `--harness`, `--mode` | `ok`, `task`, `url`, `reason` and `skill`: `POST /api/tasks/{id}/start` as the Kanban Start button does, so the board opens a session and pins it as the task's holder; the caller names no session of its own and claims nothing, which lets a Remote Control project-thread session ask for a start. A task outside Ready, Waiting, Needs attention, Review or a session-less In Progress is refused (exit 1) with its reason. |
| `task dispatch` | `TASK`, `--session`, `--harness`, `--replaces`, `--rebind` | `ok`, `task`, `session`, `reason`, `skill` and `not_live` (the session the harness does not confirm live, else empty): `PATCH /api/tasks/{id}` with `changes.assignee` (and `base.assignee` for `--replaces`) publishes `SESSION_DISPATCHED` for the session (an opaque string; `--session`, else `STARPULSE_SESSION`, required) and the task; the task actor pins it as the task's `assignee` and moves a Ready or Needs attention task to In Progress, and the lane moves only then. `--replaces` names a dead holder whose lease ends first. `--rebind` (`rebind: true`) marks the task's own session resumed under a new id: the actor pins it and leaves a Needs attention or Review task where it is. A task another session holds, a session already holding another In Progress task, or a task outside Ready, Needs attention and In Progress (Review too for `--rebind`) is refused with the holder or task named (exit 1) and nothing published; an unknown task exits 4, a board that cannot dispatch exits 3 |
| `task park` | `TASK`, one of `--until-task TASK` or `TASK#K` (repeatable), `--until SUBJECT` (repeatable event subject) and `--operator REASON`, and `--comment` | `ok`, `task`, `to`, `reason` and `skill`: the task asked to pause for exactly one typed reason, which writes its gate and a request comment and no lane (`to` names the lane the task actor is asked to move it to): `--until-task` adds the named tasks to its dependencies (`TASK#K` also records that it needs only criterion K of that task, and is refused when K is absent or already checked) and `--until` replaces the events it waits on (each an alert or deploy subject, `starpulse.<board>.alert.<rule>.<event>` or `starpulse.<board>.deploy.<component>.<event>`, written as a `kind: event` start criterion), the task actor moves it to `waiting` on the request (`Wait requested:` for `--until`, the dependency for `--until-task`) and releases it on the first of those events, or at once when that event is the latest its run recorded; `--operator` writes an `Ask requested:` comment, and the task actor moves it to `needs_attention` with the reason as its pause reason. No reason or more than one exits 2; a named task that is already Done or is the task itself, subjects on a task that already waits on a task, or a list that is empty, not strings or not alert or deploy subjects is refused (exit 1) with nothing written, as is an In Progress task another agent session holds, naming the holder; an unknown task exits 4, a board that cannot edit tasks exits 3 |
| `task checkpoint-ac` | `TASK`, `CRITERION`, `EVIDENCE` | `task`, `criterion` and `changed` (`["acceptanceCriteria"]`, or empty when the criterion was already checked): the criterion `#CRITERION` checked and the comment `Verified AC #N: <evidence>` appended in one write, with the refusals of `task edit` (a session that does not hold the task may check a criterion; the write names it in a comment); a criterion the task lacks exits 1 and writes nothing, blank evidence exits 2, an unknown task exits 4, a board that cannot read or edit tasks exits 3 |
| `task profile` | `TASK`, `PROFILE` | `task`, `profile` and `changed` (`["profile"]`, or empty when the profile already is that value): the edit of the profile alone, with the refusals of `task edit`; a blank profile clears it |
| `machine list` | | `machines`: each `{name, states, tasks}` with its state ids and its live task count |
| `machine show` | `NAME`, `--format json\|dot` | `name`, `states` (each `{id, name, initial, final, count, tasks}`), `transitions` (each `{source, target, event}` and the `cite` its YAML gives), and the `submachines`, `launches` and `writers` the machine declares; `--format dot` adds `format` and `diagram`, the machine as Graphviz DOT source; an unknown machine exits 4 and names those drawn |
| `machine lanes` | `--config` | `lanes` and `aliases`, offline: the config's `board.machine` file read, `lanes` every non-initial state's `label` (its id when it declares none) in the machine's order, `aliases` each name a state's `aliases` retires, by the lane it became (`{"Blocked": "Waiting"}`); a config with no `board.machine` exits 2, an unreadable machine 1 |
| `machine validate` | `PATH...` | `ok` and `machines`: each `{path, ok, errors}`, an error `{file, line, message}` (`line` is null when the compiler cannot place it); exit 1 when any file is refused. A guard or action name is taken as the adapter's to register |
| `machine import mermaid` | `SOURCE`, `--out` | `written`: the new file, by default `.starpulse/machines/<name>.yaml`; an existing file is refused (exit 1), a missing source is exit 4 |
| `pull show` | `PULL` (`owner/name#N` or a GitHub pull request URL) | one stored pull request as `repo`, `number`, `state`, `isDraft`, `mergeable`, `baseRefName`, `headRefOid`, `body`, `checks`, `requiredChecks`, `threads`, `unresolvedThreads`, `headRefName`, `updatedAt`, `mergedAt`, `mergeSha`, `fetchedAt` and `files` (the changed paths, `null` when unknown), read from the PR store and never GitHub; a citation it cannot read exits 2, a pull request the store lacks exits 4 |
| `milestone list` | `--json` | `milestones`: each open milestone as `{id` (the UUID)`, key, aliases, title, outcome, specs, adrs, retro, description}`, by ascending number; `--json` is accepted and changes nothing, since every verb prints JSON; a board that keeps no milestones exits 3 |
| `milestone show` | `MILESTONE` | one milestone's record as above, with its UUID `id`, `key` and `aliases`; `MILESTONE` takes the key or the UUID; one that is not open exits 4 |
| `milestone add` | `TITLE`, `--outcome`, `--spec`, `--adr`, `--retro` | `milestone`: the new key (the next number past every open and archived milestone); `--spec` and `--adr` repeat, one naming a board doc stored as its id; a blank title, or an id the doc index does not hold, exits 1 |
| `milestone edit` | `MILESTONE`, `--title`, `--outcome`, `--spec`, `--adr`, `--retro` | `milestone` and `changed`, the fields whose value differs; `--spec` or `--adr` given at all replaces that whole list, and a change that changes nothing writes nothing; naming no field exits 2, a refused change exits 1, an unknown milestone exits 4 |
| `milestone archive` | `MILESTONE` | `milestone`: marks the stored milestone archived with its `milestone-archived` event; refused, exiting 1, while a task in it is not done; refusals as `milestone edit` |
| `milestone restore` | `MILESTONE` | `milestone`: reopens the archived stored milestone with its `milestone-restored` event; refused, exiting 1, when it is open; other refusals as `milestone edit` |
| `doc list` | `--type`, `--json` | `docs`: the record of every doc of that type (`specification`, `guide`), an open one before an archived one, each with its UUID `id`, `key`, `aliases`, `title`, `type`, dates, `path` and `archived`, and no `body`; a type no doc has prints an empty list |
| `doc show` | `DOC`, `--json` | one doc's record as above, with its UUID `id`, `key` and `aliases`, plus its `body`, the text after its front matter; `DOC` takes the key, an alias or the UUID; one that is not open exits 4 |
| `doc create` | `TITLE`, `--type`, `--folder`, `--body`, `--task` | `doc`: the new key (the next number past every open and archived doc); with `--task`, also `task` and `changed`, the doc's id added to that task's documentation in one edit; `--type` is `specification`, `guide`, `readme` or `other` (the default), `--folder` a folder of plain names under `docs/` such as `specs`; a blank title, an unknown type or a folder that leaves `docs/` exits 1 |
| `doc update` | `DOC`, `--title`, `--type`, `--body` | `doc` and `changed`, the fields whose value differs; a change that changes nothing writes nothing, naming no field exits 2, a refused change exits 1, an unknown doc exits 4 |
| `doc archive` | `DOC` | `doc`: moves the file to `archive/docs/`; refusals as `doc update` |
| `doc restore` | `DOC`, `--folder` | `doc`: moves the archived file back under `docs/`, byte for byte, into `--folder` (a folder of plain names such as `specs`; `docs/` itself by default); an open doc with no `--folder` is left as it is; `--folder` on an open doc, a destination that exists or a folder that leaves `docs/` exits 1, a board that does not restore docs exits 3 |
| `runs list` | | `runs`: each workflow as `{workflow, status, raw, run_id, started_at, finished_at}` with `workflow` `<instance>/<workflow>`, and `error`, the runs adapters' error or null |
| `watch` | `--machine`, `--task` | one line per task change after the position it connects at, `{event: "task", data}` with `data` the `tasks` subscription's change (`id`, `machine`, `task`, `settled`, `machineTask`); `--machine` keeps that machine's changes (`board` takes the board's tasks), `--task` that task's, with the machine tasks (a pull request's, a deploy's) that cite it; an unknown machine exits 4, the server ending the stream exits 3, and an interrupt exits 0 |
| `command run` | `NAME`, `--task`, `--arg NAME=VALUE`, `--config`, `-- ARGS` | `name`, `argv`, `exit`, `seconds`, `ok` and `pending` (the child exited its declared pending code): runs the argv `[project.commands]` maps `NAME` to, offline, in this directory, with no shell, its output on stderr. Exit 0 when the child succeeds, 1 when it fails (its code is in `exit`), 5 when it exits the code `[project.pending]` declares for `NAME` (`deliver` declares 4), so a pending delivery is never read as a failure, 2 when a placeholder has no value or an element has a brace that is not a placeholder (write a literal brace as `{{` or `}}`), 3 when `argv[0]` cannot run, 4 when `NAME` has no entry, with `"fallback": "AGENTS.md"` |
| `command show` | `NAME`, `--config` | `name`, `argv`, `args`, `invocation` and `pr_body_template`: what `command run NAME` needs, offline: the `--arg` names its argv holds, the call to make, and for an argv with `{body}` the project's pull request template (`path`, `text`), else `null`; an unmapped `NAME` exits 4 with the `fallback` |
| `config check` | `--config` | `ok`, `file`, `unknown_keys`, `errors` and `config`, the effective config with every default filled in (null when it does not load); exit 1 when it does not load (a malformed `[project.commands]` entry included), or when a built-in board's machine names a writer workflow no `[[runs]]` domain lists, which `serve` refuses to start on |
| `doctor` | `--config` | `ok` and `checks`: each `{check, status, reason}`, `status` `pass`, `warn` or `fail`; exit 1 when any fails, never for a warning |
| `session records` | `SESSION`, `--transcripts`, `--config` | `session`, `records` (the count) and `groups`, each `{task, records}` in the order the tasks are first named, `task` null for a session that names none; the records are the transcript's own JSON lines, read from `<transcripts>/<project>/<session>.jsonl` (`--transcripts`, else `[board] transcripts`, else `~/.claude/projects`) and never stored; a task is claimed by a branch the key scheme names or by a shell command or `Skill` call a `claims` pattern matches, and the records before the first claim join the first task; offline; exit 4 when no transcript of the session exists, 1 when the config does not load |
| `skills list` | `--user` | `scope` and `skills`: each `{name, description, claude}`, the harness `absent`, `installed`, `outdated` or `modified` |
| `skills install` | `--claude`, `--user`, `--force` | `scope` and `installed`: each `{harness, skill, path, was}`; exit 1 when a copy was modified since install |
| `help --agent` | | `exit_codes` and `verbs` |

`search` reads the task query (`POST /graphql`, `tasks(filter: {similarTo: QUERY})`) and answers `{query, hits}`, each hit `{task, title, lane}`, best match first, ranked by meaning alone: there is no
search by words (the Board Search Ranks by Meaning Alone ADR). A task is searchable by its title, description,
acceptance criteria, notes and comments, and a hit is a task whose nearest piece of text is close enough in meaning to
the query (below). `lane` is the lane the task is in now (or
`completed` or `archived` once it settled). A blank query is refused (exit 2). The server ranks the 100 best tasks through the index, with `--finished-within-days` only among the open tasks and those that entered a done lane in that many days, and keeps those the board holds; the verb's `--limit` (1 to 100, default 10), `--label` and `--before` then narrow them. The index is kept in the instance's own database,
filled from the board on the first read, so every adapter is searched the same way, and kept current as each task is placed, edited, moved or retracted; a
task placed again unchanged, as every task is on a restart, writes nothing. A server with no index serves none: `similarTo` is refused with HTTP 400 and the verb exits 3. To find a task by an exact word, key or file name, read it with `starpulse task show` or search the code and docs with `rg`.

Without filters a search reaches every task, open or settled, of any age. Each `--label` (repeatable) keeps only the
tasks carrying that label, matched whole (`disk` does not match `disk-usage`). `--finished-within-days N` keeps every
open task and drops one that finished more than `N` days ago: a completed or archived task finished when it settled
(a settled task the board gives no time for counts as older than any window), and a task in the done lane when it
entered that lane (when the lane history does not date that entry, the first time the index saw it there). A task
keeps its earliest finish time until it reopens, so a restart moves none later. `--before TASK` keeps only the tasks
of `TASK`'s prefix with a lower number, so `before=PROJ-11` keeps `PROJ-9` and not `PROJ-SUB-3`. All narrow the tasks before they are ranked. The index keeps each task's labels and finish
time beside its text, outside the text's digest, so an index written before them gains them as each task is next
placed, as every task is on a restart, without embedding anything again.

A create spec's `duplicateQueries` (the batch spec's `duplicateQueries` list) makes the server run the duplicate search itself and keep its record as the task's `duplicate_search`: each query searched by meaning over the open tasks and those finished in the last 30 days (and again over those finished today), the open tasks whose title matches the new one and whose description cites a task or pull request the new text cites, and the tasks nearest the new text's meaning, reranked when `rerank_url` is set. A failed embedder leaves only the same-title tasks citing the same work and names the failure in the record; a failed reranker leaves the nearest tasks in their search order. A spec with a `source` whose work an open task already carries is refused `LINKED <id>: <title>`; a create has no dry run: a refused one writes nothing and carries its `duplicateSearch`, and a refused batch carries each refused spec's `duplicateSearch` in its error document. An agent's create with no `duplicateQueries`, `source` or `duplicateSearch` is refused when the board has a search index; the board's `names_ids` rule then holds the `duplicate_resolution` to every open candidate the record lists. A park is judged the same way on every write: an `--operator` ask whose Blocker the task's Needs attention section already records with an operator answer is refused (naming that answer), while an unanswered one is asked again and returns the task to Needs attention, and a park outside In Progress is refused with the way on (a ready task is started, an attention task is answered), except a wait on a task or an event on a ready, review or waiting task, which the park settles itself into Waiting in one edit, retiring the start criteria it replaces.

Search needs the `[search]` table's `embeddings_url` ([Config file](serving.md#config-file)), an OpenAI-compatible
embeddings endpoint, and its `model`. `serve` cuts each task's description, criteria, notes and comments into pieces of
about 2,000 characters (up to 64; the title alone for a task with no other text), sends each piece prefixed by the title
to that endpoint in the background, one task to a request so a query never waits behind a batch, and keeps one vector per
piece and `model`, embedding again only the pieces a change altered. A search embeds the query (the last 256 query vectors
are kept, so a repeat calls nothing), ranks every piece by the sign bits of its vector, held in memory, scores the nearest
tasks again by their pieces' full vectors, a task by its nearest piece, and keeps those whose cosine similarity is at
least 0.55, best first. A task whose pieces are not stored yet is not found until they are.

With no `embeddings_url`, or an endpoint that does not answer the query within two tries of 3.5 s, the search fails with
a message naming the endpoint (HTTP 400 on `/graphql`, exit 3 from the verb); `--similar` is kept for callers that
passed it and changes nothing.

A move carries the actor that makes it. The machine YAML names, per event, who fires it (`writers`), and each move
the server offers lists them as `writers`; a move is a `PATCH /api/tasks/{id}` with `changes.status`, over the `base` status the mover read, and `actor`; the page sends
`operator` on a `PATCH /api/tasks/{id}` status change, which the server records as a `Move requested: <lane>` comment for the task actor to carry out, and a move naming no actor is `anonymous` (`agent` when it names a session), never the operator. The server refuses an actor outside the event's writers before the board
writer is asked, so a move declared for `operator` alone (moving a started task to Ready) is refused to
`starpulse task move`, which always moves as `agent`. The board's `writer` receives that actor as its third
argument: `writer(task, status, actor)`. `PATCH /api/tasks/{id}` is unauthenticated on the LAN, so this stops an agent's
accident, not an adversary.

The same file names, in a `cues:` block, the workflows an event cues: each entry is `{event, dag, on, resolves, grace}`, with
`dag` as `<instance>/<workflow>`, `on` the occasion the page shows (`push to main`) and `resolves` either `forced` (a
failed run stays pinned until a forced rerun) or `next` (it clears on the DAG's next run). `grace` is optional, in seconds, and defaults to 300: a merge whose
cued run has not started that long after it shows `overdue` on the Ledger. The cued event must reach
exactly one state, beside which the page draws the cue; a file with no block has no cues.

The `native` board loads every machine file under `.starpulse/machines/` beside the Board's, not only
the one `[board] machine` names: each other file is a flow named by its file stem, drawn
with the same writer check as the Board's (`refuse_unlisted` against the configured workflows). A file may declare how
the page draws it: `tiers` (state ids per stage), `main_line` (the Board's axis; its lanes in order when absent) and
`rests` (states drawn final though an event leaves them); `submachines` (`{state, machine, skill, exits, routes, when}`, `skill` the skill a session runs while the inner machine does, which the Kanban card and the Star Map branch use as their label, or the machine's own name when `skill` is absent; `machine` a sibling's
file stem, `exits` mapping each of its final states to the event of this machine that leaves `state`, and `routes`
mapping a phase state to the event that leaves `state` toward it when the task type's `[sequences]` entry (see
[serving](serving.md)) lists that phase next, the exit's own event otherwise); and
`launches` (per workflow, `{skill, machine}`, `machine` a sibling's stem or absent); and `next` (`{kind, name}`, `kind` `skill` or `operation`, the edge a finished skill hands to, served as `null` when absent: no edge is inferred). The Board is also drawn with every
writer and the `dagActors` among them. A state, event or flow a declaration names that does not exist is refused.

A batch move is one write per task, each answered with its own verdict.

A move may also name the mover's session: `PATCH /api/tasks/{id}` takes `{base, changes, actor, session, harness}`, and
`starpulse task move` sends `--session`, else `STARPULSE_SESSION`, and `--harness`, else `STARPULSE_HARNESS`; the
task `create`, `edit`, `assign`, `archive` and `checkpoint` verbs send the same two. The writer is called
`writer(task, status, actor)`: a move never makes its session the holder. Only the task actor pins a session, from the
`SESSION_DISPATCHED` event `PATCH /api/tasks/{id}` publishes for an `assignee` change, and clears it on the harness session-end event. `BoardTask.assignee`
carries it back, and a `Written.advice` string rides in the write's answer (`advice` in the CLI document, empty when
the writer has none). The native adapter's writer records the assignee as the task's frontmatter `assignee` (the harness session-end event removes it) and adds no line to its notes.

`doctor` runs every check even when one fails, so one call names every fault. The checks: `config` (the config file
loads), `server` (it answers `/graphql`), `adapter:board` and one `adapter:<name>` per `[[runs]]` instance (it is
producing: the Board is read, the instance lists workflows and reports no error).

Two contract checks read the config against the machines' cues. `cue:<instance>/<workflow>` runs once per cued
workflow: it fails when no instance lists the workflow or when a `[runs.commit]` key (`after`, `before`, `force`,
`task`) names a parameter the workflow does not declare (read from the runs adapter's declared parameters), and it warns, without failing
the run, when the instance has no `after` key, so its runs pair with a merge only by the time they started.
`repo:<name>` runs once per `[[repos]]` entry and fails when its `path` is not a submodule of the repository `doctor`
runs in. Neither runs while the config or the server cannot be read.

`GET /api/doctor` serves the contract checks as `{ok, checks: [{check, status, reason}]}`, read from
the server's own snapshot, config and log and held for a minute; the page draws it as the Ledger's doctor banner. A
server with no contract to read answers `{ok: true, checks: []}`.

`GET /api/health` answers 200 when the server can serve the board and 503 when it cannot, with the same body:
`{ready, components: {<name>: {ready, detail}}}`. The components are `store` (the event log opened at the schema head; a store a deploy's migrate moved ahead since stays ready),
`board` (the Board is assembled), `writer` (the Board context, which dates the lanes and sweeps the claims, has started) and
`contexts` (every other supervised context has started in this boot). `doctor` adds a `ready` check that fails naming
each component that is not ready.

`rehearse --config <c> --database-url <copy>` is the dress rehearsal of a release: it migrates the COPY, starts
`serve` on it on a free loopback port below the ephemeral range, polls `/api/health` and stops the server. It exits 0 when the server was
ready within `--budget` seconds (default 120) and 1 otherwise, printing the unready components and the end of the
server's log. The server runs with `STARPULSE_REHEARSE` set: the config drops its TLS, telemetry, session start,
tokens, producers and `[bridge]` (no `nats` child) and polls no pull requests, only the `board` and `signal-folds` contexts run
(none polls a service, starts a run or session, or listens on a port), pruned rows go to a scratch directory, and no
control endpoint is published beside the config. A Board that does not assemble against the copy (a lane mismatch)
fails the rehearsal.

`skills` reads no server. The package bundles four skills about StarPulse itself: `operating-starpulse-board` (what to
work next, why a task cannot move, moving it), `authoring-starpulse-machines` (machine YAML, writers, guards,
submachines, `machine validate` and `machine import mermaid`), `writing-starpulse-adapters` (the board, machine-events
and runs contracts, the adapter kit, the CloudEvents ingest) and `setting-up-starpulse` (starting the server, config,
`doctor`). It also bundles two task phase skills, each with its phase machine: `fix-checks` (read a red check's log, fix a branch
fault through delivery, or park on the owner of a base or flaky fault) and `mitigate` (stop a failing service's growing
impact, recheck its health, and diagnose only once it is green). They reach a project's own behavior only through StarPulse verbs and
`starpulse command run` with the `start`, `test`, `check`, `deliver`, `pr-status`, `check-logs`, `health`, `snapshot` and
`mitigate` commands; a command
the project does not map exits 4, and the skill does that step as the project's `AGENTS.md` says. `starpulse command show NAME` reads the same table without running it: it prints the `--arg` names the command's argv needs and, for a command with a `{body}`, the project's pull request template (the first of `.github/pull_request_template.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `docs/pull_request_template.md`, `pull_request_template.md` beside the config), so a delivery skill's body keeps the project's sections on the first attempt. `skills install`
copies them to `.claude/skills` (`--claude`) in the working directory, or with `--user`
to `~/.claude/skills`. An install records what it wrote, so a copy you edited afterwards is
refused (exit 1) until you pass `--force`, while one the package has since updated is replaced; `skills list` reports
which state each copy is in.

A skill that drives a phase machine names it with a `machine:` key in its front matter, and the machine file sits beside
`SKILL.md` in the skill's directory. An install copies that file with the skill, so the copy carries its machine to the
harness. Before it writes anything, an install refuses a skill whose named machine is missing, and a machine with a State
that declares no `role`; a skill with no `machine:` key installs as before.

Claude Code can load the same skills as a plugin instead of copies: the repository is a plugin marketplace
(`.claude-plugin/`), so `/plugin marketplace add trantor-org/starpulse` then `/plugin install starpulse@starpulse`, or
a `directory` marketplace pointing at a local checkout, serves them as `starpulse:<skill>`, read in place. The plugin
reads each skill's directory where it sits, so the machine beside `SKILL.md` is found at the same path with no install
step.
The `starpulse-board` mod ([trantor-org/starpulse-board](https://github.com/trantor-org/starpulse-board), `/plugin marketplace add trantor-org/starpulse-board`, then `/plugin install starpulse-board@starpulse-board`)
runs `starpulse board --assignee <session id>` when a session starts, after each tool call and after each turn, so a
task dispatched mid-turn shows before the turn ends. `--assignee` matches a session by any name a dispatch can carry: its local Claude id, its bridge id (`session_x`, `cse_x`) or its Remote Control URL, the bridge the session's transcript names under `[board] transcripts`. It opens no pane: the band above the prompt is the whole mod, in the
terminal and in Claude Desktop. It draws the held task's lane icon, ID, title (or the reason a Needs attention task waits
on the operator, or what a Waiting task waits on), a bar with one segment per checked acceptance criterion and `k/n`, the
delivery phases and substates the board serves, the pull request's checks, threads and freshness, and the session's cost,
turns and tokens, in StarPulse's palette. A server that serves no checked state draws the criteria count without a bar.
The head row carries a fold arrow, and on Desktop the PR number as a link; with no held task the band stays on and says
so. The terminal draws the same facts in cells. Icons are Nerd Font v3 glyphs; the `glyphs` plugin option (`nerd`, the default, or `plain`) sets
the plain Unicode characters instead, for a terminal without a Nerd Font. `/board` lists the held tasks with
their titles. It reads only the `starpulse` CLI, retrying `~/.local/bin/starpulse` when the one on `PATH` fails or is missing, so it
shows no tasks when no server answers (`$STARPULSE_URL`, else `http://localhost:8766`).

The band starts, switches to and focuses no session, so it names no multiplexer: a session starts through the board's
Start button (`POST /api/tasks/{id}/start`), which reaches the scheduler's starter (`session_start_url`, else the built-in tmux
starter; see [serving.md](serving.md)), and the task modal names the claiming session by its Claude session id and link. A fleet on
another multiplexer (herdr) therefore changes nothing here.

The server serves the same facts to a mod over `POST /graphql`: the `tasks` query answers the open `lanes` and a `TaskPage` (`items`, `total`, `position`; `offset` and `limit` cut a page, every task when `limit` is null) and, for each held task, `skill` (`{name, states, current, next}`: the skill machine its phase holds it in, its state ids in order, the state it holds, and its `next` edge; `null` off the In Progress phases), and the `tasks` subscription sends each later change to a task.

## The pull-request store

With the config's `pull_requests` not false, the pulls context (a thread of the `contexts` child `serve` supervises, or `starpulse worker pulls`) keeps a store of pull requests (table
`pull_requests`) as a projection of the lifecycle events, and polls GitHub for nothing. A task's `machine:events` entry (`PR_OPENED`, `PR_READY`, `PUSHED`, `CHECKS_PASSED`, `CHECKS_FAILED`,
`CONFLICTED`, `MERGEABLE`, `THREADS_CHANGED`, `PR_MERGED`, `PR_CLOSED`) lands on the pull requests the Board says the task cites, and a completed `ci:jobs` entry sets the head commit and its job's result on the
record of the pull request it names. An entry applied twice leaves the record as once did, so the log may be replayed from any point: a start on a store that holds records replays only the entries appended after the cursor the replay keeps in the `pulls.cursor` worker state, a start on a new or wiped store replays every entry the log retains, and a second reader per stream, taken before the replay, hands over each entry appended meanwhile, so a `PR_MERGED` published during a restart is applied without waiting for the replay to end. A close names its pull request in the entry's `repository` and `pr` fields and applies to that one alone, none once the store holds it closed; a close that names none applies only when the task cites a single open pull request.
A pull request no task's events name enters the store from a webhook delivery, which also sets its head branch, base, merge commit and changed files. No endpoint reads a pull request from GitHub on request: the `refresh_token_env` setting is gone, and a config that sets the key is refused.

The store is read through GraphQL at `POST /graphql`, never from GitHub: `task(id) { prs { ... } }` serves the records of the pull
requests a task cites, and `pull(repo, number) { ... }` serves one record whatever task cites it, `null` when the store holds none.
Each record holds `repo`, `number`, `state`, `isDraft`, `mergeable`, `baseRefName`, `headRefOid`, `body`, `checks` (`pass`,
`failing`, `pending` or `none`), `requiredChecks` (`{name, result}`), `threads` (open review threads), `headRefName` (the head
branch), `unresolvedThreads` (`{id, author}`: each open thread's id and its first comment's author login, `null` for a deleted
account, among the first 100 threads), `updatedAt` and `fetchedAt` (epoch seconds of the last event or read that changed the
record), and `files` (the changed paths, first 100; `null` for a record saved before they were kept).

`GET /metrics` serves Prometheus text:
`starpulse_page_build_info{build="<id>"} 1` names the page build the server holds, the id its `build` event sends, so
a rebuild moves the series; a server whose `static/` holds no build serves none. The same route carries the server
process's own metrics, `process_resident_memory_bytes`, the `process_cpu_seconds_total` counter,
`process_threads`, `process_open_fds` and `process_start_time_seconds`; the last changes on every restart, so a growth rule can tell one
process lifetime from the next. A host with no `/proc` serves only `process_threads`. `starpulse_open_pulls{repo}` counts the open pull requests the PR store holds in each repository.

`waiting_on` is the dependencies neither in the `done` lane (hot, cold or retired) nor settled as completed. `criteria` and `pause_reason` come
from `BoardTask.acceptance_criteria` with `acceptance_checked`, and `BoardTask.pause_reason`; an adapter that sets none
serves `[]` and an empty reason. `readable` is the board's `readable` guard verdict on the description, empty when it reads well. `source` is the key the producer filed the task under (`task create --source`), empty when it has none; a client finds an open task by it with `task find --source`. `task create --source` returns the open task already filed under that key, with `existing` true, and writes nothing. `prs` are the task's pull
request links, each with the checks, merged state, open review threads and commits behind `main` the server last read
when it has them.

## Importing a board's history

`starpulse import-history FILE [--config starpulse.toml]` adds a board's earlier lane changes to the store the config's
`database_url` names, as `serve` opens it. It is not an agent verb: it reads no server and `help --agent` leaves it out.
`FILE` is JSON Lines, one change per line, and a blank line is skipped:

```json
{"event_id": "ff971697-10ef-4d27-9d71-eb7a45bac3b9", "task": "TASK-1095", "lane": "Done", "time": 1790289615.0}
```

`event_id` names the move and makes it land once, `lane` is the status as its tracker spelled it, and `time` is the
epoch second the task entered it; a field beyond these four is ignored. A change into the lane its task was already in,
or a move (task, lane, time) the store holds under another id, adds nothing. The changes may be older than the rows the
store holds: each row is written unchained, then the store's lane history is repaired and its summaries rebuilt, as a
start does, so each task's path chains in time order. Stop `serve` first: a row it records while the summaries rebuild
is missing from them.

It prints one JSON line: `source`, `store` (the database URL, password hidden), `read` (the change lines in the file),
and `imported` (the changes the store holds afterwards that it did not before, so a second run reports 0). A line that is not a change exits 1 and
names the file and line; a flag the command does not allow, a file or config that cannot be read, or a board the config
does not assemble exits 2.

## Replaying history against the machines

`starpulse conform [--config starpulse.toml] [--since WHEN] [--machine NAME]...` replays the history the config's
`database_url` holds against the machines the project declares and prints each violation. It is not an agent verb: it
reads no server and `help --agent` leaves it out. `WHEN` is an ISO date or epoch seconds; `--machine` limits the replay
to a named machine and may repeat, and a name the project does not declare is a usage error.

The `board` machine is judged on the board's lane changes: a move is a violation when no transition leads from the lane
the task left to the lane it entered, and a task's first lane is judged from the machine's initial state. Every other
machine the feed draws is judged on its `machine:events` entries, each task replayed from the initial state: an event no
transition declares from a state the task may be in is a violation, and the task stays where it was. A task in a final
state may begin again from the initial one.

It prints one JSON line: `machines` (one `{machine, replayed, violations}` per machine with history, where `replayed` is
the moves judged and each violation is `{source, move, count, tasks}` with up to five example tasks), `replayed` and
`violations` (totals). The exit code is 0 when no move is a violation, 1 when one is, and 2 for a flag the command does
not allow, a config that cannot be read, a board the config does not assemble or an unknown `--machine`. Guards are not
judged: the history keeps the lane and the event but no facts, so a move is checked by its shape. [Conformance
violations](serving.md#conformance-violations) counts the same judgment live.

## Showing the board policy

`starpulse policy show [--config starpulse.toml]` prints the board policy that governs, as one JSON line. It is not an agent
verb: it reads no server and `help --agent` leaves it out. The store holds the policy as eight lists (`lanes`, `routes`,
`exits`, `watches`, `rules`, `vocabularies`, `profiles`, `tools`) in versioned documents (`policy_versions`;
`policy_active` names the one in force), empty until a migration writes one. `source` is `database` when any list holds a
row, else `files`:
the policy then comes from the board machine (`states`, `events`, `writers`) and the `[board]` settings (`guards`,
`types`, `default_profiles`) the config names. The other keys are those eight lists, each row with the columns of its table
(a `lanes` row is `{name, role, position, skill}`). The exit code is 0 once printed, 1 for a store not at the schema head
(run `starpulse migrate`) and 2 for a flag the command does not allow or a config that cannot be read.

## Exporting and importing machines and policy

The store is the source of the machines and the policy; files are an optional copy. None of these verbs reads a server.

- `starpulse machines import [PATH ...] [--config starpulse.toml]` activates each `PATH` (default the Board's `[board] machine` file and each file in `.starpulse/machines/`) as its machine's active version and prints `<name> <hash>` per machine. A first install runs it after `starpulse migrate`. Exit 3: the registry refused a file, or the Board's file is not named `Board` (reason on stderr; the files before it stay in, those after it are not read). Exit 4: the Board machine would strand live Tasks; the other files are in and the active Board version stays.
- `starpulse machines export [--out DIR] [--config starpulse.toml]` writes each active machine as `<name>.yaml` under `DIR` (default `.starpulse/machines/`) and prints one path per line. Importing the export into a fresh store gives the same active set.
- `starpulse policy export [--out FILE]` writes the governing policy (the store's, else the files') as one JSON document, to stdout by default; `starpulse policy import FILE` makes it the store's active policy and prints its hash. Exit 2: the file is not a policy document.

## Revising the board policy

`starpulse policy revision [--config starpulse.toml] [-m MESSAGE]` writes the data migration that brings the store to the
policy the operator declares. The operator declares a `starpulse.board.model.policy.Policy` (frozen dataclasses: `Lane`,
`Route`, `Exit`, `Watch`, `PolicyRule`, `Vocabulary`, `Profile`, `LaneTool`) in a Python file and names it in the config:

```toml
[board.policy]
declared = "policy/declared.py:POLICY"   # the file, and the Policy or zero-argument function in it (default POLICY)
migrations = "policy/migrations"         # the operator's Alembic chain; created on the first run
version_table = "operator_policy_version"   # optional; this is the default
```

A chain scaffolded when the default was `starpulse_operator_policy_version` takes one hand edit: set `VERSION_TABLE` in its
`env.py`, and `version_table` if the config names it, to `operator_policy_version`. `starpulse migrate`, which renames the
table, exits 2 until then, and the chain refuses to upgrade a store `starpulse migrate` has not reached. A rollback past
that rename sets both back.

The chain is a second Alembic chain beside StarPulse's, versioned in its own table. Each migration carries `CHANGES`: for every
table whose rows differ, the rows added, the rows removed, and for each changed row its key and only the columns that differ
(old and new values), so a one-rule edit writes a migration of tens of lines. Its `upgrade` and `downgrade` apply those rows by
key, a second run leaves the same rows, and a downgrade restores the prior policy. A row is identified by these columns:

| Table | Key |
| --- | --- |
| `lanes` | `name` |
| `routes` | `event`, `source`, `target` |
| `exits` | `event`, `actor`, `trigger` |
| `watches` | `lane`, `fact` |
| `rules` | `position` (declare positions explicitly; inserting a rule mid-list renumbers the later ones) |
| `vocabularies` | `name`, `value` |
| `profiles` | `kind`, `size` |
| `tools` | `lane`, `tool` |

A table falls back to `{"before": [...], "after": [...]}`, the whole table on each side (the form older migrations hold, which
stay readable), when a key repeats in it or the keyed rows would not rebuild a side in order: `routes` and `exits` are read in
insert order, so only rows appended at the end, edited in place or removed from the end stay keyed. The chain's head therefore records the policy
the store should hold. The first run scaffolds the chain's `env.py` and an `alembic.ini` (`script_location` and the store's `sqlalchemy.url`, password hidden) beside it; apply
the chain with `alembic -c <migrations>/alembic.ini upgrade head`. A title (`-m`) may hold backslashes and quotes: they are escaped in the migration's docstring.

The verb prints the written migration's path, or says the store already matches and writes nothing; both exit 0. It exits 1
for a store not at either chain's head, 2 for a flag, config or declaration it cannot read, and 3 for drift: the store holds
rows the chain never wrote (a hand SQL edit). The drift prints to stderr, a `-` line for each row the chain records and the
store lacks and a `+` line for each stored row the chain does not record; nothing is written, so the edit is never overwritten.
Revert the edit, then declare the change and revise again.

## Serving a lane's tools to the session that holds it

`GET /api/machines/board` carries the board policy's table rows as `policies` (the database when its tables hold rows,
else the files), and `starpulse mcp` reads each lane off them: its allowed harness `tools`, its typed `exits` and its
bound `skill`. An exit tool exists for each event an
agent may fire from the lane: `board_review`, `board_park(reason, until)`, `board_defer(question)`, and
`board_<event>` for any other. Each carries the JSON schema generated from the lane's exits; `until` is a task id
(`TASK-9`, `TASK-9#2`; sent as a dependency) or an event criterion (a subject, or a YAML or JSON object or list; sent as
Start Criteria). Every argument is text. Each tool is one `PATCH /api/tasks/{id}` with `actor: agent` and the session and
harness: a policy exit's `trigger` is prose, so the body for each typed tool is fixed here (`lane_mcp.exit_body`), and only
the tool's existence, route target and schema come from the policy.

`starpulse mcp` serves those tools to the session over stdio (MCP, one JSON-RPC message a line). It takes its task from
the `claude/task-<n>-…` branch of the working directory, or `STARPULSE_TASK`, and reads the task's lane on every
request. A session on neither (the main checkout, a triage or docs session) holds no task: it is served every API tool and
the command tools, no exit tool, and its harness tools are not scoped. For a held task, a lane it cannot read lists no exit tools, leaves the scope as it was and says so in `initialize`'s
`instructions`, which also carry the held lane's bound skill. It lists only that lane's exit tools and API tools and refuses any other call before anything runs. An exit that lands the
task in a lane answers with that lane's bound skill, sends `notifications/tools/list_changed`, and rewrites the
worktree's `.claude/settings.local.json` `permissions.deny` so the harness's own tools (`Agent`, `Bash`, `Edit`, …) are the
lane's `tools` and no more. A lane that declares no tools denies nothing. A denial the
operator wrote stays: the server replaces only the denials it added, which it records in `.claude/lane_scope.json` (git-ignored, like `settings.local.json`).

Beside the exit tools it serves the lane's API tools, one per operation the lane allows in the OpenAPI document at
`/api/openapi` (`board_query`, `board_create`, `board_batch`, `board_edit`, `board_doc`,
`board_doc_edit`, `board_doc_create`, the milestone reads and writes, the task, doc and milestone archives,
`board_milestones`, `board_docs`, `board_machines`, `board_machine`, `board_runs` and `board_start`;
`starpulse.cli.lane_api.OPERATIONS` names them). A read is served in every lane; a write in a lane a session works a task in
(`ready`, `waiting`, `in_progress`, `review`, `needs_attention`) and to a session on no task. A tool's input schema is
the operation's path and query parameters and its JSON body's properties as one flat object, `$ref`s resolved; the call splits
them back into path, query and body, and a call that breaks the schema is refused before it is sent. Every request carries
`X-StarPulse-Session` and `X-StarPulse-Harness` from `STARPULSE_SESSION` and `STARPULSE_HARNESS`, one the environment lacks left
out, and the bearer token. The server reads the writer from the body, so a write also fills the `session` and `harness`
fields its operation declares (on each op of a batch) from the same variables when the call leaves them out.
`board_start`'s `harness` is the one to launch, so it is never filled, and its call waits 80 seconds for the session
to open.

`board_search`, `board_trace`, `board_machine_trail`, `board_subscribe`, `board_unsubscribe`, `board_incident`,
`board_session_records`, `machine_validate` and `machine_import_mermaid` are served in every lane, as their CLI verbs run in
any: none writes a task through the OpenAPI document. A relative path they take is read from the server's directory.

`command_run` and `command_show` are served in every lane and do what `starpulse command run` and `show` do for the
`starpulse.toml` of `cwd` (the server's directory by default), which must be a checkout of the server's repository. A call
passes `name`, `task` (the held task by default), `args` for the placeholders and `extra` where the argv has `{args}`.
`command_run` answers when the step exits, with the last 20,000 characters it wrote; a process the step leaves running
does not hold the reply. The step is a child of the server process, so the harness's Bash sandbox, permission rules, tool
hooks and a lane's denial of `Bash` do not apply to it. It runs an argv `[project.commands]` maps, with no shell, but that
mapping is the checkout's `starpulse.toml` as it is on disk, uncommitted edits included: a session that can edit the file
can map any command and run it. Serve these tools only to a session trusted with the server process's own reach.

The server is opt-in per project (`mcpServers` in `.mcp.json`, named in `enabledMcpjsonServers`), so a project that does not name it
sees no change. A project that sets `ENABLE_TOOL_SEARCH=true` defers the tool schemas: a session holds the tool names and
fetches a schema on first use.

Claude Code names its session to the server as `CLAUDE_CODE_SESSION_ID`, so the launch command exports it as
`STARPULSE_SESSION`, with `STARPULSE_HARNESS=claude`. An `env` entry or a `${...}` reference in `.mcp.json` is expanded from
the harness's own environment instead, which does not hold the session's ID.

The server reads that variable once, at launch. `/clear` gives the session a new ID that the running server does not see,
so after it pass `session` on `board_create`, `board_edit`, `board_start` and each op of a `board_batch`. Every other
write, a lane's exit tools included, takes none and records the launch session until the server restarts.

## Migrating the store

`starpulse migrate --config <c>` brings the event log to the head of its Alembic chain, builds it when empty, and runs the

`starpulse migrate --check` migrates nothing. It prints `{"store", "settled", "renames_or_drops"}`, the last naming the revisions marked as renaming or dropping that a migrate would run, and exits 0 when settled, else 1. A deploy holds the running `serve` when that list is not empty.
one-time imports. The chain starts at one baseline revision (`0058`) that creates every table: a store at the last pre-squash
revision (`0057`) is stamped at it with no DDL and the tables nothing declares are dropped, and a store below `0057` is
refused naming the bridge release (`migrate.BRIDGE_RELEASE`), the release that carries it to `0057` first. Migrations are expand/contract for durable tables: one that only adds keeps the store readable by the release before it, and
a test fails a migration that both adds and drops, or drops a column the release before it still declares. A release whose chain lacks the store's revision refuses it with `StoreNotMigrated`;
the rollback steps refuse such a target before the install. `migrate` drops the floor table an older release left.

`starpulse revisions` prints one JSON line, `{"head": <revision or null>, "revisions": {<revision>: [<parent>, ...]}}`: the chain the installed release ships, which a deploy reads to tell whether that release opens a store at a revision. It reads no store and no config; `head` is null for an empty or forked chain.

A new migration is autogenerated from the models against a scratch store at head:

```bash
chain=starpulse/starpulse/event_log/migrations/alembic.ini
mkdir -p .tmp
./.venv/bin/alembic -c $chain -x url=sqlite:///.tmp/scratch.sqlite upgrade head
./.venv/bin/alembic -c $chain -x url=sqlite:///.tmp/scratch.sqlite revision --autogenerate -m "<what it does>"
```

Run `ruff format` on the written file and read its `upgrade` before committing it. Autogenerate sees a rename as a drop and
an add, writes no data migration, and misses a new expression index and a changed `server_default`. A `batch_alter_table`
that rebuilds a table silently loses its expression indexes: re-create them in the same revision (a test fails a store
missing a declared index). The revision gets a generated id, so two pull requests
adding one from the same parent never take the same id. Two
heads on `main` merge as the policy chain's do: `reconcile-alembic-heads` writes the merge revision. `reconcile-alembic-heads --check`
refuses a revision file the branch adds under an id that was not generated, comparing against the merge-base with
`origin/main` (`LINT_DIFF_BASE` in CI). Numbered revisions already on `main` keep their names; nothing orders revisions by id.

## Backing up the store

`starpulse backup --to DIR --accept-wal-cost [--keep N] [--config starpulse.toml]` writes a `VACUUM INTO` copy of the SQLite store the config
names into `DIR` as `starpulse-<local time>.db`, proves it with `PRAGMA integrity_check`, and keeps the newest `N` copies
(default 14). It prints one JSON line with the copy's path, `integrity` and the `kept` count, and exits 2 for a store that
is not SQLite, which its own backup tool owns. The read lock is held only for the copy, so `serve` keeps answering, but on the live store the copy takes 9 to 30 minutes; without `--accept-wal-cost` the command exits 2 and copies nothing.

## Session folds in the history database

The adapters send each harness signal to the server, which folds it into the session's `ledger`, `spend`, `calls` and `cost` rows in `signal_folds` and keeps no signal row. No verb fills or reads them: the `signal-folds` follower and a task's GraphQL `spend` field read the fold rows, and no prune deletes them.

## Reloading a running serve

`starpulse reload [--config starpulse.toml]` makes the `serve` started from that config pick up changed code and config
without a restart of the whole server. It is not an agent verb: it reads no server and `help --agent` leaves it out.
`serve` listens for `POST /reload` on the fixed loopback port the config's `reload_port` names (default 8768); `reload` reads
the same config for that port, so pass the same `--config`. The call takes no token and nothing is written to disk. Give
each config on one machine its own `reload_port`: a port another listener holds stops `serve` at start.

`starpulse reload --hold` (`POST /hold`) ends every child and starts none until the next `reload`, for a migration that
renames or drops what the running children read. `serve` stays up and keeps the Page API socket, so a request waits for
the new child.

`serve` reads each process's import closure from the installed code in a fresh interpreter, as a child started now would
load it: the files of the `starpulse` modules the process imports, with their content hashes. It compares that and the
process's config blocks with the last reading, taken when `serve` started or at the last `reload`, then:

- **replaced**: a child whose closure changed, or whose `database_url`, `board_type` or `board` changed, or whose Board machine file (the `[board] machine` path, read by
  content hash) changed, is ended and
  started again with a new pid. The `runs` child builds its adapters once, so a `runs`
  change also replaces it.
- **reloaded**: a child whose only change is its own config block (`pull_requests`, `repos`, `ci`, `release`,
  `task_actor` for `pulls`; `scheduler`, `level`, `session_start_url` for `scheduler`) keeps its pid and re-reads the
  config on `SIGHUP`. Where the platform has no `SIGHUP`, it is replaced instead.
- **kept**: a child with no change.
- **re-executed**: `serve` replaced itself, in place, because its own closure changed. The `api` child is replaced
  beside the old one on the shared socket, as every reload does. Each other child whose own closure and config blocks did
  not change is `kept`: the new `serve` adopts the running process by pid and its stdin pipe, so its worker, and the
  task actor's start recovery, are not interrupted. A child that changed is ended first, so it is `replaced`: the new
  `serve` starts it again.

A closure that cannot be read, such as a half-written module, or a config that does not load, changes nothing.
So does a machine definition change that drops a State holding live Tasks without a `migrations` mapping; the refusal
names the States and Tasks ([the machine registry](serving.md#machine-registry)).

It prints one JSON object, and the reply is sent before a `serve` that re-executes replaces itself:

```json
{"supervisor": "kept", "children": {"api": "replaced", "contexts": "kept"}}
```

| Exit | Meaning |
| ---- | ------- |
| 0 | The reload ran; the JSON names what each did. |
| 1 | No supervisor is running: nothing answers on the config's `reload_port`. Says so on stderr. |
| 2 | `serve` refused the reload, such as a closure that does not import, or the config does not load; the reason is on stderr and nothing changed. |

## Importing a board with its runs

`starpulse import-board [--config starpulse.toml]` moves a board over in one verified import (D11). Each task the
store's lane history names becomes a `TaskImported` of the board's record followed by its recorded lane changes as
imported `Transitioned` Events; each `runs:events` entry becomes an Event of its run's stream. It then replays every
task and compares the row with the board's record. Like `import-history` it is not an agent verb; stop `serve` first.

It prints one JSON line, the verification report: `tasks`, `imported`, `equal`, `differing` (task to the fields whose
replay differs), `gaps`, `reconciled` (tasks whose History fell behind their file, caught up by one `FieldsEdited`), `runs`, `runs_imported` and `verified`. A task whose lane history ends elsewhere than the board,
or that has none, is a gap the earlier writes left: it is imported as the board shows it and listed in `gaps`. The exit
code is 0 when every task is equal, 1 when one differs, and 2 for a config or board that cannot be read. A second run
imports nothing and verifies again. `--dry-run` imports into a scratch store and reports, leaving the real store untouched.

## Indexing a board's docs

A doc is found by its id, UUID or former id through the store's `doc_index` table (id, title, type, path and
`names`, the UUID and former ids, of every file under `docs/` and `archive/docs/`), never by walking the tree. `serve`
gives every doc file with no row its row, and every row whose file's `names` changed the new ones, at start;
the doc writers (create, edit, archive, restore, move) keep the rows current. A doc of another file type (`.csv`,
`.png`) is indexed by its `doc-N - slug.<ext>` name, with type `other`.

`starpulse doc-index [--config starpulse.toml] [--check]` gives every doc file with no row its row, then lists where
the files and the index disagree. It is not an agent verb. It prints one JSON line: `indexed` (rows added now),
`unindexed` (files with no row) and `missing` (rows with no file), as paths under the board. The exit code is 0 when
they agree, 1 when they do not, and 2 for a config that cannot be read or a board that does not assemble. `--check`
writes nothing. A file added by hand while `serve` runs shows in `unindexed`, and an alias edited into a file by hand does not
resolve, until the next start or a `doc-index` run.

