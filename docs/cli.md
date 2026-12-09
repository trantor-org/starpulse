# Command line

The `starpulse` command runs and maintains the server: `init`, `serve`, `worker`, `reload`, `doctor`, `config check`,
`import-history`, `import-board`, `conform`, `machines`, `policy`, `migrate`, `backup`, `help` and `skills`. It has no verb that reads or writes the board.
An agent, a hook or a worker reaches the board through the MCP tools of the lane server (`board_query`, `board_edit`,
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

`GET /api/machines/Board` carries the board policy's table rows as `policies` (the database when its tables hold rows,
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
`board_session_records`, `machine_validate` and `machine_import_mermaid` are served in every lane: none writes a task through the OpenAPI document. A relative path they take is read from the server's directory.

`command_run` and `command_show` are served in every lane and run and describe a step of the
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
is not SQLite, which its own backup tool owns. The read lock is held only while the store file and its `-wal` are copied raw (`VACUUM INTO` and the check run on that copy), so `serve` keeps answering; the run logs the lock's length on stderr. Without `--accept-wal-cost` the command exits 2 and copies nothing.

## Session folds in the history database

The adapters send each harness signal to the server, which folds it into the session's `ledger`, `calls` and `cost` rows in `signal_folds` and keeps no signal row. Each step and compaction also adds to its task's Trajectory points. No verb fills or reads them: the `signal-folds` follower reads the fold rows, a task's GraphQL `spend` field reads the points inside its Stays, and no prune deletes them.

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

