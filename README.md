<p align="center">
  <a href="https://trantor-org.github.io/starpulse/main/starpulse.html"><img src="https://trantor-org.github.io/starpulse/main/starpulse-star-map.png" alt="StarPulse's star map: tasks, workflow runs and agents moving live" width="900"></a>
</p>

<h1 align="center">StarPulse</h1>

<p align="center"><strong>Declarative state machines for agent work, with an enforced task board and a live view of every task, workflow run and agent session.</strong></p>

<p align="center">
  <a href="https://github.com/trantor-org/starpulse/releases/latest"><img src="https://img.shields.io/github/v/release/trantor-org/starpulse?style=flat-square&label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green?style=flat-square" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://trantor-org.github.io/starpulse/main/starpulse.html">Live demo</a> ·
  <a href="docs/serving.md">Documentation</a> ·
  <a href="docs/cli.md">CLI reference</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

---

StarPulse models each lifecycle in a project (a task board, a delivery pipeline, a skill's steps, a pull request's CI)
as a state machine declared in YAML: its states, its transitions, and which writers (the operator, an agent, a named
workflow) may make each move. Every move is recorded against its machine in an append-only event store and refused when
the machine forbids it, whether it arrives from the CLI, the HTTP API or the web UI. A single page draws every machine
live, with tasks, workflow runs and agent sessions moving through it.

## Highlights

- **Machines as data.** Lifecycles, guards and writer permissions are declared in YAML and validated with
  the `machine_validate` tool; a Kanban board is one machine, its states rendered as lanes.
- **Enforced writes.** One write path for the MCP tools, the API and the page; a forbidden transition is refused, not drawn.
- **Versioned state.** A task's row is its record and a write swaps the row's version, so a racing write is refused;
  machine moves are append-only events, in a single portable SQLite database.
- **Agent-native CLI.** Every verb prints JSON with documented exit codes; `starpulse help --agent` emits the full verb
  manifest for an agent's context.
- **Pluggable sources.** Adapters for workflow schedulers and agent harnesses, plus a CloudEvents
  ingest (`starpulse event emit`, over NATS JetStream) for anything else.
- **Built-in scheduler.** Admission, quiet hours and dispatch of Ready tasks to agent sessions.
- **Observable.** Prometheus `/metrics`, OTLP intake for agent telemetry, and flow and session analytics.

## Why StarPulse

Most issue trackers treat a status as a label: anyone, or any agent, can drag a card to any column. StarPulse treats a task's lifecycle as a state machine you declare, and it is built for boards that AI agents work through.

- **Moves are enforced, not just drawn.** States, transitions and which writers may make each move live in YAML. `[[board.guards]]` rules add record-level conditions, for example "Done needs a pull request in references". A forbidden move is refused the same way from the CLI, the HTTP API and the web page, with a reason and the skill that satisfies it.
- **A scheduler that dispatches work to agents.** The built-in scheduler admits Ready tasks into agent sessions, with admission limits and quiet hours, so agents pull work from the board instead of waiting to be assigned.
- **Paused work says why.** A paused task sits in Waiting when it is blocked on something specific, or in Needs attention when a person has to act, with the reason recorded on the task.
- **Every move is an event.** A task's row holds its state and its version, so a stale write is refused, and a machine's moves are append-only events, in one portable SQLite database. Prometheus `/metrics`, OTLP agent telemetry and flow and session analytics sit on top of that record.
- **One model for agents, code and workflows.** A task board, a delivery pipeline, a skill's steps and a pull request's CI are all machines. Agents, workflow schedulers such as Temporal or GitHub Actions, and plain code move them through the same enforced write path.
- **Yours to run.** [Install it from a GitHub Release](#installation) and run `starpulse serve`. There is no hosted service and no per-seat pricing; `serve` supervises its own workers, and your board is files and a database you own.

### Compared with a hosted tracker

| | Typical hosted tracker | StarPulse |
|---|---|---|
| Where it runs | The vendor's cloud | Your machine, installed from a GitHub Release |
| Cost | Usually per seat | Free and open source (MIT) |
| Status changes | Free-form; anyone can move anything | Declared machines and guards; refused moves are never written |
| Agent work | Agents act when a person assigns or mentions them | The scheduler admits Ready tasks into agent sessions |
| History | An activity feed | An append-only event log that guards and analytics replay |

Hosted tools such as Linear have polished planning features (cycles, projects, triage) and their own agent platform, where you assign an issue to an agent or @mention it. StarPulse doesn't try to replace that. It is for teams that want the board to enforce the process their agents follow.

## Installation

StarPulse requires Python 3.15 or later.

### Platforms and systemd

The server targets Linux and macOS. Native Windows cannot run the server today.

systemd is not required: `starpulse serve` starts and supervises its own processes. It is used only where you opt in or
where it is already in charge:

- A `[[runs]]` instance with `type = "systemd"` reads systemd timers and their services.
- Under socket activation, `serve` adopts the listening socket by the `sd_listen_fds` protocol
  ([details](docs/serving.md#serve-on-a-socket-the-service-manager-passes-in)).
- Under a systemd unit, the `serve.ready` and `serve.crashed` events carry the unit's `INVOCATION_ID` as `unit`.

A project that embeds StarPulse may also call systemd from its own `[bridge]` commands.

### Install from a GitHub Release

New versions are published as GitHub Releases. Each
Release carries the versioned Linux wheel (`cp315-abi3-manylinux_2_28_x86_64`),
`starpulse-latest-cp315-abi3-manylinux_2_28_x86_64.whl` (the same wheel under a name that never changes), the source
distribution `starpulse-<version>.tar.gz` and `starpulse-web.tar.gz` (the built web page). The latest Release's fixed URL is
`https://github.com/trantor-org/starpulse/releases/latest/download/starpulse-latest-cp315-abi3-manylinux_2_28_x86_64.whl`.
Installers read the version from a wheel's file name and `latest` is not a version, so fetch the wheel by that URL and
install the copy under its own name:

```sh
dir=$(mktemp -d)
curl -fsSL --max-time 120 -o "$dir/latest.whl" \
  https://github.com/trantor-org/starpulse/releases/latest/download/starpulse-latest-cp315-abi3-manylinux_2_28_x86_64.whl
name=$(python3 -c "import sys, zipfile; z = zipfile.ZipFile(sys.argv[1]); w = next(n for n in z.namelist() if n.endswith('.dist-info/WHEEL')); print(w.split('/')[0][:-len('.dist-info')] + '-' + next(l[5:] for l in z.read(w).decode().splitlines() if l.startswith('Tag: ')) + '.whl')" "$dir/latest.whl")
mv "$dir/latest.whl" "$dir/$name"
uv tool install "$dir/$name"
```

### Install on another platform

The wheel is built for x86-64 Linux only, because StarPulse compiles a Rust extension. On any other platform, install the
Release's source distribution; the install compiles the extension, so it needs a Rust toolchain, version 1.97 or later
([rustup](https://rustup.rs)):

```sh
uv tool install https://github.com/trantor-org/starpulse/releases/download/v<version>-<sha7>/starpulse-<version>.tar.gz
```

## Quick start

```sh
starpulse init --account main                   # scaffold .starpulse/starpulse.toml, board.yaml and .starpulse/board/
export STARPULSE_TOKEN=$(openssl rand -hex 16)  # producer token read by the scaffolded config
starpulse serve                                 # open http://localhost:8766, then add a task on the page
```

`init` writes a board machine with its roles declared, a `[board.actor]` table and a `[scheduler]` table. It sets up the
harness it finds (`claude`, else `cursor-agent`; `--harness` to choose) in the terminal it finds (`tmux`, else herdr's
`hc`, else `plain`), and says what is missing. It also creates the store and applies `policies/session-steps.json`
there: a policy that names the board's roles, launches a session once a start finds room, nudges a settled or silent
session, resumes a lost one, moves a task to Needs attention when a session could not be started or the task actor
faulted, archives a task an agent asked to archive and, once a task has ended and its sessions have settled, stops them
and removes its workspace. The policy, and the store's role, kind and type lists, are then yours to change through the API.

At a terminal `init` asks for your accounts and how StarPulse reaches each; every answer is also a flag. It writes no
Claude Code settings file: a session StarPulse starts takes its hooks and tools on its start command, and `init` prints
the line a session you open takes. For a Cursor account it adds to `~/.cursor/hooks.json` and `~/.cursor/mcp.json` on
that account's machine and shows the change. Run it again with the same answers and nothing changes; see
[First install](docs/serving.md#first-install).

`--workspace` chooses the folder a task's sessions work in: `none` (default), `harness`, or `commands`, which writes
`.starpulse/workspace.sh`, a git worktree script to change as you like.
`starpulse doctor` checks the config, the server and each adapter.

## Using StarPulse with agents

Install the bundled skills into a project:

```sh
starpulse skills install --claude-code
```

For any other harness, point the agent at the CLI from `AGENTS.md` or `CLAUDE.md`:

```md
## Tasks

This project tracks work on a StarPulse board. Read and write the board through
the `starpulse` MCP tools (`board_task`, `board_create`, `board_edit`); `starpulse help --agent` lists the process verbs.
```

A session StarPulse starts has the MCP server, and a session you open takes it from the line `starpulse init` prints;
`starpulse skills install` registers none. A project set up by hand names it under `mcpServers` in `.mcp.json` and in
`enabledMcpjsonServers` (see `docs/cli.md`); without that, an agent reads the board through `starpulse help --agent`'s
process verbs.

The same verbs work by hand, and **New task** on the Kanban view writes to the same board.

## Integrations

| Kind | Supported |
|---|---|
| Task trackers | Native Markdown board |
| Workflow runs | Temporal, GitHub Actions, systemd timers, any scheduler via CloudEvents |
| Agent sessions | Claude Code (OTLP), GitHub Copilot cloud agent and code review |

New producers are written against the machine-events and runs contracts; the board is the native one; see
[Adapters](docs/adapters.md).

## Views

| Kanban | Star Map | Workflow runs |
|---|---|---|
| <img src="https://trantor-org.github.io/starpulse/main/starpulse-kanban.png" alt="Kanban view"> | <img src="https://trantor-org.github.io/starpulse/main/starpulse-star-map.png" alt="Star Map view"> | <img src="https://trantor-org.github.io/starpulse/main/starpulse-dags.png" alt="Workflow runs view"> |

## Documentation

| Guide | Covers |
|---|---|
| [Serve and configure](docs/serving.md) | Server, workers, config file, event store, scheduler, releases |
| [Connect sources](docs/sources.md) | Agent telemetry, runs adapters, CloudEvents ingest, pull requests |
| [CLI reference](docs/cli.md) | Every verb, its arguments, JSON output and exit codes |
| [Write an adapter](docs/adapters.md) | Machine-events and runs contracts, the native board, and the adapter kit |
| [Build a consumer](docs/consumers.md) | Dashboards, alerts and reports built on the event log export |
| [Security](docs/security.md) | Network exposure, request checks and the trust model |
| [Compatibility](docs/public-surface.md) | The public surface and how releases keep it compatible |
| [Development](docs/development.md) | Building and testing StarPulse from source |
| [Development loop](docs/development-loop.md) | How StarPulse fits a workflow with many concurrent agent sessions |

## Status

StarPulse is pre-1.0 and under active development; minor releases may change the config, CLI and API. The
[public surface](docs/public-surface.md) lists what is covered by compatibility guarantees. Known gaps:

- Parts of the web UI are incomplete.
- Captured signals are recorded and reported but not yet fed back into scheduling decisions.

## Contributing

Bug reports and pull requests are welcome. Open an [issue](https://github.com/trantor-org/starpulse/issues/new) with
the command you ran and what you expected, and read [CONTRIBUTING.md](CONTRIBUTING.md) before sending a change.

## License

[MIT](LICENSE)
