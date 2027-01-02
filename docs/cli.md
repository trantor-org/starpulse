# Command line

The `starpulse` command runs and maintains the server: `init`, `serve`, `worker`, `reload`, `doctor`, `config check`,
`import-history`, `machines`, `migrate`, `backup`, `prune`, `openapi`, `tables`, `restart-needed`, `wait-ready`, `help`
and `skills`. `session` holds a session's own calls. It has no verb that reads or writes the board.
An agent, a hook or a worker reaches the board through the MCP tools of the lane server (`board_task`, `board_edit`,
`board_park`, `board_search`, `command_run` and the rest).

The CLI is in [the image](../README.md#installation): run a verb as `docker compose exec starpulse starpulse <verb>`, or
from a checkout as `uv run starpulse <verb>`.

```sh
starpulse help --agent        # the verb manifest: verbs, arguments, output keys and exit codes, as JSON
starpulse doctor              # check the server, its jobs and the install
starpulse config check        # load the config and name unknown keys and writers no adapter lists
starpulse skills install      # copy the bundled skills to a harness's skills directory
```

Each verb prints one JSON document; the exit code is `0` ok, `1` refused or invalid, `2` usage, `3` unavailable and `4`
not found. A verb the CLI does not have is a usage error.

## Reporting a session

```sh
starpulse session report settled --session <id>   # or opened, ended, active
starpulse session collect --session <id>          # the messages waiting for it, which marks them delivered
```

A session with no hook, inbox or telemetry takes part through these two alone, once a task is bound to it: each looks up
the session's UUID by its `--session` id and fails with `not_found` for one bound to no task. `settled` says nothing is left running;
`active` says the session is still at work, as while a job it started outlives its turn. `--session` defaults to
`$STARPULSE_SESSION`, and `report` takes `--at`, when it happened: one sent again with the same `--at` counts once.
`--blocked` says a hook kept the turn that just ended going; a report without it is not blocked. The task actor parks an
In Progress task in Needs attention after more than five blocked settles in a row.

A harness's hooks report the same without this command: they post their input as it is to
[`POST /api/v1/sessions:hook`](endpoints/board.md), so nothing of StarPulse is installed where the session runs. The
post is sent once, so a turn end posted while the server is down is not reported. The `contexts` child logs each report
it applies as `session report: session=<id> at=<epoch> event=<event>`.

## Taking a task

A session a person opened asks to hold a task in either of two ways, and a task that has a session refuses it:

```sh
starpulse session take <task>                    # in the session's own shell
```

`--session` defaults to `$STARPULSE_SESSION`, else the id the harness gives its shell (`CLAUDE_CODE_SESSION_ID`,
`GROK_SESSION_ID`, or `CURSOR_CONVERSATION_ID`, read last since Grok sets it too). The `board_take` tool is the other way. No harness tells a tool server which session calls
it, so a hook before the call posts it to `POST /api/v1/sessions:hook`, whose answer writes the calling session into
the tool's input; an agent is never asked for its id. A session the board launched holds its task already and needs
neither. In Claude Code the same hook before `board_task` also writes in who reads, so a later read of a task there
answers only what changed. The line `starpulse init` prints registers both hooks for Claude Code; its Cursor files
register the `board_take` one alone, so in Cursor each read of a task answers all of it. By
hand, in Claude Code's settings, with StarPulse's address:

```json
{"hooks": {"UserPromptSubmit": [{"hooks": [
             {"type": "http", "timeout": 45, "url": "http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code"},
             {"type": "command", "command": "[ -n \"$CLAUDE_CODE_MESSAGING_SOCKET\" ] && [ -n \"$CLAUDE_CODE_MESSAGING_TOKEN\" ] || exit 0\ncurl -q -sSf --noproxy '*' -m 10 -o /dev/null -H 'Content-Type: application/json' -H @/dev/fd/3 --data-binary @- 'http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code' 3<<END || exit 1\nX-Starpulse-Inbox: $CLAUDE_CODE_MESSAGING_SOCKET\nX-Starpulse-Inbox-Token: $CLAUDE_CODE_MESSAGING_TOKEN\nX-Starpulse-Entrypoint: $CLAUDE_CODE_ENTRYPOINT\nEND", "timeout": 15}]}],
           "Stop": [{"hooks": [
             {"type": "http", "timeout": 45, "url": "http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code"},
             {"type": "command", "command": "[ -n \"$CLAUDE_CODE_MESSAGING_SOCKET\" ] && [ -n \"$CLAUDE_CODE_MESSAGING_TOKEN\" ] || exit 0\ncurl -q -sSf --noproxy '*' -m 10 -o /dev/null -H 'Content-Type: application/json' -H @/dev/fd/3 --data-binary @- 'http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code' 3<<END || exit 1\nX-Starpulse-Inbox: $CLAUDE_CODE_MESSAGING_SOCKET\nX-Starpulse-Inbox-Token: $CLAUDE_CODE_MESSAGING_TOKEN\nX-Starpulse-Entrypoint: $CLAUDE_CODE_ENTRYPOINT\nEND", "timeout": 15}]}],
           "PreToolUse": [{"matcher": "mcp__starpulse__board_take|mcp__starpulse__board_task",
                           "hooks": [{"type": "http",
                                      "url": "http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code"}]}],
           "PostModelSwitch": [{"hooks": [{"type": "http",
                                           "url": "http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code"}]}]}}
```

The HTTP hooks tell StarPulse when a turn starts and ends, which nothing else does. The command hook registers the
session's inbox and how it was opened. The `PostModelSwitch` hook records a model the session switches to, from Claude
Code 2.1.251; an older one fires no such event. A change of effort alone fires none and is recorded from the session's
telemetry at its next request. StarPulse needs the command hook to refuse a task to a Remote Control session, which may
take none; `session take` posts the same from the session's own shell.

Release note: a Claude Code session a person opens needs the command hook above at each prompt and stop. Run
`starpulse init` again, which changes no settings file, and replace the line in your shell's startup file with the one
it prints, or add the hook to settings written by hand. Until then a session opened through the older line or hooks does
not say how it was opened, so StarPulse cannot refuse a task to a Remote Control session.

Cursor runs a hook only as a command, so in its `hooks.json` it is one `curl` line:

```json
{"version": 1, "hooks": {"preToolUse": [{"matcher": "MCP:board_take", "command": "curl -sSf -m 45 -H \"Content-Type: application/json\" --data-binary @- \"http://127.0.0.1:8766/api/v1/sessions:hook?harness=cursor\""}]}}
```

The built-in starter registers its own on each launch, and hands the session its `Start <task>` line. A `curl` line
beside it [registers the inbox](serving.md) with StarPulse.

## Running one worker

`starpulse worker <name>` runs one bounded context as its own process:

```sh
starpulse worker github-actions --config .starpulse/starpulse.toml
```

The names are `writer`, `pulls`, `scheduler`, `runs`, `board`, `contexts`, `github-actions`, `systemd` and `woodpecker`.
`serve` starts `writer`, `pulls` and `contexts` itself, and `contexts` runs each run adapter a `[[runs]]` instance
names, so the only ones you may start by hand are those opt-in adapters (`github-actions`, `systemd`, `woodpecker`), to
run one as its own process. `--config` defaults to `.starpulse/starpulse.toml` in the working directory.
[Child processes](serving.md#child-processes) says what each process does.

## Importing a board's history

`starpulse import-history FILE [--config .starpulse/starpulse.toml]` adds a board's earlier lane changes to the store the config's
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

A task that gains a change has the closed time it spent in each state, which its card reads, totalled again from its events.

It prints one JSON line: `source`, `store` (the database URL, password hidden), `read` (the change lines in the file),
and `imported` (the changes the store holds afterwards that it did not before, so a second run reports 0). A line that is not a change exits 1 and
names the file and line; a flag the command does not allow, a file or config that cannot be read, or a board the config
does not assemble exits 2.


The store is the source of the machines; files are an optional copy. None of these verbs reads a server.

- `starpulse machines import [PATH ...] [--config .starpulse/starpulse.toml]` activates each `PATH` (default the Board's `[board] machine` file and each file in `.starpulse/machines/`) as its machine's active version and prints `<name> <hash>` per machine. A first install runs it after `starpulse migrate`. Exit 3: the registry refused a file, or the Board's file is not named `board` (reason on stderr; the files before it stay in, those after it are not read). Exit 4: the Board machine would strand live Tasks; the other files are in and the active Board version stays.
- `starpulse machines validate PATH ... [--config .starpulse/starpulse.toml]` checks each file as the `machine_validate` tool does with a config, reading the store only: a schema error, a dead `migrations` entry, or a Board that drops a State a live Task holds. Exit 3: a refusal, each on stderr.
- `starpulse machines export [--out DIR] [--config .starpulse/starpulse.toml]` writes each active machine as `<name>.yaml` under `DIR` (default `.starpulse/machines/`) and prints one path per line. Importing the export into a fresh store gives the same active set.

## Serving a lane's tools to the session that holds it

`GET /api/v1/machines/board` carries the Board machine's `states`, `transitions` and `writers`, and the service's MCP endpoint reads each
lane's typed `exits` off them. An exit tool exists for each event an
agent may fire from the lane: `board_review`, `board_park(reason, until, checkpoint, commit?)`, and
`board_<event>` for any other; `DEFER` is no exit, `board_ask` serves it. Each carries the JSON schema generated from the lane's exits; `until` is a task id
(`TASK-9`, `TASK-9#2`; sent as a dependency) or an event criterion (a subject, or a YAML or JSON object or list; sent as
Start Criteria). Every argument is text. `board_park` is one `PATCH /api/v1/tasks/{id}` with `actor: agent` and the session
and harness, and every other exit is its event sent to `POST /api/v1/machines/board:transition` as that session: a writer's
`trigger` is prose, so the body for each typed tool is fixed here (`mcp_server.exit_body`), and only the tool's existence,
event, target and schema come from the machine. The task actor makes a `board_resume`, so the task stays in its lane when
the call answers.

The service serves those tools to every session at one endpoint, `/mcp` (stateless streamable HTTP, answered only to a caller on the service's
host, and refused to a page another site served as a write is). Each request names its caller in the headers `.mcp.json` fills from the environment the board launched the session with: `X-Starpulse-Task`
(`STARPULSE_TASK`), `X-Starpulse-Worktree` (`STARPULSE_WORKTREE`), `X-Starpulse-Session` (`STARPULSE_LAUNCH`, the id `claude --session-id` was
given, or the id a resume keeps) and `X-Starpulse-Config-Dir` (`CLAUDE_CONFIG_DIR`). The endpoint reads the task's lane on every request. It reads the Board machine once, for each lane's exits and whether a session works in it, and keeps that until the event log's commit watch sees another Board machine version active, so a new version is served with no restart. A call to an exit tool or API write
names that session as its writer. A session the board did not launch sends the last alone: it holds no task (the main checkout, a triage or docs session), so it is served every API tool and
the command tools, no exit tool, and its harness tools are not scoped. A header naming no task of this board, or a worktree that is no absolute path, is ignored: the same session. For a held task, a lane it cannot read lists no exit tools, leaves the scope as it was and says so in `initialize`'s
`instructions`. It lists only that lane's exit tools and API tools and refuses any other call before anything runs. An exit that lands the
task in a lane answers with that lane's name, sends `notifications/tools/list_changed`, and rewrites the
worktree's `.claude/settings.local.json` `permissions.deny` so the harness's own tools (`Agent`, `Bash`, `Edit`, …) are the
lane's `tools` and no more. A lane's `tools` is a list on its state of the Board machine (`tools: [Read, Grep]`), taken from `Agent`, `Bash`,
`Edit`, `Glob`, `Grep`, `NotebookEdit`, `Read`, `WebFetch`, `WebSearch` and `Write`. A lane that declares none denies nothing. A denial the
operator wrote stays: the server replaces only the denials it added, which it records in `.claude/lane_scope.json` (git-ignored, like `settings.local.json`).

A caller names its account by its settings folder, empty for the default account, and one that sends no header is
refused. A session whose row records an account is on that one instead. The server asks the account's multiplexer adapter
whether the worktree folder exists and writes both files there, staged before either is replaced. When the adapter cannot write them, the old scope stays and the exit's answer says the scope was not written.

The caller's command steps (`command_run`, `command_show`, `deliver` and `ask-search`) run on that machine: its
settings file, pull request template and checkouts are read there, and `cwd` is an absolute path on it. A step gets
that machine's environment plus `WORKSPACE`, `STARPULSE_URL`, `STARPULSE_HARNESS` and the caller's session and task,
and none of the server's. When the account is not known, names no adapter or its route is down, nothing runs and the
step is refused with the reason. A step still running at the caller's limit is answered with no `exit` and no output,
and runs on; call it again to join it. That answer comes before the caller's MCP idle limit, counted from the call
reaching the server: 240 s for Claude Code, 45 s for Cursor (cursor-agent 2026.12.29 drops a call at 60 s), 60 s for
Grok. A step with
a `pending` exit has to support the join itself: each call starts the step again. Any other step runs once at a time:
the server joins the run, and only a call whose argv names a file with other contents waits for it and then starts its
own. A run that ends between two calls answers the next one, and starts nothing, only when the checkout is as the run
left it. For a `pending` step that has to be a git checkout with nothing changed or untracked, the files the argv
names as the run found them and, for a run that started with nothing changed, the commit it started at. Any other step
may change all of these, so its own commits and edits do not run it again, and an edit made while it ran is not told
from its own. Outside a git checkout only the files the argv names are compared.
Otherwise the step runs again. The server keeps these runs in memory, so a restart forgets them.
`ask-search` past its time limit is reported failed and is not killed there.

Beside the exit tools it serves the lane's API tools, one per operation the lane allows in the OpenAPI document at
`/api/openapi` (`board_tasks`, `board_task`, `board_relations`, `board_scheduler`, `board_create`, `board_batch`,
`board_edit`, `board_doc`, `board_doc_edit`, `board_doc_create`, the milestone reads and writes, the task, doc and milestone archives,
`board_milestones`, `board_docs`, `board_machines`, `board_machine`, `board_moves`, `board_move`, `board_runs` and
`board_start`; no tool offers a field the document marks deprecated, so a task's lane is moved by `board_move` alone, and
`starpulse.agent_tools.serving.openapi_tools.OPERATIONS` names them). The description of each, and of each verb tool below, ends on its own
line `HTTP: <METHOD> <path>`, the route the tool calls (`HTTP: GET /api/v1/tasks/{id}`), for a reader to parse from the
tool list. A read is served in every lane; a write in a lane a session works a task in
(`ready`, `waiting`, `in_progress`, `review`, `needs_attention`) and to a session on no task. A tool's input schema is
the operation's path and query parameters and its JSON body's properties as one flat object, `$ref`s resolved; the call splits
them back into path, query and body. A missing required argument or a path argument that is not text is refused before the
call is sent; the server's request model validates the rest. Every other tool validates its arguments through its own Pydantic model, which its
input schema is made from. A refusal of arguments is `InvalidArguments` as `structuredContent` (`code`
`invalid_arguments`, `tool`, `detail` with each fault's `loc`, `msg`, `type` and `ctx` as Pydantic reports them, and
`error`), and the reply's text is its `error`. A session on no task is never restarted on a tool change, so it is also
refused an argument its tool does not name, and its refusal of arguments or of an unknown tool says its list may be from
before a release and names `/mcp` to list the new set; a refusal of arguments also names those the refusing object takes
now. Every request carries
`X-StarPulse-Session` and `X-StarPulse-Harness` naming the calling session and the harness of its row, `claude-code`
when the call names no session or the session has no row, one the session lacks left
out. The server reads the writer from the body, so a write also fills the `session` and `harness`
fields its operation declares (on each op of a batch) from the same two when the call leaves them out.
`board_start`'s `harness` is the one to launch, so it is never filled, and its call waits 80 seconds for the session
to open. `board_change_profile`, and `board_start` naming a `model` or `effort`, refuse a blank or missing `reason`
before sending anything.

`board_briefs`, `board_search`, `board_trace`, `board_machine_trail`, `board_subscribe`, `board_unsubscribe`, `board_incident`,
`board_session_records`, `machine_validate` and `machine_import_mermaid` are served in every lane: none writes a task through the OpenAPI document. `board_search` is listed only with [`task_search_url`](serving.md#settings-reference) set. A relative path they take is read from the service's directory.

`board_task`'s `FULL` view joins the task to its comments and returns those worth reading: each one a person wrote or
that quotes a person (an `actor` that is neither `agent` nor a program's `<instance>/<name>`), each a `claude-cloud`
session wrote (it relays a person's words), the latest park note and the 5 newest of the rest. A session that records
what a person said passes `quotesPerson: true` to `board_comment`, which writes the comment as `quoted-by-agent`. A
`decide` task's comments all come back. `commentsOmitted` counts those left out, and `allComments: true` returns every
one. A recorded answer is read from the task's `startCriteria` whichever is asked. The HTTP API returns every comment.

A session keeps each tool reply in its history, so the tools repeat little; the HTTP API's replies are whole. A write of
a task answers its key, state, new `etag` and `changed`, the fields the write named; a create answers the key, title and
state; `board_move` and `board_take` answer their own record, of the move and of the session. A refusal is answered
whole. A reader's later `board_task` of a task answers its key, state, `etag`, open criteria and what changed since its
last read, every comment added or changed since then among it; `view: FULL` or `allComments: true` answers all of it, as
a session needs once its history is summarized. A hook before `board_task` names the reader, the session and any helper
agent inside it: Claude Code's `PreToolUse` hook below. With no hook, and after the server restarts, each read is
answered whole.

`board_briefs(ids)` answers the key, title, state, description and criteria of at most 25 tasks, archived ones too,
from every page of `GET /api/v1/tasks?view=FULL`, and is listed with `readOnlyHint`. It leaves out a key that names no task. It
leaves out comments too, since with them a page does not fit one tool answer: `board_task` reads a task's.

`board_incident` requires `failure`, what failed: the operation and its error line. An open naming none is refused before
any request. The owner task states it with the finder's session and task, and a later finder's join comments its own.
It takes `cites`, at most 20 refs of the failure the finder observed:
`pipeline:woodpecker:<owner/repo>:<n>` for the failed pipeline run, `test:pytest:<owner/repo>:<module path>` for the
failing test module. The owner task holds each as a `cites` link, on filing and on every join, a board-down incident's
included once the board records it.

`deliver` is served in every lane and runs the project's `deliver` step as `command_run` does, with typed arguments:
`message` and `body` (files), `worktree`, `task` and `cwd`; its description names the project's pull request template.

`command_run` and `command_show` are served in every lane and run and describe a step of the
`.starpulse/starpulse.toml` of `cwd` (the session's worktree by default), which must be that folder, or with git a worktree of its repository or a clone with the same `origin` URL; a session with no worktree names a git checkout as `cwd`. A call
passes `name`, `task` (the held task by default), `args` for the placeholders and `extra` where the argv has `{args}`.
`command_run` answers when the step exits, with the last 20,000 characters it wrote; a process the step leaves running
does not hold the reply. A server that stops mid-step answers at once and leaves the step running: for a step `[project.pending]` names, the reply says to call it again for its outcome, so a step listed there joins its run in flight; for any other the outcome is unknown, since the next server knows no run of it. The step's `WORKSPACE` is the directory it runs in; it otherwise runs in the environment of the account's machine, with the session as the writer of its board writes, behind the `prefix` argv the checkout's `starpulse.toml` names under `[project]`, if any, which Trantor uses to load its workspace environment, as a child of the multiplexer, so the harness's Bash sandbox, permission rules, tool
hooks and a lane's denial of `Bash` do not apply to it. It runs an argv `[project.commands]` maps, with no shell, but that
mapping is the checkout's `.starpulse/starpulse.toml` as it is on disk, uncommitted edits included: a session that can edit the file
can map any command and run it. The endpoint answers only a caller on the service's host, and serves these tools only to a session trusted with the service's own reach.

A step named `ask-search` also runs on each `board_ask` the board accepts, with `{question}` filled with the question,
behind the same `prefix` and environment. Its output is added to the ask's reply, so the asking session can withdraw an
ask a recorded answer already settles; it is stored on no task. A step that fails, or still runs after 30 seconds,
never blocks the ask: the reply names the command to run by hand. A project that maps none gets the plain reply.

```toml
[project.commands]
ask-search = ["search-decisions", "--", "{question}"]
```

The server serves StarPulse's own tools only: a project's program is a `[project.commands]` step `command_run` runs, or
one the agent runs itself. A `[project]` key the release does not know is refused at start, naming it.

A project whose harness defers tool schemas may name the tools a session is given up front, by the names they are served
under:

```toml
[project]
always_load = ["command_run", "board_task"]
```

The server marks each named tool, and no other, with `"anthropic/alwaysLoad": true` in its tool list, which Claude Code
reads; it marks only what the session's lane serves. The list is read from the worktree's `.starpulse/starpulse.toml` on each
request. A name no tool of any lane has refuses the whole list: no tool is marked, and the server logs a warning naming
the entry, as it does for a config it cannot read.

The endpoint is opt-in per project (`mcpServers` in `.mcp.json`, named in `enabledMcpjsonServers`), so a project that does not name it
sees no change. It is the service's own, so a service that is down serves no tool, `board_incident` included, so a board-down incident has no MCP path while the service is down. A project that sets `ENABLE_TOOL_SEARCH=true` defers the tool schemas: a session holds the tool names and
fetches a schema on first use.

The launch command of a session the board starts exports the id the board issued it as `STARPULSE_LAUNCH`, which the
`X-Starpulse-Session` header above carries on every request. `/clear` gives the session a new ID of the harness's own and
leaves that one as it was. `STARPULSE_SESSION` and `STARPULSE_HARNESS` name the writer of a command run from a shell, and
the launch command exports neither.

The task writes an agent makes most are seven verb tools beside `board_edit`, whose schema carries every task field
(`starpulse.agent_tools.serving.task_verbs`): `board_comment(text, quotesPerson)`, `board_check(n, evidence, checked)`,
`board_risks(risks)` (each risk found by its `name`: a listed one takes the items given and keeps the rest, a new one is
added, and no other is dropped), `board_ask(happened, blocker, options, question, signOff)`,
`board_withdraw_ask(reason)` (the holder of a Needs attention task drops its open ask, and the task actor moves the task back In Progress; a
second `board_ask` there replaces the ask instead),
`board_answer(citation, words, choice, approves)` and `board_freeze(reason)` or `board_freeze(lift: true)` (a freeze of the task the caller holds is refused, since it would halt the caller); a park is the lane's `board_park` exit. They are served where the API writes are, each with a schema of only its own
fields (under 1,500 characters), and a call is one `PATCH /api/v1/tasks/{id}` whose body holds only what the tool writes and the
writer, under a `requestId`: no route is added for a tool. A session that holds a task names none (a session on no task names
`task`). `board_check` reads the task's criteria, sends the list with criterion `n` set over its `etag`, and records `evidence` as
the comment, so another writer's change since the read is a refusal, never a lost write. `board_answer` writes the typed `answer`
(where the operator wrote as `citation`, a message id or turn that nothing checks, their own `words`, never an agent's, the `choice` they name,
`archive`, `redeliver`, `wait` or `other`) and the line `Operator answer (<citation>): <words>` as the comment. Words that open with `AUTOMATED_NOTICE`, also after a `Start <task>` or `Resume <task>` line, are refused: it opens a restart's resume prompt and the board's lines to a session with no inbox. `approves` (`n`, `text`) names a `sign-off` criterion their words approve, with the text the operator read: the criterion is met with the citation and words as its evidence, and one that reads differently now is refused.
On a task in the waiting lane, an answer whose choice is `redeliver` or `other` also clears the task's open event and milestone waits and asks the task actor for the ready lane; while a dependency is open the task stays, waiting on it alone.
`board_ask` takes the ask's four fields (two to five `options`, the recommendation first) and sends them as the typed `ask` object the board stores; a call with one option is refused before it is sent. It may also take `signOff`, the number of an open `sign-off` criterion: until that criterion is approved or struck, an answer keeps the task in Needs attention, the task actor telling its holder or starting a session. A number that names no open sign-off criterion is refused.

## Migrating the store

`starpulse migrate --config <c>` brings the event log to the head of its Alembic chain, builds it when empty, and runs the
one-time imports. The chain starts at one baseline revision that creates every table ([Squashing the migration
chain](serving.md#squashing-the-migration-chain)): a store older than it is refused naming the release to run on it
first. Migrations are expand/contract for durable tables: one that only adds keeps the store readable by the release
before it, and a test fails a migration that both adds and drops, or drops a column the release before it still declares. A release whose chain lacks the store's revision refuses it with `StoreNotMigrated`;
the rollback steps refuse such a target before the install.

An upgrade from a release that stored a task's `source` as free text converts each one to `producer:key`: the config's
`[store] source_rules` name the older keys of your own programs ([settings reference](serving.md#settings-reference)),
and any other text no rule takes moves to the end of its task's description as a `Provenance:` line. Set the rules
before that upgrade: it reads them once. A rollback restores what each task held.

A task's key is stored as its label (`TASK` in `TASK-012.1`), its number's leading zeros, its number and its subtask
part, and the store holds `tasks.key` equal to what the four spell. No two tasks hold the same label, number and subtask
part: a label matches in any case, and `TASK-7` and `TASK-007` are one number. The release before an upgrade gives the
key alone, which the store splits, so it keeps working against the upgraded database. An upgrade from a release that
stored one string splits each key. It writes nothing and names the tasks when a key is not `<label>-<number>` with an
optional `.<number>` for each subtask level, a number has more than 18 digits after its leading zeros, or two keys are
one label and number. Milestone (`m-N`) and doc (`doc-N`) keys stay one string.

`starpulse migrate --check` migrates nothing. It prints `{"store", "settled", "renames_or_drops"}`, the last naming the revisions marked as renaming or dropping that a migrate would run, and exits 0 when settled, else 1. A deploy holds the running `serve` when that list is not empty.

`starpulse migrate --revision` prints `{"store", "revision"}`: the schema revision the store records, null when the store is missing or was never migrated. It assembles no board, migrates nothing and creates no store; it excludes `--check` and `--downgrade`.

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
heads on `main` merge: `reconcile-alembic-heads` writes the merge revision. `reconcile-alembic-heads --check`
refuses a revision file the branch adds under an id that was not generated, comparing against the merge-base with
`origin/main` (`LINT_DIFF_BASE` in CI). Numbered revisions already on `main` keep their names; nothing orders revisions by id.

## Backing up the store

`starpulse backup --to DIR --accept-wal-cost [--keep N] [--config .starpulse/starpulse.toml]` writes a `VACUUM INTO` copy of the SQLite store the config
names into `DIR` as `starpulse-<local time>.db`, proves it with `PRAGMA integrity_check`, and keeps the newest `N` copies
(default 14). It prints one JSON line with the copy's path, `integrity` and the `kept` count, and exits 2 for a store that
is not SQLite, which its own backup tool owns. The read lock is held only while the store file and its `-wal` are copied raw (`VACUUM INTO` and the check run on that copy), so `serve` keeps answering; the run logs the lock's length on stderr. Without `--accept-wal-cost` the command exits 2 and copies nothing.

## Session folds in the history database

The adapters publish each harness export to the server's OTel intake, and its `session-ledger` consumer folds it into the session's ledger (a key in the `ledgers` JetStream bucket, expiring 30 days after its last put) and keeps no signal row. Each step and compaction also adds to its task's Trajectory points. No verb fills or reads them: the `signal-folds` consumer counts the series as it folds, a task's `spend` read takes the points inside its Stays, and no prune deletes them.

## Serving a copy of a store

`starpulse serve` starts the stored adapters, the ones the Admin API enables in the store, so a server of another
server's store copy would take its ports and telemetry. Set `start_stored_adapters = false` in that copy's config:
`serve` starts no stored adapter, binds none of their ports, says so in its start log and leaves their rows as they
are. Set `start_sessions = false` beside it, so the copy resumes none of the original's sessions
([settings](serving.md#config-file)).

## Reloading a running serve

`starpulse reload [--config .starpulse/starpulse.toml]` makes the `serve` started from that config pick up changed code and config
without a restart of the whole server. It is not an agent verb: it reads no server and `help --agent` leaves it out.
`reload` signals the running `serve`: `SIGHUP` to reload, `SIGUSR1` to hold. `serve` keeps a state file beside its history
store (`<database file>.serve.json`; a second `serve` on that store leaves the running one's and takes no reload) with its process id and the result of its last reload and hold; `reload` reads
`database_url` from the config to find that file, so pass the same `--config`. It reads that key alone: the replacement
children load and check the whole config. It signals the process the file names and waits up to 120 s for the result of a
run that began after it asked. Only a user allowed to signal `serve` can reload it, and no port is open for it. A
`database_url` that is not a `sqlite:///` file is refused. The config key `reload_port` is deprecated and ignored; release
0.7.0 removes it.

`starpulse reload --hold` ends every child but the NATS server, `mcp-listen`, `github-listen` and `remote-mcp`, and
starts none until the next `reload`, for a migration that
renames or drops what the running children read. `serve` stays up and keeps the Page API socket, so a request waits for
the new child.

A reload replaces every child together from the installed release, whether or not its code or config changed, then
re-executes `serve`, which adopts the replacements by pid and stdin pipe. The exception is a running NATS server,
`mcp-listen`, `github-listen` or `remote-mcp` child: the reload leaves it running, and the new `serve` replaces it only
when what it was started on differs from what the new release would start it on:

| Child | What it was started on |
| ----- | ---------------------- |
| NATS server | The pinned `nats-server` version, its flags and the config file it reads. |
| `mcp-listen` | Its own module and the rule it refuses a caller by, its server packages' versions and its flags. |
| `github-listen` | The sources a delivery passes through, the NATS and HTTP client versions, its flags and port, the NATS port and the `github` adapter's settings. |
| `remote-mcp` | The sources a call passes through, its server packages' versions, its flags and the TLS certificate. |

A change of interpreter alone replaces none of the four. The new `serve` also ends one that the config no longer names.

The Page API and `contexts` replacements start beside the old children, which end once the replacements are serving. A
replacement among these that exits before it serves, such as on a config that does not load, fails the reload: its old
child keeps running and `serve` does not re-execute. Other children, such as `writer`, have been replaced by then.

It prints one JSON object, which a `serve` that re-executes writes before it replaces itself:

```json
{"supervisor": "re-executed", "reads": "launcher", "seconds": 4.2,
 "children": {"writer": "replaced", "api": "replaced", "contexts": "replaced", "nats": "kept"}}
```

| Exit | Meaning |
| ---- | ------- |
| 0 | The reload ran; the JSON names what each did. |
| 1 | No supervisor is running: the config's state file is absent or names a process that is gone. Says so on stderr. |
| 2 | The reload failed, such as a replacement that exited before serving; the reason is on stderr. Also: `serve` exited or did not answer before the result, or may not be signalled. A reload that ran but whose [validation profile](serving.md#validation-profile) is refused, or whose writer child did not say whether it was or did not come to serve, prints its JSON, then exits 2 with why. |

## Describing a release and deploying it

None of these is an agent verb, and `help --agent` leaves them out. `openapi`, `tables` and `restart-needed` need no
running server and open no store.

- `starpulse openapi` prints the OpenAPI document of every JSON route.
- `starpulse tables` prints the tables the table models declare as a JSON list of `{name, columns, fks}`.
- `starpulse restart-needed OLD NEW` compares two `starpulse.toml` files and prints `{"restart": true}` when the change
  needs `serve` itself restarted, false when a [reload](#reloading-a-running-serve) applies it. A file it cannot read or
  parse exits 2. An environment variable the new file newly names is not considered: the caller provides it to `serve`.
- `starpulse wait-ready --after EPOCH [--config .starpulse/starpulse.toml] [--unit ID]` waits for the `serve` of that config to
  report the first start at or after `EPOCH`, reading the event stream and never polling `/api/v1/health`. It prints the
  event as JSON and exits 0 for `ready`, or 1 for `crashed` (a worker that exited non-zero soon after the start). A
  `serve` that never starts publishes neither, and the wait has no deadline: the caller, which can see its service, ends
  it. `--unit` counts only the `serve` of that systemd invocation id.

## Pruning old tasks, pull requests and milestones

`starpulse prune [--config .starpulse/starpulse.toml]` runs one pass of the retention prune, which deletes each task that entered
Done, or an archive's final state, 30 days ago, with every row naming it and the doc files it owns; each pull request
closed or merged that long ago that no remaining task links; and each milestone that holds no task, is named by no unmet
`milestone` wait and closed or was archived that long ago, with the doc files it owns. An archived milestone with neither time counts from its last write.
It runs beside `serve`, whose writer makes the deletes, so schedule it as you schedule any job. It prints
`prune: N tasks and pull requests`, followed by `; milestones m-1, m-2` when it deletes milestones, and exits 0, or 1
for a config it cannot read.

## Rebuilding the Run read model

`starpulse refold-runs [--config .starpulse/starpulse.toml]` deletes every `runs` and `workflows` row and folds them again from the Run History
(`run_history`) alone, reading no event stream. It is not an agent verb; stop `serve` first. It prints `refold-runs: N rows from M events`
and exits 0, or 1 for a config that cannot be read.

## The board's documents

A doc is found by its id, UUID or former id through the store's `documents` table (id, key, title, type, path, `names`, the
UUID and former ids, and the owner), never by walking the tree. Each doc is owned by exactly one task or milestone, named
when it is created (`task: TASK-N` or `milestone: m-N`; neither or both is a 422), and goes, row and file, when its owner is
deleted. The doc writers (create, edit, archive, restore, move) keep the rows current. A doc of another file type (`.csv`,
`.png`) is named `doc-N - slug.<ext>`. A task lists the docs it owns in `documentation`, with its links that name no doc; a
milestone lists its docs as `specs`.

`starpulse doc-index [--config .starpulse/starpulse.toml] [--remove-unowned]` lists where the files and the table disagree. It is not
an agent verb. It prints one JSON line: `unindexed` (files with no row, so no owner), `missing` (rows with no file) and
`removed` (the unindexed files `--remove-unowned` deleted), as paths under the board. The exit code is 0 when they agree,
1 when they do not, and 2 for a config that cannot be read or a board that does not assemble. A file added by hand is never
given an owner, so it shows in `unindexed` until it is removed.

