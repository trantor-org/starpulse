---
name: setting-up-starpulse
description: Gets StarPulse running and checks the install. Use when asked to set up or start StarPulse, connect an adapter or session telemetry, or when a starpulse command reports the server unreachable.
---

# Setting Up StarPulse

StarPulse needs `uv`. Run it from the project whose work it should draw.

## Set up a new project

1. Install a StarPulse release with `uv tool install`, as its README shows, so `starpulse` is on `PATH`.
2. Ask which workspace fits (see `[workspace]` below), and for each account its harness, how StarPulse reaches its
   machine (`herdr` or `ssh`) and that adapter's address.
3. Run `starpulse init --workspace <kind> --account <name> --multiplexer <way> ...` in the project, every answer as a
   flag (`starpulse init --help`).
4. Relay what it prints: what to add outside StarPulse for each account, the line for a session the owner opens, the
   Cursor diff and each missing program. On a conflict in a Cursor file it wrote neither: show the owner both values and
   let them change one.

With a `.starpulse/starpulse.toml` already there, running `init` again with the same answers changes none of the
install's files and prints the same instructions.

## Start and verify

1. Run `uvx starpulse serve`. The page is at `http://localhost:8766`; `--port` changes the port.
2. Run `starpulse doctor`. It reports `ok` and one `{check, status, reason}` per check, runs every check even after a
   failure and exits 1 when any fails.
3. Fix each failing `reason`, then run `starpulse doctor` again.

Done when `ok` is true. Checks: `config`, `server`, `adapter:board` (and `adapter:<name>` per runs instance), and `gh`.
A `rule:<policy>/<binding>` check appears only for a rule that cannot work here: no harness adapter has the ability its
action needs, or it launches a session and `terminal = "plain"` opens none.

## Config

`starpulse serve --config .starpulse/starpulse.toml` reads one TOML file; `.starpulse/starpulse.toml` in the working
directory is read when it exists. Keys: `database_url` (a `sqlite:///` URL), `[board]` with `type`, and one `[[runs]]` table per runs adapter with
`name`, `type`, `url`. SQLite must be on a local disk; set `database_url` to a file on one when the config or project
lives on NFS or SMB. Run `starpulse doctor --config .starpulse/starpulse.toml` after an edit.

`terminal` names where a session StarPulse starts opens, whichever harness runs in it: `tmux` (the default) needs `tmux`
on `PATH`; `plain` gives no automatic starts, though a `[bridge]` command still runs.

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
an HTTP hook that posts to StarPulse before the `board_take` tool, or the tool cannot tell which session calls it.
Claude Code, in its settings, with StarPulse's address:

```json
{"hooks": {"PreToolUse": [{"matcher": "mcp__starpulse__board_take",
                           "hooks": [{"type": "http",
                                      "url": "http://127.0.0.1:8766/api/v1/sessions:hook?harness=claude-code"}]}]}}
```

Cursor runs a hook only as a command, so in its `hooks.json` it is one `curl` line:

```json
{"version": 1, "hooks": {"preToolUse": [{"matcher": "MCP:board_take", "command": "curl -sSf -m 45 -H \"Content-Type: application/json\" --data-binary @- \"http://127.0.0.1:8766/api/v1/sessions:hook?harness=cursor\""}]}}
```

Done when `board_take` from a session opened by hand answers that session's row.

## Show Claude Code sessions

1. Run the receiver beside the server: `uvx --from starpulse python -m starpulse.runtime.claude_code`.
2. Start Claude Code with `CLAUDE_CODE_ENABLE_TELEMETRY=1`, `OTEL_LOGS_EXPORTER=otlp`,
   `OTEL_EXPORTER_OTLP_PROTOCOL=http/json`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318`,
   `OTEL_LOG_TOOL_DETAILS=1` and `OTEL_RESOURCE_ATTRIBUTES="vcs.ref.head.name=$(git branch --show-current)"`.
   A `serve` with the `claude_code` adapter enabled takes the export itself, so step 1 is not needed: the endpoint is its
   intake receiver (the `github` adapter's port, else 4318).

Done when the session appears on the page.

Verbs read the server at `--server`, else `STARPULSE_URL`, else `http://localhost:8766`.
