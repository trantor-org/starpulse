---
name: setting-up-starpulse
description: Gets StarPulse running and checks the install. Use when asked to set up or start StarPulse, connect an adapter or session telemetry, or when a starpulse command reports the server unreachable.
---

# Setting Up StarPulse

StarPulse runs from its image, through the `compose.yaml` of its public repository, and needs Docker
with Compose. Its CLI is in the image: run each `starpulse` command below, in the folder that holds `compose.yaml`,
as `docker compose exec starpulse starpulse ...`, with `run --rm` in place of `exec` before the server is up.

## Set up a new project

1. Follow its README's quick start in an empty folder, up to the `.env` file.
2. Ask which workspace fits (see `[workspace]` below), and for each account its harness, how StarPulse reaches its
   machine (`herdr` or `ssh`) and that adapter's address.
3. Run `docker compose run --rm starpulse starpulse init --workspace <kind> --account <name> --multiplexer <way> ...`,
   every answer as a flag (`starpulse init --help`), then the quick start's `migrate` and `machines import`.
4. Relay what `init` prints: what to add outside StarPulse for each account, the line for a session the owner opens, the
   Cursor diff and each missing program. On a conflict in a Cursor file it wrote neither: show the owner both values and
   let them change one.

With a `.starpulse/starpulse.toml` already there, running `init` again with the same answers changes none of the
install's files and prints the same instructions.

## Start and verify

1. Run `docker compose up --detach`. The page is at `http://localhost:8766`.
2. Run `starpulse doctor`. It reports `ok` and one `{check, status, reason}` per check, runs every check even after a
   failure and exits 1 when any fails.
3. Fix each failing `reason`, then run `starpulse doctor` again.

Done when `ok` is true. Checks: `config`, `server`, `adapter:board` (and `adapter:<name>` per runs instance), and `gh`.
A `rule:<policy>/<binding>` check appears only for a rule that cannot work here: no harness adapter has the ability its
action needs, or it launches a session and no account names an `adapter`.

## Config

The server reads one TOML file, `data/.starpulse/starpulse.toml` beside `compose.yaml`. Keys: `database_url` (a `sqlite:///` URL), `[board]` with `type`, and one `[[runs]]` table per runs adapter with
`name`, `type`, `url`. SQLite must be on a local disk; set `database_url` to a file on one when the config or project
lives on NFS or SMB. Run `starpulse doctor --config .starpulse/starpulse.toml` after an edit.

Each `[[accounts]]` row's `adapter` names the multiplexer its sessions open through: `herdr` (with `socket_path`) or
`ssh` (with `ssh_host`). With no such row StarPulse starts no session.

`[workspace]` sets the folder a task's sessions work in. Ask which fits how the owner works; git is not assumed:

- `kind = "none"` (the default): no workspace record, and no checkout is needed.
- `kind = "harness"`: each session starts in the harness's own worktree. Claude Code removes only a background
  session's worktree (the `ssh` adapter's sessions), and keeps one with uncommitted or unpushed work; any other stays
  until the owner removes it.
- `kind = "commands"`: the owner's `make` argv makes the folder for `{id}` (with `{title}`, to name it) and prints
  its absolute path as its last non-empty line, and `remove` deletes `{folder}`.

A policy's `make_workspace` and `remove_workspace` actions run them, on the machine of the session's account.

## Let a session the owner opens take a task

The line `init` prints registers this for Claude Code, and its Cursor files for Cursor. A project set up by hand adds
four hooks: an HTTP one at each model switch (`PostModelSwitch`), or a switch is recorded only once the session's
telemetry says it; an HTTP one before the `board_take` and `board_task` tools, or the first cannot tell which session calls it
and the second answers the whole task on every read; an HTTP one at
each prompt and stop, or StarPulse never learns that a turn started or finished; and a command one at each prompt and
stop. The command registers the session's inbox, so board events reach it, and posts how the session was opened.
Otherwise a Remote Control session, which may take no task, could take one.
Claude Code, in its settings, with StarPulse's address:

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

Cursor runs a hook only as a command, so in its `hooks.json` it is one `curl` line:

```json
{"version": 1, "hooks": {"preToolUse": [{"matcher": "MCP:board_take", "command": "curl -sSf -m 45 -H \"Content-Type: application/json\" --data-binary @- \"http://127.0.0.1:8766/api/v1/sessions:hook?harness=cursor\""}]}}
```

Done when `board_take` from a session opened by hand answers that session's row and, for Claude Code,
`GET /api/v1/sessions` shows the session `working` during its next turn and `settled` after it, and
`starpulse-sessions/` beside `starpulse.toml` (or the folder `[bridge] sessions_dir` names) holds a file for it.

## Show Claude Code sessions

1. Enable the `claude_code` adapter (`starpulse init --adapter claude_code`, as the quick start does), so the server
   takes the export on its intake receiver (the `github` adapter's port, else 4318).
2. Start Claude Code with `CLAUDE_CODE_ENABLE_TELEMETRY=1`, `OTEL_LOGS_EXPORTER=otlp`,
   `OTEL_EXPORTER_OTLP_PROTOCOL=http/json`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318`,
   `OTEL_LOG_TOOL_DETAILS=1` and `OTEL_RESOURCE_ATTRIBUTES="vcs.ref.head.name=$(git branch --show-current)"`.

Done when the session appears on the page.

Verbs read the server at `--server`, else `STARPULSE_URL`, else `http://localhost:8766`.
