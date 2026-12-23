# Command line

The `starpulse` command runs and maintains the server: `init`, `serve`, `worker`, `reload`, `doctor`, `config check`,
`import-history`, `import-board`, `machines`, `migrate`, `backup`, `help` and `skills`. It has no verb that reads or writes the board.
An agent, a hook or a worker reaches the board through the MCP tools of the lane server (`board_task`, `board_edit`,
`board_park`, `board_search`, `command_run` and the rest) or, in Python, through `starpulse.cli.agent_wire`.

```sh
starpulse help --agent        # the verb manifest: verbs, arguments, output keys and exit codes, as JSON
starpulse doctor              # check the server, its jobs and the install
starpulse config check        # load the config and name unknown keys and writers no adapter lists
starpulse skills install      # copy the bundled skills to a harness's skills directory
```

Each verb prints one JSON document; the exit code is `0` ok, `1` refused or invalid, `2` usage, `3` unavailable and `4`
not found. A verb the CLI does not have is a usage error.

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

A task that gains a change has the closed time it spent in each state, which its card reads, totalled again from its events.

It prints one JSON line: `source`, `store` (the database URL, password hidden), `read` (the change lines in the file),
and `imported` (the changes the store holds afterwards that it did not before, so a second run reports 0). A line that is not a change exits 1 and
names the file and line; a flag the command does not allow, a file or config that cannot be read, or a board the config
does not assemble exits 2.


The store is the source of the machines; files are an optional copy. None of these verbs reads a server.

- `starpulse machines import [PATH ...] [--config starpulse.toml]` activates each `PATH` (default the Board's `[board] machine` file and each file in `.starpulse/machines/`) as its machine's active version and prints `<name> <hash>` per machine. A first install runs it after `starpulse migrate`. Exit 3: the registry refused a file, or the Board's file is not named `board` (reason on stderr; the files before it stay in, those after it are not read). Exit 4: the Board machine would strand live Tasks; the other files are in and the active Board version stays.
- `starpulse machines validate PATH ... [--config starpulse.toml]` checks each file as the `machine_validate` tool does with a config, reading the store only: a schema error, a dead `migrations` entry, or a Board that drops a State a live Task holds. Exit 3: a refusal, each on stderr.
- `starpulse machines export [--out DIR] [--config starpulse.toml]` writes each active machine as `<name>.yaml` under `DIR` (default `.starpulse/machines/`) and prints one path per line. Importing the export into a fresh store gives the same active set.

## Serving a lane's tools to the session that holds it

`GET /api/machines/board` carries the Board machine's `states`, `transitions` and `writers`, and the service's MCP endpoint reads each
lane's typed `exits` off them. An exit tool exists for each event an
agent may fire from the lane: `board_review`, `board_park(reason, until)`, and
`board_<event>` for any other; `DEFER` is no exit, `board_ask` serves it. Each carries the JSON schema generated from the lane's exits; `until` is a task id
(`TASK-9`, `TASK-9#2`; sent as a dependency) or an event criterion (a subject, or a YAML or JSON object or list; sent as
Start Criteria). Every argument is text. Each tool is one `PATCH /api/tasks/{id}` with `actor: agent` and the session and
harness: a writer's `trigger` is prose, so the body for each typed tool is fixed here (`lane_mcp.exit_body`), and only
the tool's existence, route target and schema come from the machine. `board_resume` sends `move_to`: the task actor makes
that move, so the task stays in its lane when the call answers.

The service serves those tools to every session at one endpoint, `/mcp` (stateless streamable HTTP, answered only to a caller on the service's
host, and refused to a page another site served as a write is). Each request names its caller in the headers `.mcp.json` fills from the environment the board launched the session with: `X-Starpulse-Task`
(`STARPULSE_TASK`), `X-Starpulse-Worktree` (`STARPULSE_WORKTREE`) and `X-Starpulse-Session` (`STARPULSE_SESSION`, the id `claude --session-id` was
given, or the id a resume keeps). The endpoint reads the task's lane on every request. It reads the Board machine once, for each lane's exits and whether a session works in it, and keeps that until the event log's commit watch sees another Board machine version active, so a new version is served with no restart. A call to an exit tool or API write
names that session as its writer. A session the board did not launch sends none of them: it holds no task (the main checkout, a triage or docs session), so it is served every API tool and
the command tools, no exit tool, and its harness tools are not scoped. A header naming no task of this board, or a worktree that is no checkout's top, is ignored: the same session. For a held task, a lane it cannot read lists no exit tools, leaves the scope as it was and says so in `initialize`'s
`instructions`, which also carry the held lane's bound skill. It lists only that lane's exit tools and API tools and refuses any other call before anything runs. An exit that lands the
task in a lane answers with that lane's bound skill, sends `notifications/tools/list_changed`, and rewrites the
worktree's `.claude/settings.local.json` `permissions.deny` so the harness's own tools (`Agent`, `Bash`, `Edit`, …) are the
lane's `tools` and no more. A lane that declares no tools denies nothing. A denial the
operator wrote stays: the server replaces only the denials it added, which it records in `.claude/lane_scope.json` (git-ignored, like `settings.local.json`).

Beside the exit tools it serves the lane's API tools, one per operation the lane allows in the OpenAPI document at
`/api/openapi` (`board_tasks`, `board_task`, `board_scheduler`, `board_create`, `board_batch`, `board_edit`, `board_doc`,
`board_doc_edit`, `board_doc_create`, the milestone reads and writes, the task, doc and milestone archives,
`board_milestones`, `board_docs`, `board_machines`, `board_machine`, `board_runs` and `board_start`;
`starpulse.cli.lane_api.OPERATIONS` names them). A read is served in every lane; a write in a lane a session works a task in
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
`X-StarPulse-Session` and `X-StarPulse-Harness` (`claude-code`) naming the calling session, one the session lacks left
out. The server reads the writer from the body, so a write also fills the `session` and `harness`
fields its operation declares (on each op of a batch) from the same two when the call leaves them out.
`board_start`'s `harness` is the one to launch, so it is never filled, and its call waits 80 seconds for the session
to open.

`board_search`, `board_trace`, `board_machine_trail`, `board_subscribe`, `board_unsubscribe`, `board_incident`,
`board_session_records`, `machine_validate` and `machine_import_mermaid` are served in every lane: none writes a task through the OpenAPI document. A relative path they take is read from the service's directory.

`board_incident` requires `failure`, what failed: the operation and its error line. An open naming none is refused before
any request. The owner task states it with the finder's session and task, and a later finder's join comments its own.
It takes `cites`, at most 20 refs of the failure the finder observed:
`pipeline:woodpecker:<owner/repo>:<n>` for the failed pipeline run, `test:pytest:<owner/repo>:<module path>` for the
failing test module. The owner task holds each as a `cites` link, on filing and on every join, a board-down incident's
included once the board records it.

`deliver` is served in every lane and runs the project's `deliver` step as `command_run` does, with typed arguments:
`message` and `body` (files), `worktree`, `task` and `cwd`; its description names the project's pull request template.

`command_run` and `command_show` are served in every lane and run and describe a step of the
`starpulse.toml` of `cwd` (the session's worktree by default), which must be that worktree, another worktree of its repository or a clone with the same `origin` URL; a session with no worktree names `cwd`. A call
passes `name`, `task` (the held task by default), `args` for the placeholders and `extra` where the argv has `{args}`.
`command_run` answers when the step exits, with the last 20,000 characters it wrote; a process the step leaves running
does not hold the reply. A server that stops mid-step answers at once and leaves the step running: for a step `[project.pending]` names, the reply says to call it again for its outcome, so a step listed there joins its run in flight; for any other the outcome is unknown. The step's `WORKSPACE` is the directory it runs in; it otherwise runs in the session's environment (the service's, less its own variables, with the session as the writer of its board writes, behind the `prefix` argv the checkout's `starpulse.toml` names under `[project]`, if any, which Trantor uses to load its workspace environment), as a child of the service, so the harness's Bash sandbox, permission rules, tool
hooks and a lane's denial of `Bash` do not apply to it. It runs an argv `[project.commands]` maps, with no shell, but that
mapping is the checkout's `starpulse.toml` as it is on disk, uncommitted edits included: a session that can edit the file
can map any command and run it. The endpoint answers only a caller on the service's host, and serves these tools only to a session trusted with the service's own reach.

A project declares typed tools of its own in `[project.tools.<name>]`, each with `description`, `schema` and `argv`:

```toml
[project.tools.run_tests]
description = "Run the tests of the files named."
schema = "tools/run_tests.json"
argv = ["./run-tests", "--input", "{input}"]
```

A session whose worktree's `starpulse.toml` declares a tool is served it in every lane, under `<name>`, with that
description and with the JSON Schema in the `schema` file (relative to the config's directory, of `"type": "object"`) as
its argument schema. The config is read on each request. A call that breaks the schema is refused naming the field, and
runs nothing. A valid call runs `argv` as `command_run` runs a step (no shell, in the worktree, behind `prefix`, with the
same environment and reply document), its one `{input}` placeholder taking the arguments as JSON; `argv` holds no other
placeholder, and `[project.pending]` does not apply to it. A `name` is at most 48 characters of lowercase words joined
by underscores or hyphens, and may not be a StarPulse tool's: `command_run`, `command_show`, `deliver` or one beginning
`board_` or `machine_`. A malformed table is refused naming the key, as for `[project.commands]`; a table or schema file
that cannot be used serves the session no declared tool, and a call of one answers with the fault. A session with no
worktree is served none.

The endpoint is opt-in per project (`mcpServers` in `.mcp.json`, named in `enabledMcpjsonServers`), so a project that does not name it
sees no change. It is the service's own, so a service that is down serves no tool, `board_incident` included, so a board-down incident has no MCP path while the service is down. A project that sets `ENABLE_TOOL_SEARCH=true` defers the tool schemas: a session holds the tool names and
fetches a schema on first use.

Claude Code names its session to the server as `CLAUDE_CODE_SESSION_ID`, so the launch command exports it as
`STARPULSE_SESSION`, with `STARPULSE_HARNESS=claude`. An `env` entry or a `${...}` reference in `.mcp.json` is expanded from
the harness's own environment instead, which does not hold the session's ID.

The server reads that variable once, at launch. `/clear` gives the session a new ID that the running server does not see,
so after it pass `session` on `board_create`, `board_edit`, `board_start` and each create and patch of a `board_batch`. Every other
write, a lane's exit tools included, takes none and records the launch session until the server restarts.

The task writes an agent makes most are six verb tools beside `board_edit`, whose schema carries every task field
(`starpulse.cli.lane_verbs`): `board_comment(text)`, `board_check(n, evidence, checked)`, `board_ask(happened, blocker, options, question)`,
`board_withdraw_ask(reason)` (the holder of a Needs attention task drops its open ask, and the task actor moves the task back In Progress; a
second `board_ask` there replaces the ask instead),
`board_answer(citation, words, choice)` and `board_freeze(reason)` or `board_freeze(lift: true)`; a park is the lane's `board_park` exit. They are served where the API writes are, each with a schema of only its own
fields (under 1,500 characters), and a call is one `PATCH /api/tasks/{id}` whose body holds only what the tool writes and the
writer, under a `request_key`: no route is added for a tool. A session that holds a task names none (a session on no task names
`task`). `board_check` reads the task's criteria, sends the list with criterion `n` set over them as `base`, and records `evidence` as
the comment, so another writer's change since the read is a refusal, never a lost write. `board_answer` writes the typed `answer`
(where the operator wrote as `citation`, a message id or turn that nothing checks, their own `words`, never an agent's, the `choice` they name,
`archive`, `redeliver`, `wait` or `other`) and the line `Operator answer (<citation>): <words>` as the comment. Words that open with `AUTOMATED_NOTICE` (the resume prompt of an automated restart) are refused.
`board_ask` takes the ask's four fields (two to five `options`, the recommendation first) and sends them as the typed `ask` object the board stores; a call with one option is refused before it is sent.

## Migrating the store

`starpulse migrate --config <c>` brings the event log to the head of its Alembic chain, builds it when empty, and runs the
one-time imports. The chain starts at one baseline revision that creates every table ([Squashing the migration
chain](serving.md#squashing-the-migration-chain)): a store older than it is refused naming the release to run on it
first. Migrations are expand/contract for durable tables: one that only adds keeps the store readable by the release
before it, and a test fails a migration that both adds and drops, or drops a column the release before it still declares. A release whose chain lacks the store's revision refuses it with `StoreNotMigrated`;
the rollback steps refuse such a target before the install.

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

`starpulse backup --to DIR --accept-wal-cost [--keep N] [--config starpulse.toml]` writes a `VACUUM INTO` copy of the SQLite store the config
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

`starpulse reload [--config starpulse.toml]` makes the `serve` started from that config pick up changed code and config
without a restart of the whole server. It is not an agent verb: it reads no server and `help --agent` leaves it out.
`reload` signals the running `serve`: `SIGHUP` to reload, `SIGUSR1` to hold. `serve` keeps a state file beside its history
store (`<database file>.serve.json`; a second `serve` on that store leaves the running one's and takes no reload) with its process id and the result of its last reload and hold; `reload` reads
`database_url` from the config to find that file, so pass the same `--config`. It reads that key alone: the replacement
children load and check the whole config. It signals the process the file names and waits up to 120 s for the result of a
run that began after it asked. Only a user allowed to signal `serve` can reload it, and no port is open for it. A
`database_url` that is not a `sqlite:///` file is refused. The config key `reload_port` is deprecated and ignored; release
0.7.0 removes it.

`starpulse reload --hold` ends every child and starts none until the next `reload`, for a migration that
renames or drops what the running children read. `serve` stays up and keeps the Page API socket, so a request waits for
the new child.

`serve` reads each process's import closure from the installed code in a fresh interpreter, as a child started now would
load it: the files of the `starpulse` modules the process imports, with their content hashes. It compares that and the
process's config blocks with the last reading, taken when `serve` started or at the last `reload`, then:

- **replaced**: a child whose closure changed, or whose `database_url` or `board` changed, or whose Board machine file (the `[board] machine` path, read by
  content hash) changed, is ended and
  started again with a new pid. The `runs` child builds its adapters once, so a `runs`
  change also replaces it.
- **reloaded**: a child whose only change is its own config block (`pull_requests`, `repos`, `ci`, `release`,
  `task_actor` for `pulls`; `scheduler`, `session_start_url` for `scheduler`) keeps its pid and re-reads the
  config on `SIGHUP`. Where the platform has no `SIGHUP`, it is replaced instead.
- **kept**: a child with no change.
- **re-executed**: `serve` replaced itself, in place, because its own closure changed. The `api` child is replaced
  beside the old one on the shared socket, as every reload does. Each other child whose own closure and config blocks did
  not change is `kept`: the new `serve` adopts the running process by pid and its stdin pipe, so its worker, and the
  task actor's start, are not interrupted. A child that changed is ended first, so it is `replaced`: the new
  `serve` starts it again.

A closure that cannot be read, such as a half-written module, or a config that does not load, changes nothing.
So does a machine definition change that drops a State holding live Tasks without a `migrations` mapping; the refusal
names the States and Tasks ([the machine registry](serving.md#machine-registry)).

It prints one JSON object, which a `serve` that re-executes writes before it replaces itself:

```json
{"supervisor": "kept", "children": {"api": "replaced", "contexts": "kept"}}
```

| Exit | Meaning |
| ---- | ------- |
| 0 | The reload ran; the JSON names what each did. |
| 1 | No supervisor is running: the config's state file is absent or names a process that is gone. Says so on stderr. |
| 2 | `serve` refused the reload, such as a closure that does not import, or the config does not load; the reason is on stderr and nothing changed. Also: `serve` exited or did not answer before the result, or may not be signalled. |

## Importing a board

`starpulse import-board [--config starpulse.toml]` moves a board over in one verified import (D11). Each task the
store's lane history names becomes a `TaskImported` of the board's record followed by its recorded lane changes as
imported `Transitioned` Events, folded onto the task's row. It then compares each row with the board's record. Like `import-history` it is not an agent verb; stop `serve` first.

It prints one JSON line, the verification report: `tasks`, `imported`, `equal`, `differing` (task to the fields whose
row differs), `gaps`, `reconciled` (tasks whose row fell behind their file, caught up by one `FieldsEdited`) and `verified`. A task whose lane history ends elsewhere than the board,
or that has none, is a gap the earlier writes left: it is imported as the board shows it and listed in `gaps`. The exit
code is 0 when every task is equal, 1 when one differs, and 2 for a config or board that cannot be read. A second run
imports nothing and verifies again. `--dry-run` imports into a scratch store and reports, leaving the real store untouched.

## Rebuilding the Run read model

`starpulse refold-runs [--config starpulse.toml]` deletes every `runs` and `workflows` row and folds them again from the Run History
(`run_history`) alone, reading no event stream. It is not an agent verb; stop `serve` first. It prints `refold-runs: N rows from M events`
and exits 0, or 1 for a config that cannot be read.

## The board's documents

A doc is found by its id, UUID or former id through the store's `documents` table (id, key, title, type, path, `names`, the
UUID and former ids, and the owner), never by walking the tree. Each doc is owned by exactly one task or milestone, named
when it is created (`task: TASK-N` or `milestone: m-N`; neither or both is a 422), and goes, row and file, when its owner is
deleted. The doc writers (create, edit, archive, restore, move) keep the rows current. A doc of another file type (`.csv`,
`.png`) is named `doc-N - slug.<ext>`. A task lists the docs it owns in `documentation`, with its links that name no doc; a
milestone lists its docs as `specs`.

`starpulse doc-index [--config starpulse.toml] [--remove-unowned]` lists where the files and the table disagree. It is not
an agent verb. It prints one JSON line: `unindexed` (files with no row, so no owner), `missing` (rows with no file) and
`removed` (the unindexed files `--remove-unowned` deleted), as paths under the board. The exit code is 0 when they agree,
1 when they do not, and 2 for a config that cannot be read or a board that does not assemble. A file added by hand is never
given an owner, so it shows in `unindexed` until it is removed.

