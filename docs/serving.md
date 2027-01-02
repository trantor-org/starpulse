# Serve and configure

## Serve

Open <http://localhost:8766>. The first serve creates `.starpulse/board/` in the working directory (in the project folder of the file `--config`
names): a `config.yml`
holding the project name (that directory's name, the team its tasks are in), the lanes (To Do, In Progress, Done) and an empty `tasks/` directory, one Markdown file per task. The
Kanban view starts with no tasks: **New task**, at the top right beside the task count, opens a form for its title, description, kind, size, priority, impact, urgency, labels,
milestone, assignee, dependencies and acceptance criteria (at least one). **Create** stays off until it has a title, a kind, a size and a criterion, and adds it to the first column. While a board that can create tasks (the native one) has none, the Star Map says so under the breadcrumb, naming the `board_create` tool
and **New task** as the two ways to add one. StarPulse keeps its event log and history in
`starpulse-history.sqlite` beside its config file, or in the working directory without one. The page has no sign-in and listens on this machine only (`127.0.0.1`): `--host 0.0.0.0` widens it to
every interface so another computer on your network can open it, which you do only on a network you trust. A write (move, edit,
start, run, history window) is refused unless it is a JSON request (`Content-Type: application/json`) that either names no
`Origin`, as a script or `curl` does, or names this server's own, so a web page on another site cannot write through your browser.

`starpulse serve --port 8800` changes the port. The config's top-level `host` and `port` set the same two, so a unit
runs a bare `starpulse serve --config <path>`; a flag overrides its key, and with neither the defaults hold
(`127.0.0.1`, `8766`). Serve binds its address once the config is accepted and before it creates the board, opens the history or starts a
worker: when another process holds the port, it exits 1 with one line naming `--host:--port` and saying to pass `--port`,
and prints no startup line.
The Admin page's Board card sets how long each view keeps a Done card, for everyone viewing: the one row of the history store's `ui_preferences` table keeps it across restarts. The server reads the widest of the two views' keeps (up to 720 hours) and machine lanes follow it; a setting write publishes no event, so a widened keep reaches the served board on its next 30 s refresh. A config that still sets `hours`, or a unit that still passes `--hours`, now fails to load: delete it.

### Serve on a socket the service manager passes in

Under systemd socket activation, `starpulse serve` adopts the listening socket the manager holds instead of binding
`--host` and `--port`, so connections made while the server restarts queue on that socket rather than being refused.
It follows the `sd_listen_fds` protocol and reads two environment variables:

- `LISTEN_PID`: the socket is for this process only when it equals the server's own pid. A value naming another
  process, or none, binds `--host` and `--port` as before.
- `LISTEN_FDS`: how many sockets follow, from file descriptor 3. `1` is adopted; more than one stops the server with an
  error, since it serves one address.

The adopted socket's backlog and options stay as the manager set them, `--host` and `--port` are ignored, and the
startup line and the board's instance name (`starpulse-<port>`) name the socket's port. A `.socket` unit's
`ListenStream=` sets that address; `Accept=no` (the default) hands the server the listening socket itself.

The page is a FastAPI app (`PageApp`) serving every route of the table as one flat route (`FastRoute`), with no Starlette mount, served by Hypercorn on one socket, on its own thread. The plain port
answers HTTP/1.1, and HTTP/2 to a client that opens with the HTTP/2 preface (prior knowledge, `curl
--http2-prior-knowledge`); a TLS port negotiates `h2` or `http/1.1` through ALPN. HTTP/3 comes from a proxy in front, such as Caddy.

Release note: without a proxy in front there is no HTTP/3 (a TLS port sends no `alt-svc`), and `starpulse doctor` has no
`h3` check.

TLS is on when `starpulse.toml` sets both `tls_cert` and `tls_key`, paths relative to the config file's directory. Setting one without the other, or naming a
file that is not there, stops `serve` at start with the reason. With neither, the port is cleartext. A change to either key, or to the bytes of either file (a renewed
certificate written in place), replaces the Page API child on `starpulse reload` beside the old one on the same socket, with no `serve` restart and no dropped connection; a renewal hook runs `starpulse reload`. A reload that cannot read either file changes nothing and fails naming it. A client's certificate trust is its own, so `curl --cacert <cert>` or a browser that trusts the certificate reaches the HTTPS port.

The handlers are blocking, so each request runs on a pooled worker thread (`REQUEST_THREADS`, 128, the listen backlog)
and a crowd of pages queues for a worker rather than starting a thread each, until every worker is busy: the admission
middleware then answers any request, whatever its route, `503` with `Retry-After: 1` before a route sees it. The pooled workers keep the default thread
stack size, where the previous server gave them 256 KiB: the free-threaded build's RSS check (`test_crowd_rss.py`) runs
only on 3.15t. On that build mimalloc keeps freed pages resident until its purge delay lapses (3.6 GB resident
against about 1 GB live in one deployment, 1.5-1.7 GB with no delay), so `serve` sets `MIMALLOC_PURGE_DELAY=0` in every
child it supervises unless its own environment already names a value, which the child keeps.

Every request but `/mcp` has a 30-second limit from its arrival (`REQUEST_LIMIT_S`). A
[switch of account](#switching-a-task-to-another-account) has 60 seconds more, the time the task actor has to answer
it. A request not answered by its limit is told so: a `GET` or `HEAD` gets `504`
`deadline_exceeded`; any other method gets `503` `write_outcome_unknown` with no
`Retry-After`, since its thread runs on and may still save the write. A response already started is left unfinished,
which closes an HTTP/1.1 connection and resets an HTTP/2 stream. An event stream is exempt once its response has
started. The thread keeps its place among the request workers until it returns. An API, metrics or intake request ended
this way has `starpulse.past_limit`, an error status and no status code on its route's span, and a warning in the log
names its method and route.

An event stream (a read answered as `text/event-stream`) leaves the request pool for as long as it stays open and is
counted against `STREAM_LIMIT` (256) instead, so a crowd of long-lived streams never takes the worker a short request needs. A
stream past the limit gets `503` with `Retry-After: 5` and the client reconnects. The same middleware owns the
stream's place: it is taken when the handler admits the stream and given back once, when the request ends, whether the
client left, the server stopped the stream or the handler refused it after admitting.

A request answered without reading its body, such as a push refused for its size or sent to a route that does not exist,
has the rest of the body read and discarded as the response starts, so a stop is never held by a client still sending.
Every method reaches the sign-in gate first, as a middleware ahead of the routes.

Each handler is a Starlette `Route` of its own, in match order: the streams, the reads, the writes (each with the
methods it answers), the page (`/`, `/board`, `/runs` and `/flow/<flow>` for a known flow) and last the build's files by
`StaticFiles`, which sets `ETag` and `Last-Modified` and answers a conditional request `304`. A file under `/assets/`
is kept for a year (`immutable`). A path under `/api/` is never a file (the `served` path convertor refuses it), so an
unknown one is `404`. A method a path does not take is Starlette's `405` with its `Allow`, `PATCH` and `OPTIONS`
included; a `HEAD` of a read or a stream is the headers of its `GET` with no body, and opens no stream. A
`POST` to a push this deployment leaves unconfigured is `404`.

`GZipMiddleware` (subclassed as `Gzip`) compresses a body over 64 KB at level 6 for a client that accepts gzip, on a
thread, and each event of a stream with a flush so a page decodes it as it arrives; `gzip;q=0` is a refusal. A
snapshot body or a `/api/v1/tasks` page (`Encoded`) carries its own gzip, level 1, made by the request that encodes it,
and is sent as it is. A script or stylesheet over 64 KB under `/assets/` is compressed once and that gzip is kept in
memory for later loads, since a file there never changes under its name. A file of 64 KB or less is sent uncompressed.

The snapshot is taken and encoded for each request that asks for it (`views.adapters.inbound.snapshots`); no process
holds a Task, an encoded snapshot or its gzip between requests.

A stopping server first tells the feed it is restarting, waits up to 8 s (`DRAIN_S`) for the requests it took, ends
every open stream and closes. A page's stream ends last, as the idle connections close, so the reads it sends on
reconnecting reach the next server.

### Child processes

`serve` is a supervisor over four children: `writer` (the store's writer, below), `pulls` and `contexts`, each a `starpulse worker <name>` process, and `api`, the API (`starpulse api`). `pulls` is Delivery, with its task actor and intake receiver; `contexts` is the one process that runs every other background context as a thread: `scheduler`, `runs` with each run adapter a `[[runs]]` instance names (`github-actions`, `systemd`, `temporal`), `signal-folds` (the per-session folds of the harness signals the per-task spend route reads and whose calls and first-request prompts it counts into the session series on `/metrics`), `flow-aggregates` (the done, transition, lane-duration and job-duration series and the no-event gauge, counted from the lane and machine streams and which start at zero when the worker is replaced), and `board` (the Start Criteria dating). `serve` starts each as a child, restarts it with a growing delay (1 s, doubling to 60 s; a child that ran a minute restarts at once) when it exits, and stops it when `serve` stops on `SIGTERM` or Ctrl-C. The children read the same config and `database_url` and meet `serve` only in the event log. No unit file is needed to run StarPulse, and no setting turns a child off. The run adapters a config names do not change the set of children, which only `[bridge] mcp_listen_port` (below) extends.

The `writer` child starts first and is a Rust program, `starpulse-writer`, installed beside the interpreter. It makes the writes of the scheduler, page, harness and adapter settings, and pull request saves, a card's pull requests, session bindings, spend, task links, and a stored task's edits, moves, criterion checks, comments, dependency changes, parks, archives, restores and actor memory, and judges the rules that refuse them: a worker sends each as a named, typed write over a Unix socket beside the store file (`<store>.writer.sock`, or `/tmp/starpulse-writer-<hash>.sock` when that path is too long to bind), mode 0600, and is answered only after the commit, or with the rule that refused the write, which kept none of it. `serve` binds the socket and keeps it, so a write sent while the writer is replaced waits in the backlog; a second `serve` on the same store leaves it, and its workers' writes go to the first one's writer. An offline command, and any process with no socket to reach, writes the store itself. A caller waits 30 s at most. When the writer ends without answering, a write safe to repeat, as every settings write is, is sent again (a spend carries an id the store keeps for a day in `spend_writes`, so it counts once); when no answer arrives, a request is answered 503 with the code `write_outcome_unknown` and no `Retry-After`, since the write may have been saved. A writer told to stop commits and answers what it has read, tells the callers it has not read to send again, and exits. It is also the one publisher of the event outbox: after each commit it sends the waiting events to the `[bridge]` NATS server and deletes the ones the stream took, in a write of its own that joins the next batch; an event it had not published when it stopped is published at its next start.

The `api` child serves the page and the HTTP API. `serve` binds `--host` and `--port` once (or adopts the socket the service manager passes in), keeps that listening socket for the life of the process and starts `starpulse api` with it on the descriptor named by `STARPULSE_LISTEN_FD`. `serve` first builds the page's machines and board from the config and exits 1 with the reason when it cannot, so a bad `starpulse.toml` or `board.yaml` stops `serve` rather than a child that exits at every start; the child serves the page build of the release it runs from (`STARPULSE_STATIC` names another directory, as a test's stub page), so a reload after a merge that rebuilds the page serves the new build. The child reads the Board from the read model the `contexts` child folds and starts no adapter watcher. A reload of the child starts the new one on the same socket, waits until it reports (`STARPULSE_READY_FD`) it is about to serve, or 30 s (`warm`) at most, then stops the old: the old one stops accepting, finishes its in-flight requests (up to 8 s) and exits, so a connection made meanwhile queues in the backlog and none is refused. The child serves the snapshot the Board writer stored and builds none, so a connection that queued across a restart or a reload is answered from the store, never by a build in its request (a 503 with `Retry-After: 1` before the writer has stored one); an agent client (`starpulse` verbs) sends a GET once more when the server answered it with an empty reply.

The background contexts share one process so the interpreter, the imports and the database stack are paid for once, not once per context. A context that fails stops its thread alone and is restarted in place. A `starpulse reload` replaces the whole `contexts` child.

Every child is a `subprocess` child with its own imports, and still dies with `serve`: it holds the read end of a stdin pipe `serve` keeps the write end of. The Page API child inherits `serve`'s listening socket and the `pulls` child the intake receiver's socket.

`starpulse reload` replaces every child together and re-executes `serve`, but leaves a running NATS server, `mcp-listen`, `github-listen` or `remote-mcp` child until what it was started on changes. See [Reloading a running serve](cli.md#reloading-a-running-serve).

With `[bridge] mcp_listen_port` set, `serve` also supervises an `mcp-listen` child, which holds the agent sessions' MCP `subscriptions/listen` streams. A session reopens a stream it lost, and the bridge's restart check asks only this child, so `/mcp` requests whose `Mcp-Method` header is `subscriptions/listen` must reach that port, and no other, through the proxy in front of `serve`: while the child is not yet bound, the proxy retries it rather than sending the stream to `serve`, where the check cannot see it. Every other request stays with the `api` child. A reload keeps the running child unless its own module, its server packages or its port changed. A new `api` child, once the one it replaces has ended, posts the fingerprint of the served tools to it, and a changed fingerprint sends each stream `notifications/tools/list_changed`. A session that connected while the board could not be read lists `board_incident` alone, and the fingerprint does not change when the board can be read again, so the `api` child posts it twice (a blank one, then the real one) at the first read of the board after such a session, which sends each stream the notification. The bridge then restarts only a stale session that holds no stream told of the change.

With `[bridge] remote_mcp_port` set, `serve` also supervises a `remote-mcp` child, a second MCP endpoint at `/mcp` on a loopback port of its own for sessions outside the host, which a tunnel may publish. Every request carries `Authorization: Bearer <token>`, the value of `STARPULSE_REMOTE_MCP_TOKEN` in the environment `serve` started with, else it answers 401; with the variable unset the child is not started. It forwards each request to the Page API's own `/mcp` as a cloud session's, so it lists what a session holding no task is listed, command tools included, and each write names the harness `claude-cloud` whatever the call names. Such a session has no worktree, so `command_run`, `command_show` and `deliver` take the checkout in `cwd`, and their steps run on the Claude Code account under `[[accounts]]` that sets no `CLAUDE_CONFIG_DIR`. It has no StarPulse session either, so `board_take`, `board_subscribe`, `board_unsubscribe` and `board_incident` refuse a call that names none. Anyone holding the token can do all of this, so publish the port only if that is acceptable. `serve` holds the port, and a reload keeps the running child unless the sources a call passes through, its server packages, flags or TLS certificate changed; its tools are the Page API's, so they are the new release's either way. While the child is replaced, new calls wait on the port and the old child answers those it took, so none is refused: one the Page API has not answered 8 s into the stop is answered with an error saying its outcome is unknown. The child calls the Page API at the loopback or bound address, so with `tls_cert` set the certificate must cover that address. The Page API's `/mcp` answers a caller on its own host, and from any other address, which the child's calls come from when `serve` is bound to one, only a request that carries the token in `X-StarPulse-Cloud-Token` and names `claude-cloud` in `X-StarPulse-Writer`, which it serves as a cloud session.

`serve` also holds each child to a memory limit, sampled every 5 s. Past the soft limit it replaces the child: the old one is stopped (killed after 10 s if it ignores `SIGTERM`), then the new one starts, so the new one finds the ports and leases the old one held free; the Page API alone starts its replacement beside it, on the shared socket. Past the hard limit it kills the child and starts a new one at once. Each action is logged as a warning naming the context, pid, size and limit. The size is the proportional set size on Linux (`Pss`, which divides each page processes share among the processes that map it) and the resident size on macOS, read with psutil; where there is no reader, `serve` logs one warning and runs the children without limits. The server targets Linux and macOS; native Windows cannot run it today.

| Child | `soft_mb` | `hard_mb` |
| --- | --- | --- |
| `writer` | 512 | 1024 |
| `api` | 4096 | 8192 |
| `contexts` | 1536 | 3072 |

`[worker_memory.writer]`, `[worker_memory.api]` and `[worker_memory.contexts]` override either key for a child (whole megabytes, 1 or more; `soft_mb` below `hard_mb`). An unknown child, an unknown key or a soft limit not below the hard one is refused at load by name, and so is a per-context key from before the contexts shared a process (`[worker_memory.pulls]`, `[worker_memory.scheduler]`, `[worker_memory.temporal]` and the rest): the message names `[worker_memory.contexts]` as the replacement. The `api` child holds the telemetry window and the read model, so its limit is set above the peak the deployment measures.

`GET /api/v1/health` is the api child's readiness: each context stamps its start in the `ready:<boot>` worker state of the
boot token `serve` handed it (`STARPULSE_BOOT`), so a stamp left by an earlier boot, or copied with a store, never counts,
and a second `serve` on the same store never replaces the live boot's stamps.

A start publishes when that readiness first holds, so a deploy waits on an event instead of polling. `serve` notes the
wall-clock time of its start, or of the `starpulse reload` that replaced its children, in `STARPULSE_RESTARTED`, which a
re-exec that adopts the reload's children keeps. The api child publishes `starpulse.<board>.serve.ready`
(`{restarted, ready}`) once its readiness report first reads ready, checking it every half second until then. That report
counts only the contexts this restart started (each stamp holds `STARPULSE_RESTARTED`): a reload keeps the boot token, so
`/api/v1/health` stays ready on the replaced contexts' stamps while the event waits for the replacements. And
`serve` publishes `starpulse.<board>.serve.crashed` (`{restarted, at, worker, code}`) when a worker exits non-zero soon
after it started. Both go straight to the bridge's NATS server, so the board stream keeps them without the bridge
context, and a publish the NATS child is not yet up for is tried once a second for a minute. Each also carries `unit`, the systemd invocation `serve` runs under (`INVOCATION_ID`), so
`starpulse wait-ready`, which reads the first of a start at or after a given time, kept or still to
come, can take only the live unit's events and pass over another `serve` publishing on the same server and board.

### The NATS server

`serve` always supervises the writer, the Page API and the contexts worker and one more
child, `nats`, beside them (`starpulse/runtime/nats_server/server.py`), and `worker_memory` does not limit it. It
fetches the pinned `nats-server` release for the platform (Linux and macOS `.tar.gz`, Windows `.zip`), checks the archive
against the SHA-256 pinned beside the version in `nats_server/server.py`, and keeps the binary in the
user cache (`$XDG_CACHE_HOME/starpulse`, `~/Library/Caches/starpulse`, `%LOCALAPPDATA%\starpulse`) beside the digest it was
verified as. It runs on `127.0.0.1:<port>` only, with JetStream on and its store in `store_dir`; the supervisor restarts
it on exit, and it stops with `serve`. A download that fails its checksum, or a cached binary that no longer matches its
digest, starts no server: the child exits naming the two digests and is retried with backoff. NATS is required: the first
start needs network access to GitHub for the download, and a first start that cannot fetch, verify or start the server
(a port another server holds) refuses the config, and `serve` exits 1 with `serve: NATS is required and its server did
not start`, the child's reason above it. A change to `[bridge]` restarts `serve`.

### The bridge

The `contexts` child also applies what sessions report (`intake.session.report`) and runs the bridge (`starpulse/bridge/`), which publishes the event
log to the NATS server above. It reads `board:lanes`, `machine:events` and `runs:pipelines` in log order from its own checkpoint, `bridge:nats`,
which it saves after each entry the server acknowledged; a restart resumes at the first entry not published. A first start
has no checkpoint and starts at the newest entry, so a subscriber is given the latest state and never the history. The
server being down, or its store deleted, only delays an entry: the bridge declares the stream `starpulse-<board>` again
(`starpulse.<board>.>`, file storage, the newest 100 messages per subject, each for 90 days; a subscriber to a subject
whose newest message is older is replayed nothing) and retries until the entry lands. Delivery is
at least once: each message carries its entry's event id as `Nats-Msg-Id`, which the stream drops a repeat of within its
duplicate window, and a subscriber that must not act twice dedupes on the `event_id` in the body.

A subject is `starpulse.<board>.<entity>.<id>.<event>`, `<board>` being `[bridge] board`:

| Entry | Subject |
| --- | --- |
| `board:lanes` lane move | `starpulse.<board>.task.<task>.moved` |
| `machine:events` naming a pull request | `starpulse.<board>.pr.<number>.<event>` |
| `machine:events` of a task, no pull request | `starpulse.<board>.task.<task>.<event>` |
| `machine:events` of the `pr-checks` machine's `CHECK_REPORTED` | `starpulse.<board>.pr.<number>.check.<name>` |
| `machine:events` of the `pull-request` machine's `CHECKS_PENDING`, `CHECKS_PASSED` or `CHECKS_FAILED` | `starpulse.<board>.pr.<number>.checks.<pending\|passed\|failing>` |
| `runs:pipelines` pipeline change | `starpulse.<board>.pipeline.<repository>-<number>.changed` |
| `machine:events` of the `alert` machine's `FIRING` or `RESOLVED` | `starpulse.<board>.alert.<rule>.firing` and `.resolved` |
| `machine:events` of the `alert-notice` machine's `NOTICE_RECEIVED` | `starpulse.<board>.alert-notice.<digest>.notice_received` |
| `machine:events` of the `deploy` machine's `APPLIED` | `starpulse.<board>.deploy.<component>.applied` |
| `machine:events` of the `job` machine's `SUCCEEDED` or `FAILED` | `starpulse.<board>.job.<job>.succeeded` and `.failed` |
| `machine:events` of the `machine-definition` machine's `ACTIVATED` | `starpulse.<board>.machine-definition.<machine>.activated` |
| `machine:events` of a board doc's archive | `starpulse.<board>.doc.<doc-N>.archived` |

`<event>` is the machine event lowercased without a leading `PR_` (`PR_MERGED` and `MERGED` are both `merged`;
`CHECKS_FAILED` is `checks_failed`), except on the two checks rows above. A pull request number is the event's `data.pr`, else the `/pull/<n>` in the `ci`
machine's event id. A machine event of a run alone is published only for the run-keyed machines
(`bridge/subjects/naming.py` lists them), and every other stream is not published. A character of a token that
NATS reads as structure (`.`, `*`, `>`, a space) becomes `_`. The body is JSON built through the `bridge-messages`
contract (`BridgeMessage`): `event_id`, `stream`, `at` and the entry's `fields` as its stream's record (`LaneEvent`,
`MachineEvent`, `PipelineEvent`). An entry the model refuses is logged at error and not published; it stays in the log.

The same thread keeps one durable consumer per session on the stream (`starpulse/bridge/following/consumers.py`), named for the
session (`--session`, else `STARPULSE_SESSION`, as a token) and starting from the newest message of each subject. Its filter
subjects are the session's subscription, and the origins of each subject ride in the consumer's metadata, so StarPulse
keeps no table of them. Three things add subjects:

- A move of a task: the session holding it (the task's assignee) gets the `claim` subjects of the `[bridge.subscriptions.<kind>]`
  table named for the task's `kind-*` label, with `{task}` the task id, and the `pr_opened` subjects of each pull
  request the task already cites, so a session claiming after its PR opened still hears its conflict. The holder of a task of any
  kind also gets `incident.global.>` and the incident topics its table names. A session that took subjects from the task and
  no longer holds it, or whose task is Done or Archived, drops them (a finished task keeps its assignee, so
  the lane decides). The bridge makes the same check for every task of every consumer once at start, so a consumer an
  older release left on a finished task's subjects loses them; a consumer left with none is
  deleted. A session whose process ended keeps its consumer while it holds a task, since the `resume` hook wakes it from it.
- A `PR_OPENED` machine event naming a task and a pull request: the holder gets the kind's `pr_opened` subjects, with
  `{task}` and `{pr}`.
- `board_subscribe`, which asks the bridge to add full subjects in one consumer write under the `explicit` origin until `board_unsubscribe
  <subject>`; a task change leaves it alone, until the session has ended and the task it was bound to is finished,
  whichever comes last: the bridge then removes its `explicit` subjects (at the `SESSION_ENDED`, at the task's finishing
  lane move, or at its start for a session not running), so no later event resumes it. A session bound to no task, or
  holding an open one, keeps them. A subject written `incident.<topic>.<key>` (or `incident.<topic>.>`) is taken whole, not relative to the board;
  a skill step that starts using a shared thing subscribes to its topic this way (`incident.preview.>` before a preview starts).
  A task's session event (`session_started`, `tool_used`, `session_stopped` and the rest of `session-events`) wakes the session only through a subject that
  names the event; the bridge publishes one only when a subscription names it, so a wildcard such as `task.<id>.>` never sees it (delivery still acks one a wildcard reached with no line).
  Any other event only a wildcard covers wakes the session once per wording on its subject: a later one that reads the same is acked with no line.

A task whose kind has no table, or that names no kind, takes `[bridge.subscriptions.default]`; with no `default` table,
or a rule with no subject, it subscribes its holder to the incident topics alone. A file that declares no
`[bridge.subscriptions.*]` table has a `default` of `claim = ["task.{task}.>"]`, so an answer wakes its holder; declare an
empty `[bridge.subscriptions.default]` table to turn that off. A session left with no subject has no consumer.
A subject in a rule is relative to the board and may not name `starpulse`; `serve` refuses a rule naming a value its
event does not know. `board_subscribe` and `board_unsubscribe` ask the running bridge on
`starpulse-bridge.<board>.subscription`, and the bridge applies the change under the same lock as its own grants, so it
alone writes a session's consumer; with no bridge running they exit unavailable.

#### Incidents

`board_incident` posts a shared fault to its topic through the task actor. A topic names a shared thing tasks use,
declared as `[bridge.topics.<topic>]`; an open of an undeclared topic is refused (exit 1 from the verb, 400
`incident_topic_undeclared` from the API) before any owner is filed.
The tool asks the actor to open the incident (`POST /api/v1/incidents`, `type` the topic, kept in the event log's
`incidents.requested` state until the actor makes it, so an open asked while the actor is down is made when it returns)
and touches no task itself; the request carries the finder's `failure` (required, the operation and its error line), kept per finder.
The actor holds the owner task: it joins the open one recorded for source
`{producer: incident, key: <topic>.<key>}` (each token as `board_subscribe` writes one), else files one, so two finders never make two;
`owner` names an existing open task instead. It records the incident on the owner task's memory, labels it `incident`,
states the failure, the finder's session and its tasks in a filed owner's description (a joining finder, or one naming an `owner`, comments its own on the owner), parks the finder's own task on it and publishes `incident.<topic>.<key>` to the NATS server as a plain message, which the
bridge's one stream also keeps (it takes `incident.>` beside the board's own subjects, an existing stream gaining it at
the bridge's start). A second open of the same topic and key joins the recorded owner, parking the joining finder's task
and publishing nothing. A server whose task actor is off answers 501, and the verb fails.

The board parks no other task. A session whose open tasks are all Waiting is sent no incident line, so none resumes it;
instead, while a `global` incident is open, the actor records its owner as a further dependency of each Waiting task (at
the open, when a task enters Waiting and at the actor's start), so the task waits on both. A task waiting on an event or a
milestone keeps that wait and is released only once it and the owner have both cleared. Each other session subscribed to the topic hears the incident as one line naming the owner and
finder, judges whether it touches its own work, and if it does works on to the step that needs the broken thing, then
parks itself on the owner (`board_park` `until`). A session subscribes to `incident.global.>` and to the topics
its task kind's `[bridge.subscriptions.<kind>] topics` name while it holds the task, and to a topic it starts using
(`board_subscribe`), so one that holds no task and asked for nothing hears no incident. The scheduler refuses every Ready task while a `global` incident is open, and admits while an
incident of any other topic is.

`requires` in a topic's table lists the ref kinds each open of it must cite (`requires = ["pipeline"]`): an open whose
`cites` names no ref of one answers 400 naming the kind, the verb fails with that reason and nothing is filed. A
board-down publish the board never received is not checked, so declare none for `global`.

Only the board-down topic, `global`, publishes straight to NATS from the verb, so it works while the board's API is
down: the publish goes out with `task` null and the finder's rerun once the board returns has the actor file the owner and
park the finder; with the board up the actor still records and parks for it but does not publish it. The bridge reads
`incident.global.>` through its durable consumer `bridge-global-incidents` and asks the actor to record each one it
missed. When NATS does not answer (the server is `serve`'s child, so a stopped `serve` takes it down too) that verb still
succeeds with `published` false once the actor was asked, and exits 3 only when the board did not answer either. The
verb prints `requested` (the task actor was asked) and `published` (the verb itself published). A task in the done state
no longer holds the incident. `--failing-pull` parks the finder's task only while its open pull request's checks read
failing. The parked task waits on the owner as on any dependency, with a comment naming the incident, and is released
when the owner task is Done.
That dependency's link row carries the kind `incident` and the incident's source (`Dependency.kind` `INCIDENT` and
`source` in the API); only the actor sets them, so a PATCH naming `dependencyKinds` is refused. The owner's record lists
the tasks it parked, and `Task.incident` answers that record with the owner's fix pull requests. The card and the task
view name the owner from the row, which archiving the owner keeps and an edit dropping the dependency removes.
The owner, a task the owner depends on and a finder's task in Review or Needs attention are never parked, except a Needs
attention task stuck on a holder that made no progress: a join, or any unfinished dependency, moves it
to Waiting and drops the mark. The actor's `covering(task)` read answers the owners of the open `global` incidents, which
hold every task but their owner and the tasks it depends on, whatever its lane. A raw publish to the subject, with no verb, has no owner task.

A fix shipped by hand closes an incident as a delivered one does, once the owner's holder attaches it with a `delivers`
Link: no title or branch pairs a pull request with the owner.

A topic subscribes the sessions to its incidents: the bridge gives the holder of a claimed task `incident.global.>` and
each `incident.<topic>.>` its kind's rules name beside the task's own subjects, dropping them
when the task finishes or passes to another session, so a session told of one incident is not woken by the next after it
has moved on. The notifier posts one line per incident (known by its subject and owner task, a board-down one for six
hours from the one heard). The line reads `incident.<topic>.<key>: task=<owner task> finder=<session> (<time>): judge
whether it touches your work; if it does, work on to the step that needs it, then board_park until <owner task>`. A
consumer created after an incident was published, and a session of an incident whose owner task is done or archived,
are delivered none.
An incident older than six hours is acked with no line, so a consumer first granted the subject is not woken by every
old key the stream still holds. The publish needs no API, but the line needs the bridge and the session's registration,
so a stopped `serve` delivers nothing and the finder's owner task is the record.

#### Freezing a session

A policy's `freeze` halts the session that holds the task at once, without waiting for it to settle, and `thaw` resumes it
in the same turn. The `claude-code` adapter does it on Linux with the cgroup freezer
(`starpulse/sessions/adapters/outbound/cgroup_freeze.py`); on a system without it, and for `cursor`, the adapter has no
`freeze` ability and the action fails. A session opened through an account's adapter is frozen and thawed on
[that machine](adapters.md#sessions-on-another-machine), whatever StarPulse's own host can do; there its processes are
those whose command names the session (`--session-id` or `--resume`), and finding none fails the action. It freezes the control group of the session's process, then each other group a
process it started runs in, so a running command halts too. A group your user cannot write is a unit of the system
manager, frozen through systemd's `FreezeUnit` and `ThawUnit`, which need a polkit grant. A group that also holds the server, another
session or the process that started this one is not the session's own: it is left running and the action fails. That is
so of a session in Claude Code's background mode, which runs in its daemon's group unless the machine moves it into one
of its own.

A frozen group carries a mark, `/run/user/<uid>/agent-scope-holds/<group name>/task-<n>`. `thaw` removes the task's marks
and thaws a group only when no other mark is left and `/run/user/<uid>/overload-holds/<group name>` is absent, so a halt
of your own can hold the same group. Every StarPulse instance of one user shares these marks, by task number. A script
may read them to tell a halted session from an idle one. For a session opened through an adapter, the marks are on its
machine.

#### Notifying a session

`board_subscribe`, run by a Claude Code session, also registers how to reach it: the inbox socket and token the
harness gave its process (`CLAUDE_CODE_MESSAGING_SOCKET`, `CLAUDE_CODE_MESSAGING_TOKEN`) and its working directory, in an
owner-only file `starpulse-sessions/<session>.json` beside the config. The token never reaches NATS and no command prints
it. A project can also register a session's inbox from its own harness hooks, at its start, each prompt and stop, so a session
that never ran `board_subscribe` is registered and notified of the subjects it holds (a claim's, an incident's). StarPulse
ships no hook for this. `board_subscribe` adds
subjects under the `explicit` origin, so a session subscribes explicitly to be woken by a change it holds no claim on; a
session registered with no subject keeps its events on its consumer.

Once a second the bridge lists the consumers with messages waiting and, for each registered session, fetches a batch and
notifies the session's harness (`starpulse/sessions/ports/notify.py`). A session that holds a frozen task is sent
nothing: its messages wait on its consumer until the task is unfrozen, and the consumer metrics leave it out. Claude
Code's adapter
(`starpulse/sessions/adapters/outbound/claude_code/notify.py`):

- posts one line per event, `<subject>: <event> <task> <data> (<event id>)` (the first 20 data pairs; every key and value
  loses `<`, `>` and line breaks and is cut at 120 characters, so none can close the envelope), to the session's inbox
  socket, wrapped in the
  `<cross-session-message from-mode="bypass">` envelope that Claude Code accepts from an attested sender in
  `bypassPermissions`. That socket is the one the session's hooks last registered;
- resumes a session of no task whose process has ended, under the same session id, with one prompt holding the newest
  event of each subject, so ten events on one pull request read as one line. It reopens the conversation as
  `claude --resume <id>` through its account's `adapter`, in the session's directory, and the prompt is written to the
  inbox the session registers. It does not resume the same session again for 120 s, unless the
  new process registers its inbox first;
- resumes no ended session of a task, one holding it or hearing its events as its former holder: it hands those lines
  to the task actor (with `task_actor` and `start_sessions` on), which makes the one session start with them, unless
  another running session holds the task. The built-in starter puts them in the session's one line, after `Resume <task>`;
- leaves the events unacknowledged when the session did not take them, so the server redelivers them after its ack wait.

Each session's consumer is handled apart, so a session whose machine is slow to answer whether it runs holds back no
other. No session is handed two batches at once, one it takes over from a former holder included.

Before it notifies, the bridge drops the lane moves `[bridge] quiet_moves` names, by destination lane and writer (the
move's `actor`, or `self` for a move the receiving session wrote), and acknowledges a
batch left empty without notifying or resuming anyone. The subjects stay published, so a consumer's newest-per-subject
start still reads the latest move. With no table every move is delivered. A move made by a policy's `post_event` with `wake_holder` false is quiet whatever the table says: its entry carries `quiet`. A move the session holds only through `board_subscribe`, on a task it has no claim
on, is delivered whatever its lane or writer. A deployment quiets the moves its holders take
no action on (a move it wrote itself, a merge's Done, a green PR's Review) and keeps the ones that take work from a
holder or hand it back, such as an operator's close or a red PR's return to the working lane.

The bridge also drops a move published late, whatever the table says: one to a lane the task has since left for another
it entered after the move. It is acknowledged with no line. A move the session holds only through `board_subscribe` is
still delivered.

A `pr.<n>.conflicted` event reaches a task's holder only while the task is in the working lane: otherwise it is acked
with no line, unless the session subscribed to it with `board_subscribe`.

A failing checks verdict (`pr.<n>.checks.failing`) whose every failed required check `[bridge] quiet_checks` names is
acked with no line too, unless the session subscribed to it: a deployment names there a check that a policy's command
answers, and has a policy tell the holder.

A dependency edit that parks held work reaches its holder another way. When `PATCH /api/v1/tasks/{id}` makes a working-lane
task wait on an unfinished task, and the writer is not the session holding it, the Page API publishes `FEEDBACK` on the
task, telling a running holder to stop work and end its turn. The holder's own park or edit publishes nothing.

A resumed process has a new socket and token: it registers again by running `board_subscribe` for any subject.

### Switching a Task to another account

`POST /api/v1/tasks/{id}:switchAccount` starts a new session on another account for a Task, from the board and the
pushed branch: no transcript is copied, and work the old session did not push stays on its machine. Switching a whole
account is that request made once per Task. A refused switch leaves the Task with its old session.
A switch StarPulse stops in the middle of counts as made: the new session takes the Task if it had started, else
recovery of a lost session starts one, which may be on the old account.

StarPulse closes the old session once its account's route answers, at the switch or when the account comes back. From
the switch it refuses the old session's `deliver`, `command_run` and `command_show` calls, drops its subscriptions and,
for Claude Code, blocks its prompts. A block reaches only a session that can reach StarPulse, so one cut off both ways
runs on. Nothing stops a command already running, a `git push` run by hand or the old session's comments and edits on
the board, and a new session on the same machine works in the same folder.

### The model and effort a session runs on

Each session records the model and effort it runs on and why it started; `GET /api/v1/sessions?filter=taskId="<uuid>"`
lists every session of a Task, ended ones too, with `reason`, `replacesId` and `profileChanges`, oldest change first. A
session that replaces or reopens another keeps that one's model and effort unless the start names them, mapped through
the tier on another harness; a reopened session has the start's reason appended to its `profileChanges`. Any other
start takes the Task's own model and effort, else the default of its kind and size, which `GET /api/v1/taskKinds` gives
as `defaultProfiles` by size.

A change inside a running session is read from its events: a main-thread model call, Claude Code's `PostModelSwitch`
hook and Cursor's hooks. Each is recorded once, with the reason `operator_changed` unless StarPulse asked for it.
`POST /api/v1/sessions/{id}:changeProfile` asks the task actor to restart a holding session on another model or effort;
`reason` left out is stored as `unspecified`. The `board_change_profile` tool, and `board_start` naming a model or
effort, refuse a call with no reason.

A session's `offDefault` says whether it runs another model or effort than the default of its Task's kind and size now
gives on its harness. It is computed on each read, so a change of the defaults or of the Task's size can change it.

### Moving a Task to another harness

A `POST /api/v1/tasks/{id}:start` that names another harness than that of the Task's running session moves the Task: a
`Resume` session on the harness named takes it, on the account the pick chooses, and the old one is closed as a switch of
account closes it, with the same limits. The session moved off is the one bound to the Task, which the board may not show
as its holder yet. A start that names the same harness, or none, goes to the running session.

While that session is at work, in a turn or with a background helper (on Claude Code, a background command too) running,
the start is a 409 and nothing changes; one stopped on its usage limit is not at work. A Cursor session on another
machine is judged from its transcript there, and counts as at work while that cannot be read. The start is a 409 too when
the board shows as the holder another running session, or no session of the Task, as a person, for a session StarPulse
opened through no account's adapter, and
for a frozen Task, and in a lane that takes no dispatch, as Waiting, unless the session is stopped on its usage limit,
which the start then replaces. A move whose new session does not start leaves the Task with its old one.

### Browser timings

With [`faro_url`](#settings-reference) set, the page loads the Grafana Faro SDK after its Board has drawn and sends the web vitals and its own timings,
in ms, as measurements of type `board`, to that collector, every page load. Each is timed from the reader's input, or from the navigation where the
page opened on what it times, to the frame that shows it, and none is sent when the page was hidden in between:

- `board_drawn`: the navigation to the first Board. It carries `board_framed`, `0` when the browser gave the page no frames for some seconds
  beforehand (a window it was not drawing), else `1`.
- `view_switch`: a switch to another view.
- `task_modal`: a task's modal, until it holds its record.
- `fly_to`: the Star Map's fly to a level's fit.
- `level_paint`: the first frame of a Star Map level below the Board. A page that opens on one carries `board_framed` too.
- `clusters_paint`: the first draw of the Clusters chart, once a page load.
- `frame_time`: one value for each fly or change of level on the Star Map, the 95th percentile of the gaps between its frames.

It captures no console
output, errors or requests; each line it sends does carry the page's address (its `?task=` with it), the browser's user agent and, as the page id, one
id per load. The URL is a Faro collector's, such as Grafana Alloy's `faro.receiver`: either absolute, with the page's origin allowed by
the collector's CORS setting, or a path on the page's own origin that a proxy in front of `serve` forwards, since `serve` answers no such path itself.
Unset, the default, the page fetches no SDK and sends nothing.

### What the page shows when the server restarts

The page keeps its last Board on screen while the connection is down and says why in the navigator's header, where the dot
and the `live · <time> MST` line sit. The note replaces that line until the connection is live again; `<time>` is the
clock time of the last data the page drew.

A live page says nothing of a drop or an announced restart for 10 s (`GRACE_MS`): back to the server's whole Board inside
that time, as after a reload's hand-over, it stays `live`. The states below are what it says after that.

| State | Dot | Note | When |
| --- | --- | --- | --- |
| Live | green | `live · HH:MM MST` | The stream is open. |
| Restarting | amber, pulsing | `restarting · HH:MM MST` | The health stream sent `restarting` before the server exited. |
| Stale | amber, pulsing | `stale · HH:MM MST` | The connection dropped and the page still shows the Board it drew, until the new read replaces it. |
| Retrying | amber, pulsing | `retrying · HH:MM MST` | The stream dropped with no announcement. |
| Offline | red | `offline · HH:MM MST` | The stream has been down for 20 s, from the drop or the announcement. It keeps retrying. |
| New build | green | `updating when idle` | The health stream's `build` is a page build other than the one loaded. |

The dot does not pulse under `prefers-reduced-motion`.

The page reconnects at once after a drop, then waits 250 ms, 500 ms, 1 s, 2 s and 3 s between tries and keeps trying at 3 s.
Each connect replaces the page's Board with a fresh snapshot.

The page keeps nothing between loads. The Kanban's first cards draw from the task list of `ended=false`, `GET /api/v1/taskRelations?filter=done=false` (their unfinished waits, which the page takes from here and not from the task list), `GET /api/v1/board`, `GET /api/v1/machines/board` and the milestones not closed, and its stream starts from the older of the two lists' positions. Once they show it reads every machine's definition (`GET /api/v1/machines?view=FULL`), the sessions, the task kinds, the counts of the milestones its cards name (`GET /api/v1/milestones`), where the open tasks are on every machine (`GET /api/v1/machines/-/history?filter=open=true AND latest=true`) and the task list of `completedOn` (the last day, or as far back as a view keeps Done cards), plus the newest entries of the Done tasks among those finished that no one archived, which that read leaves out (a task that enters the working lane later has its own read by `taskId`); the Star Map reads the Board, the drawing that places its states (`GET /api/v1/machines/board/drawing`, and another machine's drawing when its level opens), the milestones not closed, the task list of `ended=false` and the `completedOn` and `archivedOn` lists of the last day, every machine's definition (`GET /api/v1/machines?view=FULL`, at most 25 a page) and the same open history; a machine's level that draws its own tasks then reads the newest entry of each that moved since the oldest Done card a view keeps, from `GET /api/v1/machines/<name>/history`, 500 a page, and of the finished tasks that moved before it. A search reads nothing more.
A view that draws jobs also reads `GET /api/v1/jobs` (`pageSize=250`, every page of it) and builds the job rows and panes itself; that list holds the jobs active or run in the last 24 hours (the Star Map also draws the read's `tied` jobs), and opening one reads `GET /api/v1/jobs/<name>`. Until its Board is read the page follows `GET /api/v1/health`'s event stream ({components, build, restarting, at}), which drives the link dot, the
build check and the clock. It then closes it and follows `GET /api/v1/stream`, which carries the health, each Task change from the list's `position` and, on the Kanban, each session, and follows the `GET /api/v1/jobs` event stream from that read's position. A change of that stream carries the job's row as the Board writer built it, which the server sends on without reading its database, and a run event that changes nothing the page draws sends none. A browser opens six HTTP/1.1 connections to an origin and a
cleartext port speaks HTTP/1.1 to it, so a tab holds one of them, one more once it reads the jobs and one more on the Clusters view, which follows `GET /api/v1/tasks?filter=ended=false` itself; a port with `tls_cert` negotiates HTTP/2 and has no such limit. A page holds what it drew through a drop, marked `stale` after `GRACE_MS`, until the next read replaces it; a server
still `reading` its board does not replace it. A position the server no longer holds answers `410` and is read again at once.

While the Board is replaying after a start, the feed publishes no delta, so a consumer such as the
scheduler never acts on a delta twice; the Board it reads then is the one the replay built. `FEED_EVENT_RESEND` in the feed
module is the table of kinds a restart resends: only `snapshot`.

The health stream carries what the page needs besides the Board:

- `build`: the page build the server is serving, the first 12 hex digits of the SHA-256 of `static/index.html` (whose asset
  names carry each bundle's hash, so a rebuilt page has a new id). The first build a page's first connection names is the build
  it was loaded from; a later connection that names another makes the page show `updating when idle`, once the server is no
  longer `reading`: a page reloaded onto a server still reading its board would draw the partial Board it holds.
- `restarting`: set for every open subscription when the server receives `SIGTERM`, before it exits, after it has waited up to
  one second in all for the open streams to write the frame. The server then saves the Board and stops.

A page that holds a new build reloads itself once nobody is using it: no task view, dialog or menu open, no field focused,
and no pointer, key or wheel input for 30 s. A tab in the background reloads at once. It reloads once per build: the page
records the build it reloaded for in `sessionStorage` (`starpulse.reloadedFor`), so a build that still differs after the
reload does not reload it again.

Until it reloads, a task view opened on that page shows `The board was updated since this page loaded.` with a Reload
button in place of the read-failure Retry, since the old build may read through a route the new one retired. The Reload
puts the task in the address (`?task=`), so the new build opens it again.

## Endpoint reference

Every HTTP endpoint `starpulse serve` answers, with its payload and refusals. The OpenAPI 3.2 document of every JSON route, which FastAPI generates from the routes it serves and which holds their schemas, is not tracked: the server builds it on the first read and keeps it, serves it at
`GET /api/openapi` and draws it at `GET /swagger` (Scalar's API reference, whose script the web build puts beside the page, so it needs no internet); the implementation of a pull request row is `PullRequests._row`.

### Conventions

The API is `/api/v1`, beside `GET /api/openapi`, and follows [Google's AIPs](https://google.aip.dev/), with named
exceptions: resources are read and written by UUID or key, names are camelCase, times are ISO 8601 and end in `On`, a list
answers `{<resource>, nextPageToken, totalSize}` and takes `pageSize`, `pageToken` and `filter`, an edit is a `PATCH` that
may send the `etag` it read, and a write names its writer in the body or, with no body, in the `X-StarPulse-Writer`
header. Each comment and recorded operator answer keeps that writer's `harness`, empty when the writer names none.

A refusal, the router's 404 and 405 included, is AIP-193's:
`{error: {code, status, message, details: [{reason, metadata}]}}`. `code` is the HTTP status, `status` its `google.rpc.Code`
name, `reason` the cause and `metadata` the cause's other fields, camelCase. The document's `ErrorDetail.reason` lists
every reason.

```text
Every write (POST, PATCH or DELETE) must be `Content-Type: application/json` (else 415) and carry no `Origin` or this
server's own (else 403), so a web page on another site cannot write through the operator's browser.
It listens on --host, 127.0.0.1 by default.
Every handler returns a model, and a refusal is one typed class per cause in `contracts/api/dto/errors.py`, a subclass of
its status's class. Branch on `reason`; `message` is for a reader, rendered from the fields (`skill`, `noun` and `ref`,
`stale` with `current`). A cause is raised as `Class(...).refused()`; `errors.refusal(status, body)` builds a site whose
cause has no class yet, coded by its status. A body its request model refuses answers 422 `INVALID_BODY`, or
`UNKNOWN_FIELD` for a key the route does not take, naming each faulty field (a string for an integer field is one); a
request model stays strict, and an operator ask outside its shape is the same 422; any other refusal a command makes
after the parse, such as a `filter` or a link URL, stays 400. A create answers 201, a write the task actor has yet to act
on answers 202, as `POST /api/v1/incidents` and `POST /intake/grafana` do, which queue everything they accept, and any
other write 200.
```

Every route group has its own file under `endpoints/`, one `<group>.md` each: the page and its stream, jobs, board, tasks,
operations (metrics, doctor, OpenAPI, health), machines, policies, harnesses and intake. A new endpoint is documented in its group's file, never in this one.


### Aggregates leave only through `/metrics`

StarPulse serves no report, trend or other aggregate over a date range. Counts and durations leave as `/metrics` series
(`starpulse_machine_moves_total{machine,from_state,to_state}` and `starpulse_machine_move_seconds_total` count the moves
of the `harness` and `pr-checks` machines as each is recorded; every process that records one keeps its own counts and
a restart starts that process's counts at zero). Each process serves what it counts on a `/metrics` of its own. The
board's figures, those read from the store, the board or NATS (`starpulse_board_*`, `starpulse_docs`,
`starpulse_open_pulls`, the alert owners, autopilot, storage, lag, child CPU, outbox and intake gauges), are the
`contexts` child's, on [`contexts_metrics_port`](#settings-reference). The Page API's holds only its request and write
durations, garbage collections, process, page and stream gauges, and what it counts itself. Prometheus is not required: StarPulse runs, and
its views work, with nothing scraping it. Anything older than 30 days lives only in a metrics backend that reads
`/metrics`, since StarPulse keeps no record of a Done task past 30 days, and its views show the last 24 hours.

A scrape of the `contexts` child answers when the NATS server does not. The figures that read it together wait at most
5 s for it, counting only that waiting, so slow local work leaves none of them out. The bridge's figure is asked of the
bridge outside those 5 s, on 2 s of its own. Each figure the scrape could not read is left out, whole or in part, and
`starpulse_scrape_figures_left_out` counts them (0 when all were read). The scrape still succeeds, so alert on that
gauge: `up` does not show a NATS server that is down or hung.

## Event store

`starpulse/event_log/store` writes a task's Events onto its row. It keeps no stream: a task's row in `tasks` is its
only record. The `EventStore` name stays because the board still speaks in Events.

- `EventStore.append("task", id, expected_version, events)` is the one write path. It folds the Events onto the row
  (`fold_appended`) and swaps `tasks.version` from `expected_version` to the last Event's version in the same
  transaction, so a write that read an older row raises `StaleVersion` and nothing is written. A new task takes its
  UUID and a `TaskKeyed` Event before its `TaskCreated`, in memory only, so a created row is at version 2. A kind
  other than `task` is refused: a milestone swaps `milestones.version` in `stored_milestones`, a task link is its row
  in `task_links`, and a run appends nothing.
- An append first validates each payload, strictly, against its type's model in `starpulse/contracts/tasks/events.py`
  and raises `InvalidPayload` naming the field, appending nothing; a type with no model is refused the same way. Every
  writer (the board's verbs, import, migrations) passes this check. `TaskHistory` turns the refusal into a failed board
  write.
- What a reader took from a task's stream is a column of its row: `plan_revisions` (the count of `PlanRevised`),
  `pins` (the session each `Claimed` pinned, once, at its first claim) and `lane_request` (the `LaneRequested` the task
  actor has yet to settle, with its version and time) and `seed` (a recorded `SeedReopened`, with the `SeedCleared`
  that cleared it if one did; nothing writes either now, and the task's entry to Done empties it). The task record serves it
  as `seed`.
- `state_times` holds the closed time the task spent in each state, `{seconds, stays}` by state key, a stay's length added
  when the task leaves the state (`import-history` totals it again from the machine events); `completed_on` is when it reached an end state other than the archive, null
  on an archived task and again once reopened; a dependency on a task is released while the task waited on is archived or done, restated by a
  save of either end and by a `board` machine activation.
- Everything a task waits on, and each link to another task, is a row of `task_relations`. A row of type
  `DEPENDS_ON_TASK`, `DEPENDS_ON_EVENT` or `DEPENDS_ON_MILESTONE` holds its task back while its `released_on` is null;
  every other type is a link, which holds nothing. The event and milestone rows are Start Criteria entries:
  `tasks.start_criteria` holds the entries that are no wait, and every read puts the waits back at their places, so the
  change stream serves `dependencies`, and the API `startCriteria`, whole. A milestone's close releases its rows.
- `EventStore.row(kind, id)` reads the row as stored and `head(kind, id)` its version. `StoredEvent.position` is the
  row's `seq`, the global, increasing position of the last Event folded onto it.
- Event-log pruning never touches these tables.

## Squashing the migration chain

The chain in `starpulse/event_log/migrations/` starts at one baseline, which keeps the id of the head the last squash
replaced (`migrate.PRE_SQUASH_HEAD`). What a squash does to a store:

| Store at | `starpulse migrate` |
| --- | --- |
| the squashed head | Changes nothing: its revision is the baseline's. The release before the squash still opens it. |
| an older revision | Refuses it, naming the release to run on it first (`migrate.BRIDGE_RELEASE`). |
| a revision a newer release wrote | Refuses it, as before the squash. |

A squash is a maintainer's manual change: no job, release step or CI step runs one. To squash:

1. Name the head being squashed (`starpulse revisions`) and the release that carries a store to it, cut before the
   squash is released. Every open change that adds a revision on an older parent re-parents onto that head first.
2. Build an empty store with `starpulse migrate`. Write the statements in its `sqlite_master`, without
   `alembic_version` and SQLite's own tables, as `versions/<head>_baseline.py`, with `revision` set to the head's id,
   `down_revision = None`, and the rows a new store holds.
3. Compare the baseline's schema with the old chain's, table by table, then delete every other revision and the code
   and tests only they used.
4. Add each deleted id to `migrations/squashed.py`, keeping those already there, and set `PRE_SQUASH_HEAD` and
   `BRIDGE_RELEASE` in `migrate.py`.
5. Say in the release notes which release a store older than the head must run first.

A store already at the head needs no step. To roll back, release the earlier version: it opens the same revision.

## Machine registry

`MachineRegistry` (`starpulse/event_log/store/machine_registry.py`) keeps every machine definition ever
activated in `machine_versions`, keyed by the hash of the whole compiled definition (writers and `migrations`
included), and one active hash per machine in `machine_active`. Nothing prunes or rewrites either table. A retire drops
the active row and keeps the version it named in `machines.last_version_id`, which a retired machine's reads answer; one
retired with none kept answers its newest version.

- `MachineRegistry.append(...)` is `EventStore.append` for a command: it checks each State an Event names against the
  active `board` version and stamps the Event's `definition_hash`, so each Event names the version that
  wrote it. It checks State existence only, not the legal From-To move.
- A change that drops or renames a State holding live Tasks is accepted only with a top-level `migrations` map in the
  machine file (`migrations: {doing: in_progress}`); a Task holding a lane the active version lacks, shown as a label or
  alias the new version declares, is carried onto that State without one. The activation (the Board crate's
  `activation` rules, run by the store's writer, or in the calling process when none holds the store) moves each affected
  Task and switches the active version in one transaction.
- Without a mapping the change is refused, naming the States and Task ids. A mapping names one target per State, so a
  split of one State into two cannot be expressed and is refused until Tasks are moved by hand; a mapping to a State the
  new version lacks is refused too.
- An archived Task neither blocks a change nor is moved.

`serve` reads no machine file at start or on a reload: the store is the source, and a machine changes only through
the `/api/v1/machines` writes (a `PATCH` over the `etag` that `GET /api/v1/machines/{name}` reports). The files are an optional
copy. `starpulse machines import [PATH ...]` (`starpulse/runtime/store/machine_files.py`) activates the Board's `[board]
machine` file and each file in `.starpulse/machines/` (or the `PATH`s named) as each machine's active version, the way a
first install fills an empty store, and makes an imported file the active version over one the store holds. The store
keys each machine by its declared `name`, never its file stem, so the Board's definition is named `Board`: that is the
machine whose activation checks live Tasks and whose version each lane change records, and `import` refuses a `[board]
machine` file named otherwise. A file the
registry refuses exits 3 with the reason and leaves the others as they were; a Board machine that strands live Tasks
(`StrandedTasks`) exits 4 after the other files are in, and the active Board version stays. `starpulse machines export
[--out DIR]` writes each active machine as `<name>.yaml` (default `.starpulse/machines/`), and an export imported into
a fresh store gives the same active set. `starpulse policy export [--out FILE]` and `starpulse policy import FILE` do
the same for the governing policy as one JSON document. `starpulse machines validate PATH ...` checks files
against the store's live Tasks before an import meets them, reading it only.

## Task read model

`starpulse/event_log/readmodel` folds each task's Events onto tables that answer reads by index, so no read loads every
Task. No process follows the log: each Task Event is folded onto its row in the transaction that appends it (`EventStore.append`
folds through `fold_appended`; `TaskHistory` writes its own rows through `RowWriter` and opts out with `fold=False`), and each machine
event is placed on its `machine_tasks` row by the writer `write_history_with_events` installs. The task rows (`tasks`, `task_acceptance_criteria`, `task_proofs`,
`task_comments`, `machine_tasks`) are durable on the table registry: they carry no stamp, no start, deploy or machine change
folds them again, and only a migration changes them. Nothing rebuilds a row, and `starpulse replay` is gone: a row is the record.

- `tasks` has a typed column per StarPulse field, and
  `seq`, the position of the last event folded into the row; a fold skips an event at or before it, so a
  second fold of the same Event adds no Criterion twice. A row already at every event of a batch, as a write that
  saves its row beside its events leaves it, is not rewritten or restated. `task_acceptance_criteria` holds one row per Criterion, and
  `task_proofs` one per proof of a Criterion, which is met when all its proofs are. A pushback is a Criterion with no
  number and a `PUSHBACK` proof, read back among the Start Criteria.
  `task_comments` holds one row per comment, unique by task UUID and position, so a new comment
  writes one row; a fold does not load a Task's comments. The JSON `comments` column on
  `tasks` is frozen, kept for the release before it, and a later release drops it. A new Task field is a read-model change, not a deployment's declaration.
- A Task's place is its machine rows. Its lane is its current `board` row, which the `task_lanes` view names and a writer
  moves by inserting into it. A working Task's phase, substate and skill flow are worked out from its rows and its
  kind's path by the `task_phases` view. No `tasks` column holds either.
- Partial indexes `WHERE archived_on IS NULL` (`ix_tasks_live_{id,milestone,title}`) keep the archive out of the
  live reads. Unarchived Done tasks are in that set and SQLite's counts say most Tasks are, so a live read and a list
  filtered `ended=false` wrap the predicate in `unlikely`: left to choose, SQLite scans the table and reads every Done
  row. `ix_tasks_seq` serves the delta read. `ix_tasks_dependents`
  covers `(id, dependencies)` for rows listing a dependency, so restating a folded Task's dependents reads it rather
  than scanning every row's long text.
- `ReadModel(engine)` is the query surface: `task(id)`, `snapshot(done, since)` (the live set: unarchived Tasks
  outside the done lanes, or in one and changed at or after `since` (`LIVE_WINDOW_S`, 24 h before now); partial index
  `ix_tasks_live_set` on `(updated_on, id)`), `held_tasks()`,
  `ready(state, done)` (live Tasks in `state` whose every dependency is in `done`; a dependency with no row blocks) and
  `since(seq, limit)` (the delta: rows changed after a cursor, archived included). Each statement is a SQLAlchemy `Select`
  in `readmodel.queries`; its test asserts the plan uses an index and has no table scan.
  `archived(before, limit)` pages the archive newest first (partial index `ix_tasks_archived_updated`, which also holds each
  Task's labels, title and lane entry, so a search of the archive reads no task row) and
  `position()` is the highest `seq`, the cursor a cache keys on.
- Only `readmodel` reads `readmodel.tables` (the `readmodel-table-private` import contract).

`BoardFeed(read_model=ReadModel(engine))` serves the page from it: the reader switch, with no bridge between the two
paths. The feed holds no Task: each `snapshot()` queries the live set, so a Task Done more than 24 h ago is off the
Board and read only by id; `task`, `held` and `is_done` are single-row reads, `is_resident` is always false,
`cold_page` pages `archived`, and the snapshot carries no archived Task. The Scheduler's
`open_tasks` and the write guards go through the same reads. `follow_read_model()` publishes the Tasks changed since it last
ran as page deltas, to run after each commit. Without a read model the in-memory path serves unchanged. `serve` wakes the `read-model-follow` thread on each commit to the store, which runs `follow_read_model` so the page never waits on the index, and draws the board from the rows
so the board reader opens no task file. The read model is the only read path; a config that still sets the old `read_model` key is refused as unknown. In this mode entered and workable-since times are approximated, and the overlays for runs,
pulls and acceptance criteria are empty on the board card; `GET /api/v1/tasks/{id}` returns the task's fields once each and no `record`; an archived task's read reaches the stored file too, `entered` being when the read model last changed its row; the Detail carries the stored pull requests it cites as `rel.pull_requests`. The search index is its
own tables of task text and piece vectors, queried by meaning and never by loading Tasks; `put` still feeds it, so the cutover feeds it from the read model.
`ci/test_read_model_surfaces.py` (nightly) serves 20,000 Tasks with 18,000 archived, reads every surface and holds the board
to its soft memory limit.

## Task History

The native board appends every Task write to the Task's `task` stream (`board/adapters/task/history.py`) first; no task file is written. A verb reads its base from the History and appends with a compare-and-set at the head it read; one wrapper around the board's `writer`, `assign`, `edit`, `archive`, `restore`
and `create` covers every entry path: the board tools, `POST /api/v1/tasks`, `POST /api/v1/tasks:batchUpdate`, `PATCH /api/v1/tasks/{id}`, the page, the
Scheduler and the task actor, which all call those verbs.

- The Events are the intent the History's replay and the verb's result show: `TaskCreated`, `FieldsEdited` (own columns),
  `Transitioned` (both states), `CriterionAdded`, `CriterionChecked`, `CommentAdded`, `Claimed`/`Released`, `Archived` and
  `Rehydrated`. A refused write appends nothing.
- A plan rewrite on a started task also appends `PlanRevised` (`ordinal`, `reason`, counted per task from 1), after the
  `FieldsEdited` it accompanies. The `PATCH /api/v1/tasks/{id}` change `planReason` carries the reason; the edit is refused without it.
  The fold ignores the Event; a Task's `planRevisions` field reports the count.
- A request the task actor carries out (`wait`, `ask`, `archive`, `move`, `freeze` or `unfreeze`) appends `LaneRequested` (`kind`,
  `by`, `reason` and a move's `lane`) last in the write that makes it, beside a plain comment; the actor answers a request that
  leaves the lane as it is with `LaneRequestSettled` (`request`, the version of the `LaneRequested`). A request is pending
  until a `Transitioned` or a `LaneRequestSettled` follows it; the newest wins. `POST /api/v1/machines/board:transition` with a
  `comment` asks for a move. A session (an agent, or a caller naming no actor) writes no lane: it asks this way to
  cut a Planned task (to Ready or Waiting), resume a Needs attention one, reopen a Done one (the server leads the comment
  with `Reopened from Done:`) or hand a Waiting one back to Ready, and the board's rules answer at the request. A
  session's `:transition` into Waiting, or from In Progress to Needs attention, is refused naming the request to send
  instead (`dependencies`, `board_park` or `board_ask`). A `PATCH` or `:batchUpdate` takes no `status` from any caller:
  it is a 422 naming `:transition`. The fold ignores both Events.
- Every write that takes a task out of Done into an open lane opens each checked Acceptance Criterion that is not struck
  through, and adds one comment listing each with what met it. An event counts from that move on, a sign-off is approved
  again, and a task with no criterion left to prove it closes only on a final summary other than the one it held.
- A Task with no History takes no write (`<task> has no History, so it takes no write`) and a create over an existing
  History is refused.
- An append that finds the head moved re-reads it and retries, up to five attempts in all; a failed or lost append fails
  the write and writes no file.
- A board whose log is not attached records nothing.

## Portable database contract

Board and lifecycle state (task lanes, lane changes, machine events, runs) lives in StarPulse's database, SQLite at
`database_url` or beside the config, and nowhere else. A project that embeds StarPulse, such as an agent workspace,
reads and writes that state through the `starpulse` CLI, the HTTP API or the native board ([adapters](adapters.md)),
and keeps no copy of its own: code in the project that stores or derives board state is a gap in this contract, and
the missing capability is filed against StarPulse. Because the database is the whole state, moving to another host is
copying the SQLite file, with no project-side migration.

## Config file

`starpulse serve --config .starpulse/starpulse.toml` reads one TOML file; `.starpulse/starpulse.toml` in the working
directory is read when it exists. A `starpulse.toml` left at the root is refused, never read. A relative path in the
file is read from the file's own folder. In `.starpulse/`, the default Board and machine folders stay `.starpulse/board`
and `.starpulse/machines`, and sessions and `[workspace]` commands run in the project folder, or on an account that
sets [`project_dir`](#accounts) in that one.

A policy's `run_command` runs in the folder the file links to, or in the project folder when that is `.starpulse/`; on
the machine of an account that sets `project_dir`, it runs there.
The file's own links are followed once, at start. A folder link above it, such as one naming the deployed version, is
followed at each command when `--config` is an absolute path through that link, so the next command runs from where it
points then. A relative path, or none, starts from the working directory with its links already resolved, so moving one
of those changes nothing until a restart.

The default SQLite store must be on a local disk because WAL mode does not work on network filesystems such as NFS
or SMB. When the project or config lives on network storage, set `database_url` to a SQLite file on a local disk instead.

On every SQLite connection the store sets `journal_size_limit` to 64 MiB, so a checkpoint that resets the WAL
truncates it to that bound instead of leaving the file at its high-water mark, and runs `PRAGMA optimize` so
the planner statistics stay fresh. The limit bounds the file after a checkpoint; it does not cap growth between them,
and SQLite restarts the log only when no reader is on it. The API therefore runs one thread that, every
5 s the `-wal` file is past the limit, runs a `TRUNCATE` checkpoint, which waits up to a second for the readers on old
frames, so readers that always overlap no longer keep the log from restarting. A connection checkin in any worker runs
no checkpoint and holds no writer off.

```toml
# Every top-level key and table is described in the settings reference below; a setting left out takes its default.
database_url = "sqlite:////var/lib/starpulse/history.sqlite"
# pull_requests = true
# webhook_token_env = "STARPULSE_WEBHOOK_TOKEN"

# [worker_memory.contexts]
# soft_mb = 1536   # the default
# hard_mb = 3072   # the default


# The board's settings. With no [board] table the view draws its own Markdown board.
[board]
# path = "board"             # the board's directory, relative to this file; default the project's .starpulse/board
# timezone = "UTC"           # the IANA zone the board's day starts at midnight in: a card kept "Until midnight" leaves then; a name that is no zone is refused at load
# render_approval = "Operator approved the render:"  # a criterion opening with this (any case) is the render approval: it lifts a `standard` default model to `deep` at effort `high`, and merging every pull request the task waits for checks it; unset, no criterion is one
# one_spec_per_milestone = true   # a milestone keeps one open SPEC document: the documents API refuses a second one, and unarchiving a second one; false lets it keep several
# machine = "../board.yaml"  # a machine file for the Board: its transitions and `writers` decide which moves are offered, and to whom; every other file in `.starpulse/machines/` is drawn as a flow. Every lane must be one of its states; a state that is not a lane must be `initial` or `final`, is drawn, and is never offered as a move (a creation or archive state), else `serve` refuses to start
# Default profiles: the model and effort a task of a kind and size draws on entering a lane (see Entry effects). Each kind is a table
# of size to a `{ model, effort }` cell: the size, model and effort are checked at load and must be in their sets. A kind here or under
# time_budgets that the kind list (GET /api/v1/taskKinds) lacks refuses the board's start, naming it.
# [board.default_profiles.execute]
# 2 = { model = "standard", effort = "medium" }
# Time budgets: the minutes a task of a kind and size is meant to take in the working lane. The Kanban card's time there
# takes the warning colour from the budget and red from 1.5 times it, each to the nearest 5 minutes; a cell with none
# uses 15 and 30 minutes.
# [board.time_budgets.execute]
# 3 = 20

# The rules every task write must satisfy are a policy's refuse bindings (see Board guards in docs/public-surface.md).
# A move by an actor `warn_actors = ["operator"]` lists that breaks a lane rule (`to`, `from`) lands instead, and the
# answer's `warnings` lists the rule's reason; a write rule (`write`, `create`) still refuses that actor. The page reads
# the same rules beforehand from `GET /api/v1/machines/board/transitions?key=`, as `warnings` (`reason`, `skill`) on each
# event it judges for that actor (the stream's snapshot leaves its moves unguarded), so the kanban asks the operator to confirm before it posts
# the move.

# Entry effects: what entering a lane does to a task, whoever moves it (the page, the agent CLI, the task actor, a
# create). Each fills a front matter field the task holds none of; the one value is `{ matrix = true }`, which
# reads `[board.default_profiles]` by the task's `kind-*` and `size-*` labels (`model` and `effort`; a cell naming a model or effort outside its set is refused at load). It runs before the
# lane's guards judge the write, so a Ready guard that wants a model and effort finds the ones the matrix gives.
# A criterion opening with the `[board] render_approval` phrase lifts a `standard` cell to `deep`, `high`; an edit adding it in
# such a lane re-fills a task still on its plain cell.
# [[board.entry]]
# lane = "Ready"
# set = { model = { matrix = true }, effort = { matrix = true } }

# Optional: move a task on the facts its lane waits on (see Task actor). Its presence turns the
# actor on; optional `repo = "owner/name"` is the repository whose pull requests the board renders as a bare `PR #N`, and the board must edit tasks, else `serve` refuses to start. With it, the [release] polling pass does not run.
# [board.actor]

# [ci]
# states = ["in_progress", "review"]

[[runs]]
name = "temporal"
type = "temporal"
url = "http://temporal.example.com:8080"
start_url = "http://temporal.example.com:8080"   # where the page's Run in Temporal ↗ link opens
domains = { Data = ["nightly", "etl"] }  # how the page groups this instance's workflows

[runs.commit]
after = "AFTER"
before = "BEFORE"
force = "FORCE"
task = "TASK"

[[repos]]
name = "skills"
path = "skills"

# [release]
# settle = "pin-bump"  # or "release", with `repo = "owner/name"`


# Optional: the scheduler's policy. Every key is optional; with no [scheduler] table the defaults below apply.
# [scheduler]
# lane = "ready"         # the role (or lane id) whose tasks are eligible; unset: the board's initial lane
# review_lane = "review" # the role (or lane id) whose tasks' points are the review load; unset: the lane that waits on a pull request
# cpu_excluded_groups = ["batch.slice"] # control groups, as paths under /sys/fs/cgroup, whose use the host CPU reading leaves out; default none
# [scheduler.limits]        # each dimension's limit; a dimension left out keeps its limit
# cpu = 80       # host CPU, percent
# memory = 80    # host memory, percent
# sessions = 2   # sessions in flight on each harness; Admin can override one harness's cap
# review = 20    # points of tasks in the review lane
```

### Adapters

An adapter is one row of the store's `adapter_config` table: `name`, `enabled`, and `settings` as the adapter reads them. The
rows replace the `[github]` and `[claude_code]` tables of `starpulse.toml`, which `serve` and every worker now refuse at load
(`[github] removed: adapters are configured through the Admin API`). The Admin API writes them:

```
GET /api/v1/admin/adapters          every adapter the server knows, enabled or not: {adapters: [{id, name, enabled, settings}], total}
GET /api/v1/admin/adapters/{name}   one adapter; a known adapter never configured is off with no settings, an unknown name is 404
PATCH /api/v1/admin/adapters/{name}   {"enabled": true, "settings": {...}}: enable, disable or configure; an omitted field stays as stored
```

A write is checked before it is stored: 422 names the setting the adapter cannot run (a missing secret, an unknown key, a port out
of range) and stores nothing. A secret is held by the name of its environment variable (`secret_env`, `reconcile_token_env`), never
its value; a setting that cannot be such a name is refused. A write starts or stops no listener: a `starpulse reload` applies it. The receiver
that `serve` starts reads the `github` and `claude_code` rows as it starts and opens an enabled adapter's `/ingest/<name>` route after its
consumers exist; for a disabled `github` adapter it opens no route and deletes its consumers. `starpulse init --adapter github --github-organisation acme`
scaffolds an install with the row already written in the store beside `starpulse.toml`; `--github-secret-env` names the secret's
variable (default `GITHUB_WEBHOOK_SECRET`) and `--github-repository owner/name` adds a repository.

| Adapter | Settings (all optional unless noted) |
| --- | --- |
| `github` | `secret_env` (required), `organisation` or `repositories` (one required), `max_body_bytes` (default 5 MiB), `host` (127.0.0.1), `port` (8767), `reconcile_token_env`, `external_consumers`, `head_checks`, `summary_checks` (none) |
| `claude_code` | `host` (127.0.0.1), `key`, `branch`, `key_format`, `redactor` |

`summary_checks` lists `{repository, check}` entries for checks that only sum up other checks. A listed check's failure sends
no second message once another required check on that commit has failed, so a failure of its own that only it reports
is not announced; the check still reads as failing ([GitHub deliveries](sources.md#take-github-webhook-deliveries)).

Both adapters are served by one intake receiver, in the `pulls` child. It listens on the `github` row's `host` and `port`; with
`claude_code` alone, on its `host` and port 4318. A row that names no `host` takes `STARPULSE_INTAKE_HOST`, else
`127.0.0.1`; the image sets that variable to every interface. With `claude_code` enabled the receiver also serves Claude Code's
`POST /v1/logs` and `POST /v1/hooks/*`, which carry no signature, so bind it to a network you trust. Enabling `github` moves
the receiver to that row's address: point the harness's `OTEL_EXPORTER_OTLP_ENDPOINT` at it. The `claude_code` setting
`port` is deprecated and ignored; release 0.7.0 removes it.

### Runs adapters

A `[[runs]]` instance's `type` names one of the built-in adapters `github_actions`, `systemd`, `temporal` and `woodpecker`, or an installed
package's module. `serve` starts the worker of each built-in adapter that a configured instance names, as its own child
(`starpulse worker github-actions --config <this file>`, likewise `systemd` and `woodpecker`; `temporal` has none, its closes arrive at `/intake/temporal-completion`), and restarts it if it stops, as
it does its other workers. No OS service unit is needed for an adapter. With its worker down or not yet started, the
page shows the instance with the error "the woodpecker worker has not reported" or "last reported Ns ago" (its beat is older
than 60s).


### Settings reference

The board, `[scheduler]`, `[analytics]` and `[project]` are described by the examples above and
by [Scheduler](#scheduler). Every other setting is described below, generated from the
models in `starpulse/runtime/config/model.py`, which the loader takes its keys and defaults from: edit a description there, run
`python -m starpulse.runtime.config.reference`, and commit the result. CI fails when this section differs from the models.

Release note: these keys are deprecated. A config that sets one still loads, logs a warning and ignores the value, and
release 0.7.0 removes them: `mode`, `[level]`, `[[repos]] applied_by`, `[board] type`, and `[scheduler]` `verify_lane`,
`verify_model`, `verify_effort`, `unsized_points`, `tier_weights`, `priority_matrix`, `session_limits` and `state_dir`.
`[bridge] pause` and `unpause` are deprecated too: a policy's `freeze` and `thaw` halt the holder's session through its
harness adapter, on Linux with the cgroup freezer, so no command is run for them.
The verify admission pass is gone, so no session starts from a verify lane. Points (3 for an unsized task), tier weights
(standard 2, deep 4) and the Priority matrix are fixed at their former defaults; every harness takes `limits.sessions`
unless Admin sets its cap; the older switch file is read beside the config. `starpulse config check` no longer lists
`mode` or the removed scheduler settings.

Release note: the default `[bridge] board` is `default`. An install that set none and relied on the earlier default sets
`board = "trantor"` under `[bridge]` to keep its stream and subjects; otherwise subscriptions and event waits on the old
names stop matching.

Release note: the `[[accounts]]` key that named a usage file is removed, and a config that still sets it is refused at
load, naming the key. Delete the line and have the harness's status line post usage to
`POST /api/v1/accounts/{name}:reportUsage`.

Release note: the hooks of a Claude Code session a person opens gained a command hook. Run `starpulse init` again and
take the line it prints, or [add the hook by hand](cli.md); without it StarPulse cannot refuse a task to a Remote
Control session.

<!-- config-reference:begin (generated by `python -m starpulse.runtime.config.reference`; edit the Field descriptions in starpulse/runtime/config/model.py) -->

#### Top level

- `database_url` (text): The `sqlite:///` URL of the history store's file; unset, `starpulse-history.sqlite` beside the config. SQLite is the only store StarPulse supports.
- `store` (`[store]` table): What upgrading the history store reads of the data it holds.
- `worker_memory` (table of `[worker_memory.<context>]` table): The memory limits (proportional size on Linux, resident size on macOS) `serve` holds its children to, in megabytes (see Child processes), set as `[worker_memory.writer]`, `[worker_memory.api]` and `[worker_memory.contexts]` with either key left out. Past `soft_mb` it replaces the child, past `hard_mb` it kills and restarts it. Defaults, soft/hard: `writer` 512/1024, `api` 4096/8192, `contexts` 1536/3072, `pulls` 1024/2048.
- `host` (text, default `"127.0.0.1"`): The address `serve` and `api` listen on; the default answers this machine only, and `0.0.0.0` answers the network. The `--host` flag overrides it.
- `port` (whole number, 1 or more, default `8766`): The port `serve` listens on. The `--port` flag overrides it. The intake receiver or the `[bridge]` listener on the same host and port is refused at load.
- `writers` (list of text, default `["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]`): The networks a write may come from (CIDR), judged by the last `X-Forwarded-For` entry behind a loopback proxy; any other source is 403. No write takes a token, so leave out any network that runs code you do not trust, such as a CI runner's. The default is loopback and the RFC 1918 ranges.
- `tls_cert` (text): The TLS certificate, relative to this file's directory; set with `tls_key`, else both unset.
- `tls_key` (text): The TLS private key, relative to this file's directory; set with `tls_cert`.
- `faro_url` (text): The Grafana Faro collector the page sends its web vitals and its own timings to: an absolute URL, or a path on the page's own origin that a proxy forwards. Unset: the page sends nothing.
- `task_search_url` (text): The task search the `board_search` tool asks (`POST <url>/tasks/search`); unset: the tool is not listed.
- `start_sessions` (true or false, default `true`): false: this server starts and resumes no session. Set it on a copy of another server's store, whose held tasks it would otherwise resume.
- `start_stored_adapters` (true or false, default `true`): false: `serve` starts none of the stored adapters, the ones the Admin API enables in the store, and binds none of their ports; their rows stay as they are. Set it on a copy of another server's store, which would otherwise take that server's ports and telemetry. Restart `serve` after changing it.
- `overlapping_rules` (`"refuse"` or `"report"`, default `"refuse"`): What a policy or board machine save does with two rules that could move one task at once. `refuse`: the save is refused, naming each pair. `report`: it is stored and the server logs each pair. Restart `serve` after changing it.
- `alert_owner_prefix` (text): The label prefix marking a task as the owner of the alert the rest of the label names, such as `alert-owner-`; the task actor then starts a Ready one itself, past the session cap. Unset: it does not.
- `harness` (text, default `"claude-code"`): The harness adapter a session runs in: its running sessions and inbox sockets are reached through it. `claude-code`, `cursor`, `grok` ship.
- `harnesses_file` (text): A file, relative to this one, that declares the tiers, per-harness models and each harness's `usage_period`.
- `validation_profile_file` (text): A JSON file, relative to this one, of the rules for a task's fields (Validation profile). `serve` reads it at each start and reload; a refused file leaves the applied rules in force.
- `pull_requests` (true or false, default `true`): `serve` keeps a pull request store, current from the lifecycle events and GitHub's webhook deliveries, that the task detail's `prs`, the `pull` query, the `ci` trail and `[release]` read. false never updates it: no event is applied, tasks carry no PR state, and those answer only from rows the database already holds. Set it on a second instance beside one that reads the same repositories, so one store is kept.
- `webhook_token_env` (text): The environment variable holding the bearer token `POST /intake/grafana` requires; the value is the name, never the token. With the `grafana` adapter on, each notice is saved as one `NOTICE_RECEIVED` event of the `alert-notice` machine, answered 202 with no command run; 503 when the log took nothing, so the sender retries. 404 when this is unset or the adapter is off.
- `github_token_env` (text): The name of an environment variable holding a GitHub token. `serve` exports its value as `GITHUB_TOKEN` and `GH_TOKEN` before it starts any worker, so the GitHub reads and the child processes sign in with it; unset, or naming an unset variable, leaves both as they were. The value is the name, never the token.
- `runs` (list of `[[runs]]` table): One instance of a runs adapter per `[[runs]]` table.
- `accounts` (list of `[[accounts]]` table): Each harness's accounts. The built-in starter takes one by the stored [account pick](#account-pick), and the session records it. A harness none of whose accounts names an `adapter` starts no session. An account is down when a call on its route fails and the route then does not answer: the log holds the whole error once, `GET /api/v1/accounts` a short reason, and the built-in starter places no session on it, until a call on the route is good again or `POST /api/v1/accounts/{name}:reconnect` finds it back. Nothing retries it on a timer. For an account that names an `adapter`, StarPulse reads when a session ended or last wrote, and which account a conversation belongs to, on that account's machine through the adapter, from its `CLAUDE_CONFIG_DIR`, so those folders need not be on StarPulse's machine.
- `repos` (list of `[[repos]]` table): A repository whose merges apply through the parent's pin bump rather than a run of their own.
- `ci` (`[ci]` table): Draws each task's pull-request CI as a sub-flow of these Board states.
- `release` (`[release]` table): Releases Waiting tasks natively. With the table present, `serve` moves a Waiting task to Ready once every task it depends on is Done (see Release); with no `[release]` table it releases none. The board must edit tasks and draw `waiting` and `ready` lanes, else `serve` refuses to start.
- `board` (table): The native board's settings, shown in the Board examples above. With no `[board]` table the view draws its own Markdown board.
- `scheduler` (table): The scheduler's policy; every key is optional (see Scheduler).
- `analytics` (table): What harness telemetry is read against (see docs/sources.md).
- `project` (table): The project's own command line for each step a shipped skill names.
- `sequences` (table of list of text): The phases a task goes through, in order, keyed by task type (`story`, `bug`), with `default` for a type it does not name. A lifecycle machine link that lists `routes` sends a task to the route its sequence names next.
- `awaits` (list of text): The lifecycle machines whose unfinished placement of a task ends in an event, so a session that settles meanwhile is not resumed: a link's lens in the phase it runs, or a machine with no link until it ends.
- `account_room_alert` (text): The name of the alert that fires while no Claude Code account has room to start a session. While a pick would open on Claude Code (the selected harness, unless new work leaves it: Dispatch, below), the scheduler starts nothing while that alert's latest event is `firing`, and it wakes on `resolved`; the task actor keeps a resume or restart that opens on Claude Code waiting the same way; `fullAccounts` lifts both; unset, nothing waits for room.
- `board_fault_deploy` (text): The deploy component whose `applied` event releases a task whose session start failed on a board fault (the start failed in StarPulse, not for the task): the task actor parks it in Waiting on `starpulse.<board>.deploy.<component>.applied`; unset, it keeps the failure as a failed run, which a policy's rule reacts to.
- `session` (`[session]` table): The times and counts the task actor holds a session to (see Task actor).
- `workspace` (`[workspace]` table): The workspace a task gets: the folder its sessions work in (see [workspace]).
- `bridge` (`[bridge]` table): The NATS server `serve` supervises, which it requires (see The NATS server).

#### IncidentTopicFile

- `requires` (list of `"change"` or `"commit"` or `"session"` or `"repository"` or `"check"` or `"pipeline"` or `"test"`): Refuse an open whose `cites` names no ref of one of these kinds (`pipeline`).

#### SubscriptionRulesFile

- `claim` (list of text): Subjects a session subscribes to when it claims a task of this kind, relative to the board and with the task as `{task}`: `task.{task}.>`.
- `pr_opened` (list of text): Subjects the session holding the task adds when a pull request of the task opens, with `{task}` and the number `{pr}`: `pr.{pr}.>`.
- `topics` (list of text): Incident topics the session holding a task of this kind subscribes to, `incident.<topic>.>` for each, beside `incident.global.>` every holder has: `ci`. Each is a `[bridge.topics.<topic>]` table.

#### [[accounts]]

- `harness` (text, required): The harness whose account this is, one of `claude-code`, `cursor`, `grok`.
- `name` (text, required): What a session's row records as its account.
- `env` (table): The environment variables a session's process takes to run on this account, such as the harness's configuration directory; never a secret, as they show in the process list.
- `adapter` (`"herdr"` or `"ssh"`): The multiplexer adapter that reaches this account's machine: the built-in starter opens, watches and closes the account's sessions through it.
- `socket_path` (text, default `""`): herdr's socket, which the `herdr` adapter needs; a relative path is from beside this file.
- `ssh_host` (text, default `""`): The machine to reach over SSH, which the `ssh` adapter needs.
- `ssh_user` (text, default `""`): The user to sign in as over SSH.
- `ssh_port` (whole number, 1 or more): The machine's SSH port.
- `ssh_key` (text, default `""`): The file holding the SSH private key, never the key; a relative path is from beside this file.
- `usage_meter` (text, default `""`): The usage meter's name; accounts that are one login name the same one. An account's status line posts its usage to `POST /api/v1/accounts/{name}:reportUsage`, the JSON Claude Code hands it, whose `rate_limits` say each window's use and reset, and a reader of a harness's `pools` posts each pool's `usedPercentage` and `resetsOn` there too. An account at 99% of a window takes no session until it resets; with none posted it counts as one with room. A Cursor start reads the pool its model draws on (Account pick).
- `session_limit` (whole number, 1 or more): The most sessions this account runs at once. The board's session limit stays the total. The built-in starter counts each Ready or In Progress task whose live session records the account, places a start past the number on another account, and with none refuses it naming the full account, `fullAccounts` or not; the start is tried again. A session whose row names no account counts for the board alone.
- `starpulse_url` (text, default `""`): StarPulse's address as this account's machine reaches it.
- `project_dir` (text, default `""`): Where the project is on this account's machine, an absolute path there: its sessions and `[workspace]` commands run in it. Unset, it is the settings file's project folder.

#### [bridge]

- `port` (whole number, 1 or more, default `4222`): The port the server listens on, on localhost only.
- `store_dir` (text): Where JetStream keeps its streams. Default: `starpulse-nats` beside the config.
- `sessions_dir` (text): Where `board_subscribe` and `sessions.inbox.register` record each session's inbox socket and token, and where `serve` reads them. Default: `starpulse-sessions` beside the config, which a CLI run from another checkout than the served one does not share; name a state path when they differ.
- `board` (text, default `"default"`): The `<board>` token of the subjects the bridge publishes, `starpulse.<board>.<entity>.<id>.<event>`.
- `subscriptions` (table of `SubscriptionRulesFile` table): The subjects a session subscribes to, by the `kind` field of the task it holds, `[bridge.subscriptions.<kind>]`. A task whose kind has no table, or that names no kind, takes the `default` table's, or nothing without one; a session leaving the task drops the task's subjects. A file declaring no table has a `default` of `claim = ["task.{task}.>"]`; an empty `[bridge.subscriptions.default]` turns it off.
- `topics` (table of `IncidentTopicFile` table): The topics `board_incident` posts an incident to, `incident.<topic>.<key>`, each naming a shared thing tasks use, `[bridge.topics.<topic>]`: an open of an undeclared topic is refused. The board parks only the finder's task on the owner; a subscribed session judges its own hold. `global` (the board itself) is the one whose finder publishes straight to NATS and the one that pauses admission.
- `quiet_moves` (table of list of text): The lane moves a session's consumer acks without notifying the session, by destination lane: `review = ["starpulse/task-actor"]` quiets the task actor's moves into Review. Each value names writers as the move's `actor` records them, or `self` for a move the receiving session wrote itself: the task actor's In Progress move for a recorded answer is written under the answering session, so a holder's own answer matches it. An answered move whose holder is told by the answer's own `holder_resume` line is marked quiet by the task actor, whatever this table says. A lane with no entry notifies every move, and the published subjects are unchanged.
- `quiet_checks` (list of text): The required checks a policy's command answers: a failing checks verdict whose every failed check is named here is acked without notifying the session, which the policy tells instead.
- `mcp_listen_port` (whole number, 1 or more): The loopback port of the `mcp-listen` child `serve` then supervises, which holds sessions' MCP `subscriptions/listen` streams across reloads and tells them of a changed tool set, so only a session with no open stream is restarted for one. A proxy in front of `serve` must send `/mcp` requests whose `Mcp-Method` header is `subscriptions/listen` to it. Unset starts none.
- `github_listen_port` (whole number, 1 or more): The port of the `github-listen` child `serve` then supervises while the `github` adapter is enabled, on that adapter's `host`: it verifies each delivery at `/ingest/github` and holds it in the `intake` stream while every worker is stopped for a migrate. A reload keeps it running until what it runs on changes. Point GitHub's webhook at this port. The child serves its own counts on its `/metrics`, not the Page API. Unset starts none.
- `remote_mcp_port` (whole number, 1 or more): The loopback port of the `remote-mcp` child `serve` then supervises, the MCP endpoint cloud sessions reach: every request carries the bearer token of `STARPULSE_REMOTE_MCP_TOKEN`, it serves the tools a session holding no task gets and its writes name the `claude-cloud` harness. With the variable unset it is not started. Unset starts none.
- `contexts_metrics_port` (whole number, 1 or more): The port the `contexts` child serves what it counts and the board's figures on, at `/metrics` on the intake receiver's host, else loopback. The `pulls` child serves what it counts on the intake receiver, and the Page API's `/metrics` holds neither's. Point Prometheus at all three. Unset, the `contexts` child serves no `/metrics`.

#### [ci]

- `states` (list of text, required): The Board state ids the shipped `ci` machine is attached to as a sub-flow; one the Board lacks is refused. StarPulse ships one `ci` machine, which GitHub moves and StarPulse only observes (its `source` is GitHub). With `gh` available, each task with a PR is one agent in that flow, and its trail is the PR's pushes, check results, re-runs, conflicts, rebases, merge and close, read from GitHub every minute and kept in the event log (`machine:events`).

#### [release]

- `settle` (`"pin-bump"` or `"release"`): When a dependency counts as settled; left out, it settles when its task is Done. `pin-bump`: a dependency citing a pull request in a `[[repos]]` repository settles only once the parent pins its merge commit. `release`: a dependency citing a pull request in `repo` settles only once the running build contains its merge commit.
- `repo` (text): `settle = "release"` only: the repository the running build is released from.

#### [[repos]]

- `name` (text, required): The repository as its pull request links spell it.
- `path` (text, required): Where the parent holds the repository as a submodule: relative, inside the parent.

#### [runs.commit]

- `after` (text): The merge commit the run applies.
- `before` (text): The commit before it.
- `force` (text): The parameter that marks a forced run.
- `task` (text): The task a run is for.

#### [[runs]]

- `name` (text, required): The instance's name, unique; its workflows are drawn as `<name>/<workflow>`.
- `type` (text, required): The runs adapter: a module under `starpulse` or the dotted path of one an installed package provides. It offers `follow(url, runs, log)`, and optionally `declared_params(url, workflow)`, the parameter names a workflow declares, which `doctor` reads. See Runs adapters for what a built-in adapter reads and serves.
- `url` (text, required): What the adapter reads. A built-in adapter is an opt-in worker: `serve`'s `contexts` child runs it as a thread, or you run `starpulse worker <adapter> --config <this file>`, and, with it down or not yet started, the page shows this instance with the error "the <adapter> worker has not reported" or "last reported Ns ago" (its beat is older than 60s).
- `domains` (table of list of text or table of list of text): How the page groups this instance's workflows: each domain is a list of workflow names, or a table of process name to workflow list.
- `start_url` (text): Where this instance's runner starts a run; the jobs page's Run in <runner> link opens it.
- `commit` (`[runs.commit]` table): The run parameters that carry what a run applies. Each key names a parameter; a key left out is a parameter this instance has none of.
- `ssh_host` (text, default `""`): The machine whose timers the `systemd` adapter reads over SSH; unset reads this machine's.
- `ssh_user` (text, default `""`): The user to sign in as over SSH.
- `ssh_port` (whole number, 1 or more): The machine's SSH port.
- `ssh_key` (text, default `""`): The file holding the SSH private key, never the key; a relative path is from beside this file.

#### [session]

- `silence_s` (number, above 0, default `600.0`): Seconds a working task's session may send no OTel record before the task actor nudges it, unless a known wait holds the nudge off.
- `attach_s` (number, above 0, default `300.0`): Seconds a launched or resumed session has to report its start and still record why it was started; the task actor also waits this long before it tries a start it could not send again.
- `phase_s` (number, above 0, default `21600.0`): Seconds a working task may stay in one phase with no phase-final event before it is parked in Needs attention, whatever its holder does; time it was frozen does not count.
- `phase_resumes` (whole number, 1 or more, default `3`): How often a holder is resumed in one phase with no phase-final event before its task is parked.
- `fresh_after_s` (number, 0 or more, default `0.0`): Seconds a task may be paused before its wake starts a new session, which reads the checkpoint the pause left, instead of reopening the earlier conversation. A pause that left none reopens it. 0, the default, always reopens.

#### [[store.source_rules]]

- `match` (text, required): A regular expression that takes the whole of an older source.
- `producer` (text, required): The producer the source is filed under.
- `key` (text, default `""`): The source's key, as a replacement template of `match`: `\1` is its first group. Left out, or expanding to nothing, it is `default`. It is lower-cased, and a key that still holds a character none may becomes `sha256-` and the first 24 hex digits of the SHA-256 of the expanded text.

#### [store]

- `source_rules` (list of `[[store.source_rules]]` table): How `starpulse migrate` reads a task source an older release stored as free text, once, as it upgrades the store: the first rule whose `match` takes the whole source gives its producer and key. A source no rule takes is kept when it already reads `producer:key` (an incident's `incident.<topic>.<key>` becomes `incident:<topic>.<key>`), and any other moves to the end of its task's description as a `Provenance:` line.

#### [worker_memory.<context>]

- `soft_mb` (whole number, 1 or more): Past this the child is replaced: the old one stops, then a new one starts (the Page API starts its replacement first).
- `hard_mb` (whole number, 1 or more): Past this the child is killed and restarted. Above `soft_mb`.

#### [workspace]

- `kind` (`"harness"` or `"commands"` or `"none"`, default `"none"`): The folder a task's sessions work in, made and removed by a policy's `make_workspace` and `remove_workspace`. `commands`: the owner's `make` and `remove` argvs, run in the project on the machine of the session's account through its adapter, and none on StarPulse's own; a session on a machine that lacks the recorded folder runs `make` there and the record names the new one. `remove` then runs for each folder made for the task, on each machine its sessions or `make` ran on that holds it; any failure, or an account `make` ran on that no adapter reaches now, keeps the record. `harness`: a session starts with its harness's own worktree option and `remove_workspace` asks the harness to remove it; the record names the project's folder. Claude Code removes only the worktree of a background session, as the `ssh` adapter starts one, and keeps one with uncommitted or unpushed work; any other worktree stays until a person removes it, and the action records why. Cursor Agent removes none. `none`: no record, and no git or checkout is needed. A `make` or `remove` command has 10 minutes: one still running then is recorded as failed and the workspace record stays as it was. What it started may run on, and on an account's machine so may the command.
- `make` (list of text): `commands` only, required: the argv that makes a task's folder, run with no shell in the project; `{id}` is the task's key and `{title}` its title. The last line it prints is the folder's absolute path. It can run again where the folder already exists, and then prints that folder.
- `remove` (list of text): `commands` only, required: the argv that removes a folder of an ended task; `{id}` is its key and `{folder}` a folder `make` printed.

#### Environment variables

Each setting that holds one value is also read from its variable, which wins over the file. Write a switch as `true` or
`false`; an empty variable counts as unset. A relative `tls_cert`, `tls_key`, `harnesses_file` or `[board]` `path`,
`machine` or `alert_rules` is read from the config file's folder, or with no file from the working directory. A variable
adds its table when the file has none, so a `STARPULSE_CONFIG_BOARD_ACTOR_` variable turns the task actor on. A table
still needs its required settings: `STARPULSE_CONFIG_RELEASE_SETTLE` turns release on only beside `repo`, or for
`pin-bump` a `[[repos]]` entry. A variable reaches only the process it is set for and that process's children. Lists,
tables of rows such as `[board.default_profiles]`, and `[project]` are set in the file only. A `STARPULSE_CONFIG_`
variable that names no setting is logged as the config loads and ignored.

- `STARPULSE_CONFIG_DATABASE_URL`: `database_url`
- `STARPULSE_CONFIG_WORKER_MEMORY_WRITER_SOFT_MB`: `soft_mb` under `[worker_memory.writer]`
- `STARPULSE_CONFIG_WORKER_MEMORY_WRITER_HARD_MB`: `hard_mb` under `[worker_memory.writer]`
- `STARPULSE_CONFIG_WORKER_MEMORY_API_SOFT_MB`: `soft_mb` under `[worker_memory.api]`
- `STARPULSE_CONFIG_WORKER_MEMORY_API_HARD_MB`: `hard_mb` under `[worker_memory.api]`
- `STARPULSE_CONFIG_WORKER_MEMORY_CONTEXTS_SOFT_MB`: `soft_mb` under `[worker_memory.contexts]`
- `STARPULSE_CONFIG_WORKER_MEMORY_CONTEXTS_HARD_MB`: `hard_mb` under `[worker_memory.contexts]`
- `STARPULSE_CONFIG_HOST`: `host`
- `STARPULSE_CONFIG_PORT`: `port`
- `STARPULSE_CONFIG_TLS_CERT`: `tls_cert`
- `STARPULSE_CONFIG_TLS_KEY`: `tls_key`
- `STARPULSE_CONFIG_FARO_URL`: `faro_url`
- `STARPULSE_CONFIG_TASK_SEARCH_URL`: `task_search_url`
- `STARPULSE_CONFIG_START_SESSIONS`: `start_sessions`
- `STARPULSE_CONFIG_START_STORED_ADAPTERS`: `start_stored_adapters`
- `STARPULSE_CONFIG_OVERLAPPING_RULES`: `overlapping_rules`
- `STARPULSE_CONFIG_ALERT_OWNER_PREFIX`: `alert_owner_prefix`
- `STARPULSE_CONFIG_HARNESS`: `harness`
- `STARPULSE_CONFIG_HARNESSES_FILE`: `harnesses_file`
- `STARPULSE_CONFIG_VALIDATION_PROFILE_FILE`: `validation_profile_file`
- `STARPULSE_CONFIG_PULL_REQUESTS`: `pull_requests`
- `STARPULSE_CONFIG_WEBHOOK_TOKEN_ENV`: `webhook_token_env`
- `STARPULSE_CONFIG_GITHUB_TOKEN_ENV`: `github_token_env`
- `STARPULSE_CONFIG_RELEASE_SETTLE`: `settle` under `[release]`
- `STARPULSE_CONFIG_RELEASE_REPO`: `repo` under `[release]`
- `STARPULSE_CONFIG_ACCOUNT_ROOM_ALERT`: `account_room_alert`
- `STARPULSE_CONFIG_BOARD_FAULT_DEPLOY`: `board_fault_deploy`
- `STARPULSE_CONFIG_SESSION_SILENCE_S`: `silence_s` under `[session]`
- `STARPULSE_CONFIG_SESSION_ATTACH_S`: `attach_s` under `[session]`
- `STARPULSE_CONFIG_SESSION_PHASE_S`: `phase_s` under `[session]`
- `STARPULSE_CONFIG_SESSION_PHASE_RESUMES`: `phase_resumes` under `[session]`
- `STARPULSE_CONFIG_SESSION_FRESH_AFTER_S`: `fresh_after_s` under `[session]`
- `STARPULSE_CONFIG_WORKSPACE_KIND`: `kind` under `[workspace]`
- `STARPULSE_CONFIG_BRIDGE_PORT`: `port` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_STORE_DIR`: `store_dir` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_SESSIONS_DIR`: `sessions_dir` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_BOARD`: `board` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_MCP_LISTEN_PORT`: `mcp_listen_port` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_GITHUB_LISTEN_PORT`: `github_listen_port` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_REMOTE_MCP_PORT`: `remote_mcp_port` under `[bridge]`
- `STARPULSE_CONFIG_BRIDGE_CONTEXTS_METRICS_PORT`: `contexts_metrics_port` under `[bridge]`
- `STARPULSE_CONFIG_BOARD_PATH`: `path` under `[board]`
- `STARPULSE_CONFIG_BOARD_MACHINE`: `machine` under `[board]`
- `STARPULSE_CONFIG_BOARD_ALERT_RULES`: `alert_rules` under `[board]`
- `STARPULSE_CONFIG_BOARD_TIMEZONE`: `timezone` under `[board]`
- `STARPULSE_CONFIG_BOARD_RENDER_APPROVAL`: `render_approval` under `[board]`
- `STARPULSE_CONFIG_BOARD_COHORT_MILESTONE`: `cohort_milestone` under `[board]`
- `STARPULSE_CONFIG_BOARD_ONE_SPEC_PER_MILESTONE`: `one_spec_per_milestone` under `[board]`
- `STARPULSE_CONFIG_BOARD_PHASE_MACHINE`: `phase_machine` under `[board]`
- `STARPULSE_CONFIG_BOARD_DELIVERY_PHASE`: `delivery_phase` under `[board]`
- `STARPULSE_CONFIG_BOARD_ACTOR_REPO`: `repo` under `[board.actor]`
- `STARPULSE_CONFIG_BOARD_ACTOR_MERGE_LABEL`: `merge_label` under `[board.actor]`
- `STARPULSE_CONFIG_BOARD_ACTOR_OWNER_SOURCE`: `owner_source` under `[board.actor]`
- `STARPULSE_CONFIG_SCHEDULER_LANE`: `lane` under `[scheduler]`
- `STARPULSE_CONFIG_SCHEDULER_REVIEW_LANE`: `review_lane` under `[scheduler]`
- `STARPULSE_CONFIG_SCHEDULER_LIMITS_CPU`: `cpu` under `[scheduler.limits]`
- `STARPULSE_CONFIG_SCHEDULER_LIMITS_MEMORY`: `memory` under `[scheduler.limits]`
- `STARPULSE_CONFIG_SCHEDULER_LIMITS_SESSIONS`: `sessions` under `[scheduler.limits]`
- `STARPULSE_CONFIG_SCHEDULER_LIMITS_REVIEW`: `review` under `[scheduler.limits]`
- `STARPULSE_CONFIG_ANALYTICS_COMPLETION_SKILL`: `completion_skill` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_COMPLETION_CALL`: `completion_call` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_COMMAND_RUNNER`: `command_runner` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_EVAL_ATTRIBUTE`: `eval_attribute` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_DEFAULT_REPO`: `default_repo` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_COUNTED_ONCE_SINCE`: `counted_once_since` under `[analytics]`
- `STARPULSE_CONFIG_ANALYTICS_LABELLER_URL`: `url` under `[analytics.labeller]`
- `STARPULSE_CONFIG_ANALYTICS_LABELLER_MODEL`: `model` under `[analytics.labeller]`
- `STARPULSE_CONFIG_ANALYTICS_LABELLER_INSTRUCTIONS`: `instructions` under `[analytics.labeller]`
- `STARPULSE_CONFIG_ANALYTICS_LABELLER_TIMEOUT`: `timeout` under `[analytics.labeller]`

<!-- config-reference:end -->

## Validation profile

A validation profile is one JSON file of rules for a task's fields, which the owner of a deployment keeps with their
other settings. `validation_profile_file` names it:

```toml
validation_profile_file = "validation-profile.json"
```

StarPulse loads the file, checks it, keeps the rules and checks each write of a task's `kind`, `type` or `description`
against them (Checking a write).

```json
{
  "formatVersion": 1,
  "fields": {
    "kind": {"template": "ENUM", "params": {"values": ["code", "docs"]}, "severity": "REJECT"},
    "description": {
      "template": "MARKDOWN",
      "params": {"template": "## Outcome\n\nWhat is true afterwards.\n\n## Scope\n\n- One change\n"},
      "severity": "WARN",
      "message": "Write the sections the team asks for."
    }
  }
}
```

`fields` maps a field to one rule, or to a list of 1 to 10. A rule names a `template` that StarPulse defines, gives
that template's `params`, and a `severity` of `REJECT` or `WARN`; `message` is optional. `templateVersion` is optional,
and a rule that names none means version 1 for good: a template that comes to accept something else is a new version.

| Template | Fields | `params` | A value passes when |
| --- | --- | --- | --- |
| `ENUM` | `kind`, `type` | `values`: the allowed strings, at least one, each once | It is one of them, exactly. |
| `MARKDOWN` | `description` | `template`: example Markdown holding a heading or a block | It holds what the template holds. |

`MARKDOWN` reads both texts as CommonMark with tables, and compares structure alone, never words:

- Every heading of the template is in the value with the same level and title, in any order; an HTML comment is no part
  of a title. A section runs to the next heading of its level or a higher one.
- A list, table, code block or quote under a template heading requires one of that type under that heading.
- A template section with only text requires a section that is not empty; HTML comments and rules do not count.
- Extra sections and blocks are allowed, and a heading inside a code block is code.

### Applying it

`serve` reads the file at each start and each `starpulse reload`, and keeps the rules in its store with a revision that
rises when they change. A config that names no file has no rules.

A file that cannot be read, or that holds an unknown template, version, field or parameter, or an `ENUM` with no value,
is refused whole, and the applied rules stay in force. A start still serves. A reload takes the rest of the new config,
then exits 2 with why, as the writer child that applied the file says it; it also exits 2 when that child ends, or takes
too long, before it says or before it serves. `starpulse doctor` and `GET /api/v1/doctor` fail their `validation-profile` check, naming the
file, until a start or reload takes it.

### Checking a write

A create, an edit, a batch of either, an MCP tool and a policy's `create_task` or `set_task_field` are checked before
anything is stored. With no rules, nothing is refused.

- Only a value the write sends is checked. A field left out, the default type a create takes and a cleared kind or type
  are not.
- An edit that sends a field's stored value again is not refused for it, so a task that fails the rules stays editable.
- A value a `REJECT` rule fails answers 400 `INVALID_ARGUMENT` with reason `VALIDATION_PROFILE`. Its `violations` name
  every failed rule: `field`, `rule` (such as `kind[0]`), `template`, `version`, `revision` of the applied rules,
  `message`, and the `allowed` values or the `missing` parts (`## Scope: missing list`). In a batch each names its item
  as `request`, and nothing of the batch is written.
- A value only a `WARN` rule fails is stored.
- The owner task of an incident, which StarPulse writes itself, is filed whatever the rules say, and the mismatch is
  logged.

The store takes a write only at the revision of the rules, and over the version of the task, it was checked at. When
either moved, the write is checked again.

A dry run (`POST /api/v1/tasks:judge`) does not yet check the rules.

## Tracing

The Page API exports a span for each request to a read or write route, but not for a stream, which stays open too long
to be one span. Nothing is exported until the standard OpenTelemetry environment names an endpoint:
`OTEL_EXPORTER_OTLP_ENDPOINT` (or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`) turns it on over OTLP/HTTP, and
`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` and the other `OTEL_*` variables apply as the SDK reads them. The config
file has no tracing setting.

A span is named `<method> <route>` (`GET /api/v1/docs/{id}`) and runs from the request's arrival to the last byte sent.
Its attributes are `http.request.method`, `http.route`, `http.response.status_code`, `starpulse.stream`,
`starpulse.workers_busy` and `starpulse.streams_open`. `starpulse.stream` is true for a request that answers as an event
stream, and Tempo's span metrics carry it as a dimension, so the Latency dashboard and the p95 alert leave streams out of
the request figures; `workers_busy` and `streams_open` are the request workers in use, the request itself included, and
the streams open when it arrived.

Its children are `queue` (the wait for a handler thread), `compute` (the answer built) and `write` (the answer sent),
and a `sql` for each statement the request ran, with the statement's first 500
characters as `db.statement`. Each write the request sent to the store's writer is a `store_write`, from the send to the
answer. It carries the write's name as `starpulse.write`, the exchange less the writer's work (below) as
`starpulse.writer_wait_seconds`, and how long the writer held the store for the whole batch the write was committed in as
`starpulse.writer_hold_seconds`. A write the writer never answered has no such span.

`starpulse.writer_wait_seconds` is the whole exchange less the writer's work, in four parts:

- `starpulse.writer_send_seconds`: the caller connecting and handing over the request it was answered on. It is the
  caller's own delay, but for a request too large for the socket's buffer, which also waits for the writer to read.
- `starpulse.writer_unread_seconds`: from there until the writer read it, so a writer busy with other writes. It also
  holds any earlier send the write needed.
- `starpulse.writer_queue_seconds`: from the writer reading it to the start of its work.
- `starpulse.writer_answer_seconds`: from the writer's answer to the caller having it, mostly a caller slow to read it.
  It uses the wall clock, so a clock step shifts it, and `unread` the other way.

A writer of the release before gives no split.

A slow read is a TraceQL query, such as `{ span.http.route = "/api/v1/tasks" && duration > 1s }`.

Each command StarPulse sends to herdr is a span too, from the Page API and the workers alike, named `herdr <command>`
(`herdr exec`). It carries what the command was for as `starpulse.herdr.purpose`, what asked for it as
`starpulse.herdr.reason` (`start`, `wake` or the policy action) and its task as `starpulse.task`, the last two where
known, and why it failed as `starpulse.herdr.error`. `starpulse.herdr.running` is how many of StarPulse's commands that
herdr was running, in every StarPulse process and with this one included, and `starpulse.herdr.execs_running` how many
of them were `hc exec`, the ones herdr limits. `starpulse.herdr.refused` is true where herdr said it was running too many,
and `starpulse.herdr.others` then names the others. The processes count each other through a folder beside herdr's
socket, `<socket>.starpulse`, which holds a link for each command under way; where it cannot be written, a span has no
counts.

## Scheduler

The scheduler is a switch, a capacity reading, an admission rule and a loop that acts on the rule. The switch is persisted in
the `enabled` column of the history store's `scheduler_settings` row, so it survives a restart, and it starts off. A missing row,
an unreadable store or a malformed value reads as off. The older switch file (`TOGGLE_FILE` in
`scheduler/model/toggle.py`) beside the config is imported once by `starpulse migrate`, keeping its modification
time as the row's `updated_on` (a row the store already holds wins), then renamed to the same name plus `.imported`. An
install that set `[scheduler] state_dir` moves that file from there to beside the config before `starpulse migrate`, or
switches the scheduler on again in StarPulse Admin.

`GET /api/v1/admin` answers any address with every setting the Admin view governs, in the shape of the approved mock's Admin
plus the settings the Autopilot card writes:

```json
{
  "autopilot": false,
  "harness": "claude-code",
  "fullAccounts": false,
  "quietHours": {"start": "22:00", "end": "07:00", "timezone": "Europe/Berlin"},
  "sessionCap": null,
  "cpuLimit": 95.0,
  "memoryLimit": null,
  "pauses": {"claude-code": "2026-09-01T18:00:00Z"},
  "theme": {"pack": "starpulse", "background": "slate", "imported": []},
  "prefs": {"scale": 100, "motion": true, "opensOn": "star-map", "density": "comfortable", "clock": "24"},
  "timezone": "UTC"
}
```

`timezone` is `[board] timezone`, the zone the board's day starts at midnight in; like `pauses` it is read-only, and a
`PATCH` naming it is a 400. `autopilot` is the switch. `fullAccounts` (default `false`, kept in the history store so it survives a restart) lets a
Claude session start on an account at its usage cap when no account is under it, except for a task that has had a
session, which takes one only as the `manualTarget` target; a live rate-limit hold still marks an account full, and each
start reads it. `sessionCap`, `cpuLimit` and `memoryLimit` are the Admin overrides, `null` when
`starpulse.toml` sets the value. `pauses` maps each paused harness to when its pause ends; it is read-only, and a `PATCH`
naming it is a 400. `prefs` and `theme` are the choices every device draws the page in, held in the one row of the
history store's `ui_preferences` table, so they survive a restart and a new browser starts on them. A row never written reads as the defaults above.
`prefs` holds `scale` (font size in percent, 85 to 150 in steps of 5), `motion`, `opensOn` (what a bare address opens:
`star-map` or `kanban`), `density` (`comfortable` or `compact`) and `clock` (`24` or `12`). `theme` holds `pack` and
`background`, the ids of the chosen color pack and background (built in, or one in `imported`), and `imported`, the packs
(`{id, pack}`) and backgrounds (`{id, name, n}`) an operator imported. A `PATCH` with `{"prefs": {"clock": "12"}}` changes only
the fields it names, and so does a `theme` in a `PATCH`, with `imported` replaced whole. An unknown value is a 422 `INVALID_BODY` and changes nothing.
The scheduler's status is `GET /api/v1/scheduler`, `{position, status}`; the event stream of `GET /api/v1/scheduler`
follow it from `position`, one status for each the scheduler publishes, and every `PATCH /api/v1/admin` that changes a
scheduler setting publishes one. `status` holds:

```json
{
  "enabled": false,
  "harness": "claude-code",
  "sampledAt": "2026-09-02T00:00:00.500000Z",
  "dimensions": [{"name": "cpu", "use": 35.0, "limit": 80.0}],
  "inFlight": [{"task": "TASK-1", "title": "First", "model": "standard", "started": "2026-09-01T23:56:40Z", "url": "https://claude.ai/code/session_01"}],
  "next": {"task": "TASK-2", "title": "Second", "verdict": "waits", "reason": "cpu", "priority": "high/low"},
  "launching": [{"task": "TASK-4"}],
  "pauses": [{"harness": "claude-code", "until": "2026-09-02T10:20:00Z", "reason": "usage limit"}],
  "sessionsByHarness": [{"harness": "claude-code", "use": 1.0, "limit": 3.0}],
  "needsOperator": [{"task": "TASK-3", "title": "Choose the store"}],
  "blockedBy": [{"name": "cpu", "use": 95.0, "limit": 80.0}, {"name": "start-limit", "use": 48, "limit": 48, "count": 3}],
  "gateHistory": [{"at": "2026-09-02T00:00:00.500000Z", "dimensions": [{"name": "cpu", "use": 95.0, "limit": 80.0}], "blockedBy": [{"name": "cpu", "use": 95.0, "limit": 80.0}]}]
}
```

`harness` is the selected harness (default `claude-code`), which the loop starts sessions on while it has usage left (Dispatch,
below); `PATCH /api/v1/admin` with `{"harness": "<name>"}` selects another.
`quietHours` is the daily window in which the loop admits nothing, or `null` for none (see Quiet hours below).
`dimensions` lists `cpu`, `memory`, `sessions` and `review` in that order, each as its use against its limit; the
`sessions` meter follows the selected harness's cap: an Admin override if one is saved (see Session cap below), else
`limits.sessions`.
`sessionCap` names that cap as `{"harness", "limit", "source", "configLimit"}`: `source` is `admin` for an override or
`starpulse.toml`, and `configLimit` is what the config sets.
`capacityLimits` names the `cpu` and `memory` limits the same way, each as `{"limit", "source", "configLimit"}`: `source` is
`admin` for an override (see Capacity limits below) or `starpulse.toml`, and the `cpu` and `memory` dimensions follow `limit`.
`sessionsByHarness` names each harness in use, and the selected one, with its in-flight count against its own cap. A started session counts while its task
is In Progress or it has shown an event inside half an hour of its start; one at a prompt that never claimed its task
frees its slot. A credit or usage pause for one
harness lands in `pauses` and blocks admission for that harness only.
Every time in it is ISO 8601 text with its offset. `dimensions` is empty with `sampledAt` null until the first sample.

- `cpu` and `memory` are the host's busy share over the last 60 seconds and its used share, in percent, read with psutil. With a dispatch loop each is the use `blockedBy` judges, the sampled value plus the demand of a start the sampler does not count yet.
  `[scheduler] cpu_excluded_groups` lists control groups (cgroup v2) whose use `cpu` leaves out, for work that runs at idle
  priority and yields to a session. Each covers the groups under it, so one inside another is refused. A group that does not
  exist counts as no use, so a mistyped path changes nothing, and `memory` always counts the whole host.
- `sessions` counts the tasks with an active harness session; with a dispatch loop it is the selected harness's `sessionsByHarness` use: running sessions only, without the starts still waiting.
- `review` sums the `size-N` labels of the tasks in `review_lane`; a task without one counts 3.

`inFlight`, `next`, `launching`, `pauses` and `needsOperator` come from the dispatch loop, so a server that runs none leaves them out.

- `inFlight` lists every live session holding an In Progress task, oldest first, each with its task, title, agent
  model, start time (ISO 8601) and session address (`url`); it is `[]` when none runs. It includes the
  sessions `POST /api/v1/tasks/{id}:start` or the operator opened, which have no known address (`url` is `""`) and count against the
  default harness's cap; a session is live while its harness machine has an event in the last 30 minutes, active or stopped,
  because every mid-turn reply stops the machine until the next tool result. A task whose assignee session wrote its transcript in the last 30 minutes, as its account's adapter reads it on that machine, is listed too when no harness
  row is on the task (a session opened on another branch keys its events there); it has no `url`, and is not counted against a cap.
- `next` is what the next pass would do, whatever the switch says: the task `decide` ranks first among those that fit, with
  `verdict` `starting` and `reason` `goes next`; when none fits, the top-ranked task with `verdict` `waits` and the first
  dimension it overfits as `reason`. Inside the quiet hours the top-ranked task `waits` with `reason` `quiet hours`,
  whatever room the host has. While a harness pause holds, it `waits` with `reason` `<harness> <pause reason>`, such as `<harness> usage limit`. It is
  `null` before the first sample or with no workable task in the eligible lane. Reading it logs no decision. Its `priority`
  names the Priority matrix cell the task ranked by (`high/low`, or `default`).
- `launching` lists the tasks the loop picked that are still in the eligible lane while their sessions launch, oldest pick
  first. A task leaves it once its session starts or its start fails. A pick held for want of room is not in it, nor is the task actor's own start of an alert's owner task. It is
  `[]` when none is launching.
- `pauses` lists each harness whose admission is paused until `until` after a usage or credit-limit
  start, with `reason` `usage limit`, or an hour after a start halted on a missing binary, with `reason` `start halted: <the
  refusal, which names the path>`. The key is absent when none are paused. A pause holds the loop's picks and every start
  that opens on that harness (see Session capacity); a start the task actor could not make that fails this way pauses the
  harness it ran on.
- `needsOperator` lists the `kind-decide` tasks in the eligible lane, each with its task and title. Admission starts one
  last (see Fit and Order); its session frames the choice and parks for the operator's answer. It is `[]` when there
  are none.
- `blockedBy` lists every gate holding admission back now, each as `{name, use, limit}` for `sessions`, `cpu`, `memory` or
  `review`, in that order (`next.reason` still names the first). The `sessions` use includes a slot for each waiting start, so it may exceed the `sessions` dimension's; its row then has `waiting`, the number of those starts. While the starter refuses a start with "N of M task
  sessions are live" it adds `{name: "start-limit", use: N, limit: M, count}`, where `count` is the refusals since the
  last accepted start. It is `[]` when nothing holds.
- `gateHistory` is the last 20 gate readings (`at`, `dimensions`, `blockedBy`) the loop kept in its event log, newest
  last. A row is added when the blocking gates change, or five minutes after the last row; the log keeps 100. A row's
  `sessions` use is what admission judged, so it includes the waiting starts.
  It is the loop's own record and needs no Prometheus.

`PATCH /api/v1/admin` with `{"autopilot": true}` or `{"autopilot": false}` sets the switch, and with
`{"quietHours": {"start": "HH:MM", "end": "HH:MM", "timezone": "<IANA zone>"}}` or `{"quietHours": null}` sets or clears
the quiet hours; `{"fullAccounts": true}` or `{"fullAccounts": false}` sets that choice; `{"sessionCap": <whole number above zero>}` or `{"sessionCap": null}` sets or clears the selected
harness's session cap; `{"cpuLimit": <percent above 0, up to 100>}` or `{"memoryLimit": <percent>}` sets, and `null` clears, that
admission limit; a body may carry several. It answers the same body as the `GET`, and a body with anything wrong changes
nothing: one the request model refuses is a 422 (`INVALID_BODY`, or `UNKNOWN_FIELD` for a key the route does not take),
and one refused after it parses, such as `{}`, is a 400. It answers only the `writers` networks, with 403 elsewhere, and like every write it needs
`Content-Type: application/json`. A `serve` that runs no scheduler, an adapter-kit server, answers 404.

The sampler reads every 60 seconds. The first sample is a baseline; after it, a dimension going from below its limit
to at or over it, or back, logs one `StarPulse scheduler: <dimension> is full|free (<use> of <limit>)` line.

StarPulse Admin's Scheduler card shows it: the switch with **On** or **Paused**, a meter per dimension (amber from
80% of its limit, red past it, dimmed while the switch is off), the next pick as text (its task, title and `starting`
in green or `waits: <reason>` in yellow, or, with no next pick, `Starting TASK-1 and 3 more` for the
`launching` tasks and **Nothing eligible** when there are none), the Blocked by row (when starts wait, sessions reads `sessions: 2 running, 13 waiting to start`), the count of sessions in flight (the selected
harness's `sessionsByHarness` use, else the Sessions dimension's, else the length of `inFlight`), the session cap row, the CPU and memory limit rows, and the quiet hours row. A click on the switch sends the
`PATCH` with no dialog, and a refusal shows its reason under the switch. The card reads `next` from the same body when it
carries it, and shows no pick without it. It reads once when Admin opens and follows the `scheduler`
subscription after. A server with no scheduler (404) shows the card with its reason and no controls. The Kanban draws no
scheduler control.

### Session cap

The Scheduler card's **Session cap** row sets the selected harness's cap from StarPulse Admin, over `starpulse.toml`.
`PATCH /api/v1/admin {"sessionCap": 12}` keeps 12 for that harness in the history store (a
`session_cap_<harness>` column of `scheduler_settings`, one per harness); `{"sessionCap": null}` clears it, and the config's cap applies again.
Anything but a whole number above zero or `null` is a 422 `INVALID_BODY` that changes the stored cap not at all. The
admission loop reads the
override on every pass and a save wakes it, so a new cap takes effect with no restart; sessions already running past a
lowered cap continue and the admission loop starts nothing new until the count falls under it. The cap bounds only
autopilot admissions: an ad hoc start (`POST /api/v1/tasks/{id}:start`) goes through past it. The override survives a restart. The
sampler's full/free log lines still read the configured limit.

### Account pick

Which of a harness's `[[accounts]]` takes the next session the built-in starter starts is one stored choice, kept in the
history store beside the scheduler's settings. `GET /api/v1/accountPick` answers `rule`, `highWaterPercent`, `target`
and `outOfUsage` ("A task out of usage", below), and `PATCH` changes what it names:

- `closestRefresh`, the default: among accounts with room, one under 95% of every window goes before one over it, then
  the one whose week resets soonest, else the first listed.
- `highWater`: the first listed account with room under `highWaterPercent` (1 to 100, default 95), else the first listed
  with room.
- `roundRobin`: each account in turn, in listed order, skipping one that takes no session.
- `manualTarget`: `target`, and no other. When it cannot take the session the start is refused.

The rule picks for a new session. A resume that reopens a task's conversation keeps the account it ran on, whatever the
rule, `manualTarget` included, while that account has usage. When it is out, a new session starts on the account the
rule picks, and with no account having room the resume waits for one. A restart or an event's wake of a session whose
account is out opens nothing and stops nothing.

An account is full when a window of its posted usage is at 99%, a usage-limit stop still holds it, or its `session_limit`
is reached. Admin's `fullAccounts` lets one that is full by its posted usage take a session: under `manualTarget` the
target, else one only when no account has room. A task that has had a session takes such an account only as the
`manualTarget` target. An account that is down takes none under any rule, whatever
`fullAccounts` says. A `rule` that is none of the four, a mark out of range, a manual target that names no account or a
`target` that names none is a 422 that changes nothing. A change of rule or target moves no running session; running
out of usage does ("A task out of usage", below).

#### A task out of usage

`outOfUsage` says what a task that has had a session does when that session's account runs out: it stopped on a usage
limit, it is full by its posted usage (unless it is the `manualTarget` target and `fullAccounts` is on), or the pool its
model draws on is spent.

- `SWITCH`, the default: the next account of its own harness with room takes it, as `rule` picks, and an account of the
  selected harness when its own has none.
- `PAUSE`: the task stays on its account, though another has room. Its start is refused, naming the account and when its
  usage resets, and is tried again after `[session] attach_s`, or once an account has room when admission refused it. The
  task actor comments the account and reset once, whichever refused. After the reset, until a resume of the task goes
  through, it still takes that account alone and carries the conversation it waited for on, however long it waited: a
  session stopped on the limit is closed and reopened there, and `[session] fresh_after_s` starts none anew.

A session at work when posted usage fills its account is treated as stopped on that limit once its turn ends, as one
on usage credits is never stopped by it. Its stop at that turn end is not refused for a missing exit. A session whose
background command or helper still runs, by its turn end's list or by what StarPulse reads of the session, is left until
a later turn ends without one, so a running command is never cut off. The `manualTarget` target keeps its sessions,
whatever `fullAccounts` says. A full Cursor pool moves nothing. While a task session's usage-limit stop is unanswered,
the lines the board holds for it are not delivered, so none starts a turn on it. StarPulse acts on the posted usage and
the turn's end, and polls neither.

A change to `SWITCH` frees a paused task at its next try. `:switchAccount` and a start that names another harness move a
task whatever the choice, as does a policy's or the scheduler's start of a Ready task while another harness is selected.
A task with no session is not paused.

A harness in `harnesses_file` or `PATCH /api/v1/harnesses` may declare its `usage_period` (`usagePeriod` in the API):
`FIVE_HOUR_WEEKLY`, `WEEKLY` or `MONTHLY`, a monthly one with a `reset_day` (`resetDay` in the API) from 1 to 31, which a
month too short for it resets on its last day. None is declared by default. A pool posted with no `resetsOn` resets at
midnight UTC on that day, and is refused for a harness with no monthly period.

A Cursor start also waits while the pool its model draws on is at 99%: `included` for a Grok or Composer model, `other`
for any other, and either for a start that names no model. The refusal names the pool and its reset. `fullAccounts` does
not lift it, as use past a pool can be billed.

### Capacity limits

The Scheduler card's **CPU limit** and **Memory limit** rows set the two host limits from StarPulse Admin, over
`[scheduler.limits]` in `starpulse.toml`. `PATCH /api/v1/admin {"cpuLimit": 95, "memoryLimit": 70}` keeps both in the
history store (the `cpu_limit` and `memory_limit` columns of `scheduler_settings`, one percent per dimension); `null` clears one, and the config's limit
applies again. Anything but a number above 0 and up to 100, or `null`, is a 422 `INVALID_BODY` that changes neither
stored limit. The sampler reads the limit on every call and a save wakes the loop, so the next admission pass judges cpu
and memory against the new limit with no restart, and the sampler's full/free lines follow it. The override survives a restart and a reload; the
`review` limit and the other settings have no override.

### Quiet hours

The quiet hours are a daily window, from `start` up to but not including `end` on `timezone`'s wall clock, in which the
loop admits nothing; an `end` before the `start` runs past midnight. Sessions already running continue, and the loop
still finishes and settles them: only admission stops, as with the switch off. The window is the `quiet_start`, `quiet_end` and `quiet_timezone`
columns of `scheduler_settings`, so it survives a restart; null columns, or a row that cannot be read, are no window. Setting it wakes
the loop, so a window that no longer covers now admits at once. There is no config key: the operator sets it from
StarPulse Admin, whose Scheduler card has a **Quiet hours** row (a switch, start and end times, and Save) that
sends the browser's own zone with the times.

### Admission

`scheduler.admission.decide` answers, for each workable task in the eligible lane, whether it fits and where it ranks. It is
a pure function of the open tasks, the sampler's readings, the `[scheduler]` policy.

- **Demand.** A task draws `size points x its tier's weight` percent of CPU and of memory, one session, and its points of
  review. The tier is the task's `model`; a model with no weight, or no
  model, prices at the dearest weight. Past runs never change the price.
- **Fit.** A task whose `model` names no tier with a weight is refused as `no agent profile`, since its session would
  run on whatever model the harness defaults to. Any other task is admitted only if its demand is at most the headroom
  (limit less use) on every dimension; otherwise the decision names the first dimension it overfits, in the order
  sessions, cpu, memory, review, so a `cpu` refusal of a new session means a slot was free. A task of kind `decide` (the `decide` tier)
  fits against the headroom less the demand of every other admitted task, so it never takes room a
  mitigation, bug or story task needs.
- **Order.** The admitted tasks go first by tier: `regression` (the `regression` label), then `bug` (type `bug`), then
  `standard`, then `decide` (kind `decide`); a `blocker` task goes before every tier. A task whose Impact and Urgency
  are both `high` goes directly after the `regression` tier, ahead of every other `bug` and `standard` task; a `decide`
  task stays last whatever its rating. The tasks rated high on both go among themselves by tier. Within a tier, tasks
  then go by the heaviest Priority weight, then their milestone's share done (done tasks over all its unarchived tasks,
  counted only at 90% or more, the higher first), then the most open tasks they hold alone (those whose unfinished
  dependencies lead back to that task and no other), then the deepest critical path (the task itself plus the longest
  chain of open tasks waiting on it), the lowest id breaking a tie. The weight is the
  Priority matrix cell of the task's `<impact>/<urgency>` (`high/low`), 1 to 9 as the product
  of the two levels' places (low 1, medium 2, high 3); a task missing either field ranks under `default`, 4.
- **Log.** Each decision logs one line:
  `StarPulse scheduler: <task> admitted|refused (<dimension> full|no agent profile) enforced_rank=<n>`.
  The rank numbers the admitted tasks from 1; a refused task has none.

Each ended run is observed on `/metrics`, by `tier`, `points` and `outcome`: `starpulse_autopilot_runs_total`, the
`starpulse_autopilot_run_seconds` histogram of its duration, and `starpulse_autopilot_run_peak_cpu_percent` and
`starpulse_autopilot_run_peak_memory_percent` of the most CPU and memory it drew. The loop keeps the exposition in the
store and the Page API relays it, so a restart starts the series from zero.

### Session capacity

The `sessions` context owns whether a new session process may start: the `sessions` cap, pause and account room of the harness
it opens on, and the `cpu` and `memory` limits, with the Admin overrides read at each ask. That harness is the one the
start will open on (Dispatch, below). A live session counts against its own harness's cap,
and a waiting start against the cap of the harness it will open on. Admission is asked only where a process would start: a Ready pick, a restart,
a resume or revive of a task with no live session and the launch for an unheld task the operator moved to
`in_progress`. A nudge, a resume into a live session and a lane move ask nothing, so they need no running scheduler.
A task already `in_progress` and a start asked for by hand (`POST /api/v1/tasks/{id}:start`) wait for no slot,
`cpu` or `memory`: such a resume, revive, restart, launch, policy, usage-limit or asked start is held only while every account is out of usage (`account_room_alert`, which speaks for Claude Code's
accounts alone, lifted by `fullAccounts`) or its harness is paused (`pauses`, below, which `fullAccounts` does not
lift), in place, and sent once that ends. A Ready pick and a release from `waiting` wait for a slot, and every start for a
paused harness waits for the pause, an alert owner's included.
`cpu` and `memory` refuse at or over their limit; the built-in CPU reading averages the last minute and, after a minute
with no reading, samples one second afresh. A refused start is kept in the `state` bucket's `starts.waiting` entry,
holding no slot; the task actor sends it when a run, a setting or a harness pause changes, and tries one refused for
headroom or a pause again after the start bound. A freed slot goes first to the held starts other than the scheduler's picks, the one refused first
first, then to the picks in the scheduler's admission order; a start already being sent keeps its slot.
The operator-move launch stays there until the starter accepts or refuses it, so a restart sends it again. The scheduler leaves a task with a waiting start out of Ready work.

A Ready pick never queues for a slot: the task actor withdraws one the open slots do not reach, and its task is Ready
work again, ranked afresh with the rest once its start cooldown ends. A pick refused for headroom, an account or a pause keeps
waiting. The scheduler's admission, unlike Sessions, counts a slot as taken for each waiting start that needs one and for
each live session on an eligible-lane task, both on the harness the pick opens on, so a sent pick's session holds its
slot before its task is `in_progress`. The `scheduler` status's `blockedBy` counts those slots on that harness; its
`sessions` dimension and `sessionsByHarness` count running sessions and none of the waiting starts.

### Dispatch

While the switch is on, the loop calls `decide` and asks Sessions to start the admitted tasks. The loop
picks no `in_progress` task: the task actor wakes or resumes the session of one sent back. The loop runs on events, never on a dispatch timer:

- a task enters the eligible lane (or a task there becomes workable);
- a harness session stops, or a started task changes;
- any task finishes: a finished task takes no place in the order, so what a Ready task holds alone can change;
- the switch turns on;
- the sampler's reading of a dimension crosses its limit;
- the feed's `scheduler` status event of a new sample says the next pick would start: a task's demand can fit a
  dimension's headroom without the dimension ever having reached its limit, so a crossing alone would leave it waiting.
  The loop reads that event from the feed it already subscribes to once per sample.

Each pass starts the first admitted task, then decides again over readings that carry that task's demand, so two tasks that
do not fit together are never both started in one pass, and a pass picks no more tasks than there are open slots. With
every slot taken the next pick names the top Ready task, which `waits` with `reason` `sessions`. A run holds its capacity from its start until its task leaves
`in_progress`; until the harness reports the session active the loop adds that demand to the sampler's readings itself.
A start that fails (`StartFailedError`) is logged and its task skipped for a backoff of 30 seconds that doubles with
each further failure, up to 30 minutes, unless the refusal names a usage or credit limit: admission for that harness then
pauses until the reset clock the message names (or five hours when it names none), `GET /api/v1/admin` lists it under
`pauses`, the `scheduler` query's status lists it with its reason, and the next pick `waits` with `reason` `<harness> usage limit`. A refusal that names a missing binary
(`the starpulse binary is missing: <path>`, `needs <binary> on PATH`) fails again until the host changes, so it halts
admission for that harness for an hour after the first occurrence: one `ERROR` journal line names the refusal and path, `pauses`
lists it with `reason` `start halted: <refusal>`, and one start tries again when the hour ends. A start that succeeds comments
`Scheduler started <task>: <session address>` on the task; a board that refuses the comment leaves the session started.
The loop keeps a start's time before it sends the start, so a StarPulse restart while the session still launches does
not start the task again inside the 15-minute start cooldown; a failed start drops that time unless its
`StartFailedError` is `unanswered` (a start the terminal gave no answer to, timed out or unreadable), whose session may
still be launching. A pick the task actor withdraws for want of a session slot, with no start sent and unanswered,
drops that time too, so the task keeps its place for the next free slot. A start or resume that failed on a board fault (`StartFailedError.board_fault`: StarPulse failed, not the task) parks the task in Waiting on the `board_fault_deploy` component's `applied` event, so the next such deploy resumes it; with none set, or on any other failure, the task actor keeps a failed run, which a policy's rule reacts to (the shipped rules park the task in Needs attention). A start or resume refused because another session holds the task (`is held by running session`) parks nothing, since the task is running; a Ready start so refused keeps its cooldown. A start the board or the terminal did not answer (`did not answer`, or `timed out`) leaves its task Ready for the next admission; any other failed start is handed to the task actor, which keeps it the same way.

The built-in starter opens the harness's launch command,
`claude --session-id <uuid> --name <task> --mcp-config <tools> --settings <hooks>`, through the account's `adapter`, so
the harness has to be on `PATH` on that account's machine. With no account that names one, every start and resume the
server asks of the starter is refused, saying so. A shell in the pane sets `STARPULSE_LAUNCH` to the new session id and appends `starpulse.session=<id>` to any
`OTEL_RESOURCE_ATTRIBUTES` the pane inherits. Every start, restart and resume of a task's session also sets
`STARPULSE_TASK` to the task and `STARPULSE_WORKTREE` to the folder it works in, which the tool server's headers are
filled from; where Cursor makes its own worktree, a shell on the session's machine names the folder Cursor puts it in.
The task is held by that new session id, and its spend bills there; for Cursor the id is the chat
`cursor-agent create-chat` makes, which the launch then resumes. A new session's first message is the line
`Start <task>`, then any lines the start carries, then the task's brief as plain text: its title, size and `etag`,
description, open criteria, notes and the comments a `board_task` read returns unasked, read as that tool reads them.
A brief that takes the message past what the harness takes (150,000 bytes for Claude Code, 12,000 for Cursor, whose
message is on its command) is left out whole, and the session reads the task. A reopened conversation holds its brief, so
it is handed only the lines. Claude Code's message goes through its inbox, which the `SessionStart` hook in
`--settings` registers: StarPulse writes it there through the account's adapter and records the session `opened`;
Cursor's is on the launch command, its opening recorded by the starter.

A task that has had a session stays on that session's harness, whichever one Autopilot is set to: its resume, its start
when moved to In Progress and a policy's start of it all take it, as does a `POST /api/v1/tasks/{id}:start` that names no
harness. A Ready task is new work, so a policy's or the scheduler's start of it takes the selected harness, as does a task
with no earlier session, unless that has no usage left (below). A start that names a harness, as the Start button does, keeps it. So that a harness switch still
moves it, a task also takes the selected one when its harness has no account with usage left and the account pick's
`outOfUsage` is `SWITCH`: each is stopped on a limit, has the pool the task's model draws on spent, or is full while
Admin takes no full account, or the config names none. So does a task stopped on a limit whose session records no
account. An account at its session limit or down only makes the start wait.

New work that names no harness leaves the selected one only once that has no usage left. A harness has usage left while
it has an account that is not stopped on a limit, has the pool the task's model draws on unspent, and is not full, or
is full while Admin takes full accounts (a task that has had a session takes such a one only as the manual target).
Under `manualTarget`, a harness that holds the target is judged by that account alone. A usage-limit pause of a harness
leaves it none.

- `SWITCH`: the start opens, and is admitted, on the first other harness in the order of the config's accounts that has
  usage left, can start sessions and is not paused; under `manualTarget`, only the target's. With none, the start waits
  for the selected one. Autopilot's cap, pause and account-room gates are read before it picks a task, for the harness
  a task with no session and no model would open on. A Ready task that has had a session, or whose model's pool is
  spent, can open on another one.
- `PAUSE`: the start stays on the selected harness and opens or waits as any start. The task actor comments once,
  naming the account that is out, when it resets and another harness with usage left to name on the start, or that none
  can take it. It does not comment again on that harness until the reset it named has passed.

A resume of a task whose Claude Code session ended reopens that conversation (`claude --resume <id>`) on the account it
ran on, and hands it the `wake` rule's words and any held lines the same way. It starts a new session instead, on
the account the account rule picks, when that account is down or has no room, when the transcript or the folder it began
in is gone, when the terminal does not reopen it, when the task was switched off that session,
and when the resume starts another harness than the one it ran in. A session stopped on its account's
usage limit moves to another account in a new session unless `outOfUsage` is `PAUSE`, and a start from the Start button
is always a new one.

Lines waiting for an ended session start one only while its task is worked or reviewed. Any other unfinished task,
parked, Waiting or Ready among them, keeps them until it is worked or reviewed again, and the session then holding it
gets them once.

With `[session] fresh_after_s` set, a task woken longer than that after it paused starts a new session too, when the
pause left a checkpoint: the comment `board_park` and `board_ask` leave of where the work stands, the next step, what was
tried and rejected, and which files matter. A task `outOfUsage` `PAUSE` kept waiting for its account reopens instead. The new session is handed the question's answer with `Resume <task>`, and one
first bound after that checkpoint was left, as it is, is reopened by later wakes. It is decided at the wake, with no
timer. A session still running takes its lines in its inbox as before; one its user stopped is ended to be answered, so
it follows the same rule.

A Claude Code launch also carries, on its command, HTTP hooks that post each prompt, turn end and `board_take` call to
`POST /api/v1/sessions:hook`, and the `starpulse` tool server; it writes neither to a settings file of the harness. Both name
StarPulse's address as the session's machine reaches it: the account's `starpulse_url`, else `STARPULSE_URL`, else
`http://127.0.0.1:<port>` from the `port` key, which a `--port` flag does not change. On an SSH account with no
`starpulse_url`, the last two are replaced by the address of the way back on that machine. The hooks send
`X-Starpulse-Session`, filled from `STARPULSE_LAUNCH`, so a `board_take` call keeps its input.

Claude Code asks whether to trust a folder its account has not opened before, and a session waiting there takes no turn.
StarPulse marks no folder trusted: on each account's machine, trust the folder the sessions' workspaces are made in.

At that start, each prompt and each turn end a Claude Code session's hooks also run one `curl` line, which posts the
hook's input with the session's inbox socket and token to
[`POST /api/v1/sessions:hook`](endpoints/board.md), where StarPulse keeps them for a wake. The session's machine needs
`curl`. The token reaches `curl` on a here-document and the input on stdin, so no command line holds either.

A rule of the policy decides each start the task actor makes: the scheduler's pick, the Start
button, a task moved back to In Progress and a resume. A start waits among the stored start requests until there is room
(Session capacity, above). The `launch` machine then records `START_ASKED`, `ROOM_FOUND` and, once a
`make_workspace` rule has run, `WORKSPACE_READY`. A `make_workspace` or `launch` rule on one of these, by a `transition`
hook, runs as it is recorded and leaves an actor history entry; the scaffolded policy makes the workspace on `ROOM_FOUND` and
launches on `WORKSPACE_READY`. A start the config cannot make records nothing.
The session opens in the workspace, else in the config directory, and the `harness` machine records `SESSION_STARTED`.
A failed workspace records `WORKSPACE_FAILED` and launches nothing. With no `launch` rule no session starts, and the
task says so as any failed start does. The Start button waits here only while no account of its
harness has room: the session cap and the CPU and memory limits hold the scheduler's picks, never it.
A task that finishes while its start is on the way gets no session: the starter asks before the workspace is made and
again before the session opens, and that refusal counts as no failure. A restart asks too, before it resumes the
session it stopped.

Every session is started, watched, reopened and closed through the `adapter` (`herdr` or `ssh`) of its account's
`[[accounts]]` row, on that account's machine as `starpulse-<task>`. StarPulse starts and reaches no session on its own
machine by itself: to run sessions there, give the account an adapter that reaches it. The starter opens nothing on an
account that names none, and a session a person opens there takes tasks, but runs no command step and is sent no wake.
Settings that still carry `terminal` are refused at start.

A session a person opened is on the account its row records, else the one whose `env` sets the `CLAUDE_CONFIG_DIR` the
session runs under. It sends that folder with its tool calls (`X-Starpulse-Config-Dir`) and with each registration of
its inbox, empty for the default account, whose `env` sets none. A session that sends no folder, or one that no account
or more than one names, is reached on no machine, and what it asked for is refused with the reason.

Two wakes cannot succeed on a retry: one for a session whose account cannot be told, so one whose row names no account
and that sent no folder, or one that no account or more than one names, or whose harness has no such folder; and one for
an ended session whose folder is gone from its account's machine, as a removed worktree is. Their events are dropped at
the first refusal. The session is marked with the reason, which `GET /api/v1/sessions` and its stream give as
`unreachable` for a session bound to a task; one bound to none is listed by no read, so only the server's log says it.
The mark goes once an event reaches the session, or it registers saying another folder; each later event is tried once.
Every other refusal, such as an account's machine being down or an account that is not in settings or names no adapter,
is retried.

The built-in starter starts the harness the start names, through that harness's adapter and on one of its accounts
when it lists any, and ignores `mode`. A harness with no adapter is refused. `start_sessions = false` turns it off:
the task actor's and the scheduler's starts and resumes are refused naming the key, and the
Start route answers 404.

When a run's task leaves the eligible lane and `in_progress`, the loop writes its outcome (the lane it went to), duration and
peak on `/metrics`. When the harness session stops while the task is still in those lanes, the run is written as
`session-ended` and the task is held out of admission until a person or the sweep moves it; a later tool or start on the
same session revives that run instead of starting another.
The scheduler never moves a task for an idle session. The sampler period (60 seconds) is the only timer; it finishes
runs and never admits.

The runs in flight, each task's last start time and the capacity sample last written live in the NATS `state` bucket
(`scheduler.inflight`, `scheduler.starts`, `scheduler.sample`), so a restart restores them: the `scheduler` query still
lists the sessions, the loop still settles and records them, and a task it already started is not started again. A restart
logs `StarPulse scheduler: restored N in-flight`. A start still inside 15 minutes (`START_COOLDOWN`) is not admitted
even when the in-flight row is missing, so a restart that lost that row does not send a second `started`.
Each row is written only when it changed. The sample's time and the host's CPU and memory percentages move on every
pass, so the kept sample is rewritten only when a session or review count or a limit changes, a dimension becomes
full or stops being full, or it is the first pass since a start was wanted, which moves
`starpulse_autopilot_sampled_timestamp_seconds` past that want. A restart shows that sample, with its own `sampledAt`, until the first live pass.
Held `session-ended` tasks and harness pauses live in the same bucket (`scheduler.held`, `scheduler.harness_pauses`), so
a restart still keeps those tasks out of admission and keeps that harness paused.

## Release

With a `[release]` table, `serve` moves each Waiting task to Ready once all of its dependencies have settled, through the
board's task editor, which records a comment on the task. It checks every 30 seconds after the Board replay, so a task is
Ready within one poll of its last dependency settling. A board with no dependencies has nothing to release, and a config
without the table releases nothing.

A dependency settles when its task has ended (Done or Archived). Archiving a task keeps every
dependent's link to it. A Done task is not archived: the write is refused with 409 until the task is reopened, and the task
actor drops an archive asked of a task that finished first. A task whose description declares Start Criteria that name event subjects is left to those events, whatever its dependencies.

`settle = "pin-bump"` is the stricter rule for a parent that applies a child repository by pin bump (`[[repos]]`; it is
refused without one). A dependency task that cites a pull request in such a repository settles only when:

- the pull request is merged and the PR store holds its merge commit;
- a later merged pull request of the same owner, in a repository that is not pinned, changed the submodule's path and pins
  a commit containing that merge commit (`pins.link`, the rule that sets a pull request's `applied_by`); or, for a pin
  pushed with no pull request, the default branch of such a repository pins a commit containing it (`Pins.head`, its
  head commit read again at most once a minute and never saved).

A pull request the store does not hold, or holds open, holds the dependent, the fail-closed direction. A closed, unmerged
one never reaches the pin and is ignored. The bump is looked for among the store's merged pull requests, so one no task
cites still settles the dependency, while one older than the store's records is not found and holds it. The pointer and
containment reads are the memoized GitHub REST calls the pull request projection makes; a path a merge does not pin (GitHub's
404) is a remembered answer too, so only a read GitHub could not answer is asked again.

`settle = "release"` with `repo = "owner/name"` is the rule for a repository this process is itself released from, so a
merge is live once the running build holds it, not once a parent pins it (it needs no `[[repos]]`, and `repo` is refused
under any other rule). A dependency task that cites a pull request in `repo` settles only when:

- the pull request is merged and the PR store holds its merge commit;
- the running build's commit contains that merge commit (`Pins.reaches`, the GitHub `compare` the pin rule uses).

The running build's commit is the `+g<sha>` of the PEP 440 local version of the installed `starpulse` distribution (a wheel
tagged `<tag>.post<n>+g<sha>`), read once per process. A build with no such commit (a release tag, a source checkout)
holds every such dependent, the fail-closed direction, as do a pull request the store does not hold or holds open; a
closed, unmerged one is ignored. A dependency citing a pull request in any other repository settles on Done. The rule is
re-derived each poll, so a restart onto the new build settles the dependents its merge is now live in.

## Task actor

With a `[board.actor]` table, `serve` runs the task actor: an in-process worker that moves a task out of a lane when a
fact that lane's machine state waits on (`waits`, [Public surface](public-surface.md)) holds, through the board's task
editor as actor `starpulse/task-actor`. The board must edit tasks, else `serve` refuses to start. The table's keys are `repo`, `owner_source` and `merge_label`; the deprecated `gitmodules` and `branches` are ignored with a warning. `repo` (`owner/name`) names the board's own repository: its pull
requests read as `PR #N` in a closing comment, every other repository's as its URL. `owner_source` is the `producer:key` prefix of the `source` of the tasks that own a shared check failure; with it and `repo` set, the `stale_owner` field (below) reads that repository's `main`.

`merge_label` names the pull request label that gives merge intent. With the `github` adapter enabled, adding it to a
pull request adds a label of the same name to each task linking that pull request, and removing it removes the task's,
each through the board's task editor as actor `starpulse/task-actor`. Every other label, and a pull request no task
links, changes no task. With a `GITHUB_TOKEN` or `GH_TOKEN`, a delivery the pull request's current labels contradict, as
a redelivered addition after a removal does, changes nothing. Unset, no label is mirrored. A merge checks an open criterion that opens
with `[board] render_approval` when a person made it, or a bot on a task carrying `merge_label`; any other bot merge,
and one whose merger no delivery named, leaves it open.

A session step happens only where a rule tests its field: a condition hook on a lane, with a `post_event` action on
`harness`. A new install's rules test `idle_settle` (`NUDGE`, which also has the end of a turn refused) and
`silent_session` (`NUDGE`, a session silent past the silence setting); with no such rule the actor takes neither, and
no park for no progress follows one never taken. `ended_session`, `dispatch_held` and `open_session` are the other
session fields a rule may test. Each step taken is an actor history entry naming its rule. Neither a lost session nor
a policy's `launch` replaces a holder whose harness has no `watch` ability.

A restart the actor makes on its own happens only where a `wake` rule binds its cause on the `session_due` task change
([Policies](endpoints/policies.md)): a lost session, a start that reported no session, a session stopped on its usage
limit, and events for an ended session. A new install ships one rule for each, and the rule's `text` is what the session
is told. The actor still holds such a restart back for room, after one with no progress, and for the other limits
below.

The messages the actor sends on its own go by rule the same way: the operator's answer (`answer`), the board's open
question (`question`), a Done task a Needs attention reason names (`blocker_done`), the criteria a task sent back from
Review still owes (`criteria_owed`) and a refused move to Review (`review_refused`). A new install ships one rule for
each, whose `text` is `{reason}`, the actor's own words: a `wake` for an answer and for owed criteria, a `send_message`
for the rest, which never starts a session. The one answer rule covers every lane, an answer that keeps its task in
Needs attention included, and restarts a holder that has ended. An answer no rule delivers is said in a comment on its
task. An answer to a session its user stopped still arrives as that user's own prompt, and needs the `wake` rule.

The rules pick a task's lane, and each rule's own condition tests that no rule it gives way to holds, so the order they
are listed in means nothing. A task moves only along a move the Board machine draws from its lane. The rules `init`
writes keep this precedence, a line giving way to those above it:

1. A task frozen, or moved by hand, keeps that lane until its facts next change. A deadline passing is such a change for a task moved by hand.
2. A question for the operator is open and no turn is running: Needs attention.
3. The work is finished, every acceptance criterion met or struck: Done. A merged task that is not in Review passes through Review first.
4. A blocker is open: Waiting.
5. Ready for review: Review. The pull request is ready and the board's rules for entering Review pass.
   Below it, a task whose word criteria are all met waits where its open proof belongs: Needs attention for a sign-off,
   else Waiting for an event that is not its pull request's.
6. The actor gave up on the holder and no turn is running: Needs attention.
7. In Progress if the task was ever started, else Ready.

A task's own pull requests, which its lane follows, are those it `delivers`. A task that delivers none, is held from
done by an `await_merge` binding and has every word criterion met or struck owns each it `cites` that no other open task
delivers, whoever opened it. Any other linked pull request is only a reference.

A move is made for a rule: a condition on the task's stored fields. A policy binds one on a `condition` hook of a lane by
leaving the hook's `fact` out and writing the binding's `condition`. StarPulse makes no move without a rule: `init`
writes those its board draws, and the owner edits them. A changed precedence is a policy write.

A rule gives way to another by testing the other's field as `unset`. A rule that asks the operator tests `open_turn` as
`unset`, since no question is put while a turn runs, and a rule below it tests `any` of `open_turn` set or the asking
rule's field unset. A field whose own move the board refuses now, by its rules for entering Review, a rule on the close
or an unanswered question, reads as unset, so the rule below it moves the task. A save of two rules that could move one
task at once is refused (`overlapping_rules`).

The fields a rule can move a task on, each with the event and the lanes, named by role, that a full board binds it to, in
the precedence above:

| The fields a rule tests | Event and lane |
| --- | --- |
| `finished_merge` | `MERGED` from ready, working, attention, review, waiting |
| `finished_unmerged` | `FINISHED` from ready, working, attention, review, waiting |
| `closed_pulls` | `PR_CLOSED_UNMERGED` from ready, working, review, waiting |
| `requests` has `ask` | `DEFER` from working |
| `unblocked`, `question` | `REASK` from waiting |
| `open_dependencies` | `WAIT_ON_DEPS` from ready; `PARK_ON_TASK` from working; `WAIT_ON_DEPS_LATE` from attention, review |
| `requests` has `wait` | `PARK_ON_CRITERIA` from working, attention, review |
| `stale_owner` | `CLOSE` from ready |
| `board_start_failure` | `WAIT_ON_DEPS` from ready; `PARK_ON_CRITERIA` from working, review |
| `ready_pulls` | `REVIEW` from working, attention |
| `reviewable`, `unblocked` | `DEPS_DONE_REVIEW` from waiting |
| `owed_criteria` | `SEND_BACK` from review |
| `resumed_phase` | `SEND_BACK` from review |
| `unmet_sign_off` | `DEFER` from working; `REASK` from waiting; `DEMOTE` from review |
| `unproven` | `PARK_ON_CRITERIA` from working, attention, review |
| `dispatch_in` | `CLAIM` from ready; `RESUME` from attention |
| `failed_start` | `START_FAILED` from ready, working, review |
| `lost_again` | `NO_PROGRESS` from working |
| `moot_question` | `RESUME` from attention |
| no `question`, `dependency_finished`, `unblocked` | `RESUME` from attention |
| `unused_answer` | `RESUME` from attention |
| `unblocked` | `DEPS_DONE` from waiting |
| `heard_waits` | `CRITERIA_MET` from waiting |
| `past_deadline` | `OVERDUE` from waiting |

`failing_pulls`, `draft_pulls` and `conflicting_pulls` can move a task too. The pending requests `archive`, `close`,
`freeze`, `unfreeze` and `move` are carried out before the other rules, and only where a policy binds them.
StarPulse works out a field of the table as it judges a rule and stores it on the task's `actorMemory.fields`; any other
field is the task's own, under the name a writer writes it by. A rule tests no subject but the task.

A policy's `await_merge` binding holds the tasks its condition holds for from done until their work merges (its hook is
the transition of `board` into its done state, and its condition tests the task's own fields but `status`). A held task's
work is each pull request it delivers, else each it cites that no other open task delivers. The actor closes it only once
every one of them has merged into the default branch since the task last opened: one open, closed unmerged, merged into
another branch or with no read merge keeps it, and so does having none when its criteria or final summary would close it.
A reasoned close, and the close of a `stale_owner` task, wait only while such a pull request is unmerged, so a task with
none closes that way. The operator's own move to done is not held. A task with nothing to deliver is excused by leaving
it out of the condition, by a label for one. Where the hold alone keeps a task from done, the actor says what is missing
in a `Held from Done:` comment that ends with the binding's name, so name the binding for what to do.

The fields:

- `finished_unmerged`: the task is finished, no pull request that proves its work merged and no merge hold keeps it. A task is finished when every
  acceptance criterion is met or struck, whatever it delivers; a task with no criteria, when its final summary is
  recorded. A task no criterion proves (none, or all struck) needs a summary newer than the one it closed on before a
  reopen. It does not hold while the holder is mid-turn, has background work running or is delivering, and holds again
  when that ends; in Needs attention it does not hold while the task's ask waits for its live holder. A board rule that
  refuses Done over an open pull request leaves the task in its lane with no fault.
- `finished_merge`: the task is finished and a pull request that proves its work merged (with a merge time: a record
  that says merged on an event's word settles at the next read of GitHub). The edit's comment names the merge commit.
  It moves the task to Review, and from Review to Done. A held task is finished for it only once all its work merged,
  and needs no final summary when it has no criteria.
- `unmet_sign_off`: every word criterion is met or struck, a sign-off is open, no own pull request is open and none of
  the open proofs is the pull request's. The task asks the operator for the sign-off. In the working lane the holder's
  turn has ended since the task entered it.
- `unproven`: the same, with no sign-off open and an event criterion open: the task waits in Waiting for it.
- A park the task actor makes by itself stores a `stuck` mark, not an `ask`: the ask the operator reads and `lifted_by`,
  what lifts it with no answer (`pull_request` a ready pull request, `wait` a wait or a finished task, `sign_off` the sign-off given, `work` the holder at
  work). Reads show the mark's ask as `ask`, so the card is the same; an agent's `ask` in the same words stays a question.
  A mark `wait` lifts is on a holder that made no progress: its holder withdraws it, as it does its own ask. Only the
  operator answers any other.
- `closed_pulls`: every pull request that proves the task's work is closed and none merged, and the task is not
  finished. It moves the task to Needs attention, asking whether to redeliver or archive it.
  A task whose operator has recorded a typed answer to an ask is not parked on that ask again (`past_deadline`, `failing_pulls`,
  `closed_pulls`); a different question parks it.
  Outside Review it does not hold when each of the task's own closed pull requests was superseded: a dependency, or a
  task citing that pull request, delivered a later one in the same repository that is on `main`.
- `ready_pulls`: the task cites a pull request and any cited one is merged (with a merge time) or open and not a draft.
  After a `pushback` Start Criterion with `needsCommit`, an open one counts only with a head pushed since.
  A delivery run not yet finished (`DELIVER_STARTED` with no `DELIVER_FINISHED`, for at most four hours) holds the
  fact, and so does a `COMMITTED` with no later `PUSHED` or green run: green checks can be an older head's.
  In the working lane and Needs attention it also holds while the live holder's turn is open or its last settle waits on
  background work of its own. The end of that work raises it. A phase exit into Review is not sent while the holder
  works.
  The edit's comment names the ready and merged pull requests as the evidence. In the working lane a pull request
  merged before the task's latest entry to that lane (a post-merge send back) is the shipped work and does not hold
  the fact. It moves an In Progress or Needs attention task to Review when the board's rules for entering Review pass.
  A task moved from `review` to its working lane holds, for each pull request it cites, the head it was moved on: an open
  pull request still on that head is the reviewed work, so the fact does not hold for it until a push changes the head
  or the lane changes (the actor remembers it in memory only, so a restart clears it).
- `failing_pulls`: any pull request the task cites as its own delivery is open and its checks verdict is `failed`. The comment names the pull requests, then `Blocker:`, `Options:` and a question, and is also the
  task's `## Needs attention` reason. A state may declare `waits: {failing_pulls: DEMOTE}`.
- `draft_pulls`: any pull request the task cites as its own delivery is open and a draft. A state may declare
  `waits: {draft_pulls: SEND_BACK}` to return its tasks to the working lane, which wakes the holder with its next step.
- `conflicting_pulls`: any pull request the task cites as its own delivery is open and conflicts with its base. The same
  `SEND_BACK` move serves it.
- `unblocked`: every dependency of the task is Done or Archived (or owns a check failure, by `[board.actor] owner_source`, while `repo`'s `main` passes every required check, in any lane), its description declares no Start Criteria, and, under
  `[release] settle = "pin-bump"`, every dependency's pin bump has merged (the rule in Release).
- `reviewable`: `ready_pulls` holds (the task cites a ready or merged pull request) and the task was not parked out of Review or Needs attention. With `unblocked` it returns a Waiting task that
  has a delivery to Review.
- `moot_question`: the task's unanswered ask names `fixes` and every one of those tasks has ended, or names an `alert` and
  that rule's `resolved` event arrived since the task entered Needs attention. It drops the ask with no answer and
  resumes the task.
- `dependency_finished`: a dependency changed lane after the task entered its own, reaching `Done` or not. With `unblocked` and no `question`
  it resumes a Needs attention task, so one parked there on a blocker since Done is not stranded.
- `open_dependencies`: a dependency is not Done, or a task in the attention lane answered `wait` has an unmet event or milestone Start Criterion and has not left the lane with that answer. The move on a criterion drops the listed dependencies, none of which holds the task. On an answered question the move drops the stored ask; an unanswered one holds a task in a lane that outranks the target.
- While a turn is open the actor holds every move it derives into the attention lane, the operator's own apart, and derives the task again when a settle or the session's end closes the turn. A turn a blocking Stop hook never lets end holds nothing: its task parks, once more than five settles in a row each say a hook kept the turn going; a settle that does not say so starts the count again. A task in the attention lane with an unanswered question stays there while its holder works: only the operator's answer or move takes it out. The one exception is the ask of a start that failed: once the holder is at work it needs no answer, so the actor clears it and moves the task to In Progress. Finished work settles it too: once every criterion is met or struck and the holder is not at work, the task closes, or waits on its open proof, from that park with no answer. The turn in which the holder is sent that question is not work: it runs until a settle no hook continued, or the session's end, closes it.
- `unused_answer`: the task's `operator_answer` criterion is met by a recorded answer (`board_answer`; its citation is not checked against any transcript), and its
  comments read. A `wait` answer never holds it. A section the task already left the attention lane with holds it no more, so an operator's drag back
  stays; a new ask or a new answer holds it again. After the move the actor wakes a holder whose session still runs or cannot be read, and asks for a session through the `resume` start for a holder that ended, unless an open incident
  covers the task. A Claude Code holder whose user's last action was to stop it takes no message from a program, so the actor instead ends its process if one runs (a busy one is tried again) and has it resumed with the answer as the user's own prompt. When the starter cannot reopen it, or `[session] fresh_after_s` starts it fresh, the answer is in the new session's first message. An answer still owed when the harness reports that the session started or took a prompt is tried again after the start bound: one its user wrote to takes it in the inbox, and one still stopped, reopened with nothing typed included, is resumed with it. An open `global` incident covering the task holds an answer not yet submitted for the task's next session start. The answered move of an open one is marked quiet too, since that prompt carries the answer. An answer the holder's own session recorded, or one citing it as `<harness>:<session>#<turn>`, wakes nobody while that session's turn is open. When the session settles with the move unheard, the settle resumes it as any idle holder.
- `stale_owner`: the task's `source`, read as `producer:key`, starts with `[board.actor] owner_source`, no open task lists it in `dependencies`, and `repo`'s `main` passes every required check (`MainGreen`: the head commit's required checks roll up to passed; a pass is cached per commit, any other read is retried after 60 seconds, and a failed read reads as not green). A red or pending `main` closes nothing, because the check logs do not say which failure signature `main` still hits. It closes a Ready task, and the closing note names the green commit.
- `heard_waits`: an event the task is parked on arrived (below) and no dependency is open. The move marks every `event` Start Criteria met, the unheard ones too, so no later answered `wait` parks on them.
- `past_deadline`: a Waiting task is past its service level expectation, which the lane's state declares as
  `sle: {grace_days}` (default 2): `grace_days` past the latest `expect_by` its Start Criteria declare (an ISO date or
  timestamp; one with no zone is UTC). A task that declares no date never passes one, however long it waits.
  A task gated only on dependencies is exempt while every open dependency is in the working or review lane. It ranks
  last, so a release wins, and moves the task to the attention lane; the actor sets the task's
  ask to the age, the SLE and the gate, the blocker, the options and the question the operator answers. The gate names the open
  dependencies and Start Criteria, else the pin; a task nothing gates is not parked, as `unblocked`
  releases it. A Waiting task also gets
  a deadline thread: each derivation arms the task's deadline, and the thread derives the task again when it falls, so
  no event has to wake it. A re-park, a new `expect_by` or a dependency's lane change re-arms it. 
A lifecycle machine whose phase state links a skill machine with `exits` (`submachines[].exits`, [Public surface](public-surface.md))
advances too. When the skill machine of the task's current phase reaches a state its link exits on, the actor publishes
the exit's event for that machine to `machine:events` as `starpulse/task-actor`, once per visit to the phase. A skill
machine the current phase does not link advances nothing, so a late final event of an earlier phase's skill cannot move
the task. The machine's `writers` name `starpulse/task-actor` for each such event.
The Board is such a machine, its phase the task's lane: the actor sends only the Board links whose every exit event
the Board's `writers` give to `starpulse/task-actor`, and ignores a skill
placement from before the task entered the lane, so a task sent back and merged again starts its next round clean.

A Waiting task waits on events, never on a polled check. `task park --until <subject>` stores each subject (an alert, deploy,
job or pull request event, `starpulse.<board>.alert.<rule>.<event>`, `starpulse.<board>.deploy.<component>.<event>`,
`starpulse.<board>.pr.<n>.merged` or `starpulse.<board>.pr.<n>.checks.<passed|failing|pending>`) as a
`kind: event` entry of the task's Start Criteria. The actor keeps a `subject -> Waiting tasks` index and fires the state's
`heard_waits` field on the first event, of any of the task's subjects, that the bridge publishes for a machine event.
When a task enters Waiting, the actor reads each subject's latest event from the log (`latest`) and counts the subject
heard only when that event was recorded at or after the park, so an event that raced the park releases at once and one
from before it never does; an entry that sets `accept_met: true` accepts an event of any age. A pull request's events
are the exception: the latest read is the pull store's row (`MERGED`, or the head's rollup), a standing state, so a
pull request already merged or green releases the park at once whenever it did. An alert subject's rule
matches the published one whatever its case and punctuation, so a wait spelled `disk-full` is released by the rule
titled `Disk Full`; a uid that differs from its title by more than that names no published rule. With `[board] alert_rules`
set, a park on an alert subject no declared rule publishes is refused and writes nothing, naming the published subject when
one spells alike. The key names a Grafana alerting provisioning file (`groups[].rules[].title`), from beside the config; a
named file that does not exist is refused at load, and unset accepts any rule name. Each park reads the file as it is then:
when `--config` is an absolute path through a link to the current release, moving the link is enough, with no restart. A subject the log cannot answer is
refused at the park, as is one whose alert, deploy component or job has never recorded an event, or whose pull request the pull store does not hold:
it may never release. The first `.firing` of a rule that `alert_rules` declares is accepted, though the rule has recorded no event. A park is also refused on the
merge of the parked task's own pull request, or of one it cites that would be its own once its word criteria are met:
that task belongs in Review. A restart rebuilds the index from the records.

A create naming a `milestone` that is not an open milestone's m-N id, a title included, is refused (409
`unknown_milestone`) and files nothing. A tool call and a program's request are refused alike, since both reach the one route.

It keeps a `pull request -> tasks` and a `task -> dependents` index, built at start and kept current from lane writes. A
change to a pull request in the store, a lane write or a merged pin bump re-derives only the tasks it reaches. The
actor reads a store save as it happens, so a pull request's move does not wait for the pin walk of the projection that
saved it; the tasks held for a pin bump are re-derived after that projection. A start indexes the open
tasks, sends the phase exits they are owed and derives none for being open: each fact the actor waits on (a pull request
saved, a task or dependency written, a policy written, a checks run on main, a subject's event) is an entry on its
durable consumers, so one recorded while the server was down is redelivered and derives the tasks it reaches. A deadline
is armed again from the task, and one that passed while the server was down derives it. With
the actor on, the 30-second pass of Release does not start; the actor settles and releases on the same rules, so
`[release]` still names the settle rule.

The actor polls nothing: it sleeps until a task's next deadline (a Waiting service level, a claim) or an event. A fact moves a task only through an event its lane watches: a lane
write, a dependency change, a store save, a merged pin bump, or a machine event on a subject a Waiting task waits on (`event_seen`). It flags once, as a task-actor comment `Flagged in Waiting:
<reason>`, a task waiting on a dependency nothing will finish, a task the board does not hold. A flag is not repeated while it is the task's latest flag, across restarts too. A task in
any other lane, Needs attention included, is not read.

A park that names `TASK-X#K` records the criterion the dependent needs as a `task_wait_criteria` row beside the
dependency, naming the criterion by its `id`: the wait follows that criterion through edits, and a read shows it with the
number it has now (`dependencyNeeds`). A removed criterion takes its dependency's waits with it, so the dependency waits
on the whole task again. A dependee's state change or
a criterion it checks re-derives its dependents. Once every criterion a dependent needs of an open dependency is checked,
that dependency counts as met: `unblocked` holds, and the release is one write that drops the dependency and its needs and
comments `Stale dependency TASK-X`. A lint refusal of the release is commented once on the task (a comment-only edit skips
the board's guards, so the comment lands) and the actor retries when the lint record changes.

A policy's `sleep` and `wake` actions put a waiting task's session to sleep and wake it: `sleep` stops each of the task's
sessions once none is working and keeps the workspace, and `wake` reuses or resumes the kept session of a task in Review or
the working lane, after a pending stop. A move into or out of the waiting lane is the `task_change` of `waiting`. The
actor makes no release wake of its own: with no `wake` binding on the release whose condition holds, on `waiting` or the
board move, a released task wakes and starts no session and its release waits for no session room; the event lines held
for it wait for its next wake, or go with a newer one. Where `wake` bindings on the release exist and none takes it, the
task actor's move is also `quiet`, so no session is sent a line for it. A task moved out of the waiting lane is no
`idle_settle` holder to nudge for that move. The end of a session heard while its task waits is no lost session. Nor is the end of the session a
`sleep` stopped, however late it is heard, unless that session started or took a prompt since.

A message the user typed in a session keeps it for 30 minutes: a `sleep`, a `stop`, a `remove_workspace` and the
`teardown` of an ended task wait until then, across a restart too, and a later message starts the 30 minutes
again. A session that asked for its own task's move to the waiting lane after that message is not kept. A `wake`
of a task back at work ends a `sleep` that still waits. Claude Code's transcript says who typed a prompt, read through
the account's adapter, so a session whose machine cannot be read is not kept.
Cursor's transcript does not say, and no transcript is read for an account naming no adapter, so a prompt a session's
prompt hook reports counts as typed when that hook came,
unless it opens with the board's automated notice, or StarPulse put the same text on a command that launched or reopened
the session. Both are kept in the session registry's folder (`sessions_dir`): what builds such a command writes `.sent`,
the server's hook route writes `.typed`, and the task actor's host reads it. A second StarPulse, a worktree or a test run
whose config gives another folder has its own, and one over the same folder shares them, as it does the registrations
there. While a stop waits so, the settled session's `stopsOn` in `GET /api/v1/sessions` says when it is due, and its
stream sends each change of it; an ended task's session is listed until then.

A `wake` gives a Review or working-lane task its session from the starter, which reuses the live one or
starts one on the task's profile. For the working lane, a start's return does not prove a session
started: when `[session] attach_s` (300 s, the start bound) passes with no `SESSION_STARTED` and no session at work, the actor resumes the task again, whatever work is left (a start that fails because the board did
not answer, timed out, is still starting or did not record the claim is answered the same way; any other failure is a failed start, below). A session ending its turn asks `POST /v1/hooks/turn-end`: when its task In Progress has no park, operator ask, delivery or
background work of that session, the stop is refused once at the task's progress (a phase or submachine event, a new pull request head, or a criterion resolved), and a second such stop moves the task to Needs attention with its session kept. A stop whose settle will close the task (every criterion checked, a final summary, no delivery ever started, no operator ask) is not refused. A run a policy is still to start is awaited too: a `run_command` action on a move of a machine, or on a task's release from waiting, may name in `starts` the machine whose run its command starts. From the newest such moment of the task's visit whose condition holds until that machine's next step, the stop is not refused, unless the command failed. A start is awaited for `[session] attach_s` at most, so one that never comes holds no later stop. The actor sends no reminder at a turn's end; its silence check still nudges a holder it has not heard from for `[session] silence_s` (600 seconds), for a turn that died without stopping. A wait on a pull request's checks holds off that nudge, and counts as something awaited at a turn's end, only for the hour its result events have to arrive, counted from when the server first saw the pending head. A session that sends nothing for 20 minutes (or `silence_s`, when longer) after its nudge, or after the wake that carries the operator's answer, with no wait holding, has its task moved to Needs attention with its session kept (a session stopped on a usage limit waits in place); the reason says how long it has been idle and what it was last waiting on. The phase limit (`phase_s`) is the last resort for what neither rule catches.
A settle (the harness machine's `SESSION_SETTLED`, from the session's Stop hook, which carries the turn's `background_tasks`) is judged by the actor: a settle that lists a running background task,
whose holder's transcript shows a command moved to the background and not yet exited (a settle's list may be lost, or
never sent), or that leaves a delivery or lens running is a wait, and the next settle decides. An idle holder is woken in place only when the event it awaited has ended, or an answer or a move brought its task back: the wake carries the time and its next step (the recorded Review refusal, else its open phase
and state, then each open criterion; the time keeps a step that is due again from reading as words the session already received). Only a dispatched session that never
starts gets one `resume` restart, once Sessions has room for it, before it is a failed start. A wake that finds no live session resumes the holder instead; a resume the
starter refuses is a failed start at once. A Needs attention task with no live session, whether its holder ended, it entered the lane with none or the actor found it so at start, is resumed with `quiet=1`, which
asks for a session with nothing to read, and the lane and question stay. The built-in starter reopens the ended conversation with no prompt; a task with no conversation it can reopen, as one that never had a session, gets a new session with no prompt and no held line. The one thing a parked session is then sent is its open question, posted to the running session's inbox once per stay in the lane for the agent to write in its chat: a question the board itself raised, and, to a session newly started for the task, one anybody raised. A session that takes no message is sent none. Events held for it while its task was parked are sent once the task leaves the lane, whether by an answer or by the operator's own move. It is resumed this way once until a turn settles in it; a holder that ends before that stays ended, the task says so in a comment, and a host boot gives the resume back. A holder that settled while the task actor was down is treated as settling when the actor has indexed its tasks,
unless a later harness event for the task shows it started again.
On a board that declares a `phase_machine`, two parks bound a phase whatever its holder does. A task still In Progress, unfrozen and with no park of its holder's own in flight, whose phase machine
has had no phase-final event (a move to another state; a wake's self-loop is none) for `[session] phase_s` (6 hours), not counting time it was frozen, since that move or the start of its working visit moves to Needs attention naming the phase and
when it began. A holder resumed `phase_resumes` times (3) in one phase with no phase-final event moves the task to Needs attention on its next loss, however much submachine progress each session made; a
resume after a host boot does not count.
Before a move into Review the actor has the board judge it, by the rules the policy holds. While a rule does not pass,
no move is attempted and the task keeps its lane: the live holder of an In Progress task is told what is missing, once per
missing item and pull request head (a comment on the task, its saved reason and the `in-progress` machine event
`REVIEW_REFUSED`, with the reason and, with an own pull request, its `head` in its data, so `task.<id>.review_refused` on
the NATS bridge), and with no live session the task moves to Needs attention with the reason. A move the board refuses
anyway is a fault (below) and no other lane is tried (the move's other effects
run only after a move lands). A move from Review back to the working lane runs the board's `returned` command the same way, so a board can wake the session that delivered a pull request that turned draft or conflicting. A move to an archived lane runs the board's `archived` command once the same way, so a board can close the pull requests the archived task leaves open. A move to Done runs the board's `closed` command once the same way, so a board can file what follows the close, such as a
check that waits on time after the merge. A command that exits nonzero is logged; the move stands.

A start a task needed and could not have is kept as a failed actor history entry of no policy, whose `reason` says why, and the
actor parks no task for it: a policy's rule on the entry's `failed_action` moves the task and words the reason and the
question (see [Policies](endpoints/policies.md)), and with no rule the entry is all there is. The kinds are `start_fault`
(a start the scheduler could not make), `release_fault` (a task that left Waiting with no session started),
`resume_fault` (a session no session can resume), `dispatch_fault` (a dispatch that never started) and `restart_fault`
(a restart that did not resume).

A task the board itself strands for a session that keeps ending after its one resume, or a holder's nudge that fails,
goes to Needs attention with the failure as its reason. The actor files no task and carries on with the others. The ask of a park for no progress, a refused stop repeated, a holder silent after its one nudge, a session that keeps ending after its one resume or a phase past `phase_s`, gives way to a wait: an unfinished dependency, a requested wait on an event or an incident join moves the task to Waiting and drops the ask, and a task whose criteria now close it with no pull request moves to Done and drops it too, while an ask a session or the operator raised keeps waiting for its answer. A session's end is no second loss when it is the stop of a restart: each restart route keeps a checkpoint for the task before it stops the holder, and withdraws it when the stop fails. The `Restart checkpoint` comment is the resumed session's handover and no program reads it, so a later comment changes nothing. From the kept checkpoint until the resumed session starts, the actor starts no session of its own for the task, a policy's `launch` included, and a start that fails is no failed run; a checkpoint whose stop is never heard holds a resume only for the 300-second start bound. Neither is one that fails while the task's holder runs and is at work. The ask of a task parked for a session that could not start, a failed restart included, is cleared, and the task returns to the working lane, as soon as its holder reports work (a prompt or a tool use; a dispatch alone is none); a task parked from Review then goes back by the Review rules, once its holder stops. A dispatch whose session reports no start within the 300-second start bound is restarted once, then a failed start; a session that sent an OTel record since the dispatch is at work, as one that claims its task mid-turn reports no start, and gets neither. A resume or restart the board or the terminal did not answer (`did not
answer`, `timed out`) strands nothing: it runs again once the 300-second start bound has passed, unless a session started
meanwhile. Neither does one refused because an earlier start is under way: its terminal's name is live, or the systemd
unit that makes its workspace still runs. A resume of a task whose bound session runs opens no second one: the built-in
starter sends that session the resume's lines, or the `wake` rule's words when there are none and its turn has
ended. A quiet resume sends no words. The starter refuses the resume while a different running session holds the
task. A bound session stopped on its account's usage limit is replaced: once
another account has room, its terminal is closed and the new session opens under the task's name, or under `PAUSE` once
its own account's usage resets, when its conversation is reopened. This covers a task in
progress, in review, or needing attention with an answer that keeps it there. The stop of any other task, or of a frozen
one, starts nothing and is kept: an answer, a wake or a start of that task replaces the session then, and sends the
stopped one no line. What a wake said goes to the new session, a frozen task's once it is unfrozen. Where no session can
start, a task in progress is parked with the reason and any other is told it in a comment, and the stop stays for the
next wake or start. A stopped session's cut-off turn is not mid-turn, so no move or restart waits for it to end.

A write the board refuses is logged and counted, and is not retried until the task's facts change or a policy is
written; a restart alone retries no refused move. A refused Board phase exit is not marked sent, so the next start sends
it again. Checking the last
criterion of a task is such a change, so a Done move a guard refused for an unchecked one is tried again. The actor also keeps the comment's text of a refusal, hold or flag
on the task as its saved reason: `refused` in its memory, with `hold` set beside it for a hold or flag.
The restart handover and the idle nudge read a refusal from it, not from the comments. A refusal clears when the move lands, the task changes lane or its
record is repaired, a hold or flag on the first pass that finds none. A refused move is a fault, as those below.
A step that raises (a fact read, a comment read), a move with no route or into a closed
lane, and a write the board refuses (a locked database is not a fault)
are faults. Each is kept as a failed actor history entry of kind `actor_fault`, naming no policy, with `<step>: <error>` as its
`reason`, and the log line at ERROR names the task, step and error. The actor moves no task for one: a rule on
`failed_action` `actor_fault` does, by posting the `ACTOR_FAULT` event with the reason it words. With no such rule, or
where its move is refused or the lane has no such edge, the task keeps its lane. A rule that writes a reason opening
`Task actor fault:` draws the `actor error` chip on the card, and a task already in Needs attention gets the reason as a
comment. A fault is kept once per lane and error and never retried on a clock or health event. One whose run the store refuses is not yet kept: the next identical trigger writes it again, and a failed start at the next change to the failed starts or a restart. Any other failure the actor keeps, such as a refused park or a stalled phase, is written only once. A failed board write of it
is logged and counted in `starpulse_task_actor_refusals_total`. The task page lists those runs in the `task-actor` fold under Activity. The `/metrics` of the process running the task actor carries:

- `starpulse_task_actor_refusals_total{reason}`: refused writes, one series per guard rule that refused, keyed by the
  rule's `key` (a slug of its reason), and `other` for a refusal no rule made (a hook, a store error).
- `starpulse_task_actor_latency_seconds`: a histogram of the seconds from the fact being observed to the write landing.
- `starpulse_task_actor_projection_seconds`: a histogram of the seconds each projection of the pull request store ran,
  the pin walk included.
- `starpulse_task_actor_handoff_seconds`: a histogram of the seconds from a store save to the actor reading it. The
  bounds run to 600 s, so a handoff or projection past the 10 s bound shows.
- `starpulse_task_actor_lock_hold_seconds{holder}`: a histogram of the seconds each caller held the actor's lock per
  outermost take, `holder` naming the function that took it (`_read_pulls_of` reads a saved pull request from the fact stream,
  `pulls_changed` is the pass after a projection).
- `starpulse_task_actor_lock_blocked_seconds_total{waiter,holder}`: the seconds each caller waited for the lock, counted
  against the holder seen as the wait began, so a wait spanning several holds names the first.
- `starpulse_task_park_release_seconds`: a histogram of the seconds from the first event a Waiting task was released on
  to the write that released it. The actor logs each event subject with the Waiting tasks it matched, and each release.
- `starpulse_task_merge_move_seconds`: a histogram of the seconds from a pull request's merge time to the actor's write
  that moved a task citing it. A close out of Needs attention on a merge older than the task's entry there, and a
  reopened task closed again on a merge older than its last entry to the working lane, are not observed: the first
  waited on the operator, the second's merge is no new delivery. A save derives the tasks citing a merged pull request
  first.
- `starpulse_task_receipt_done_seconds`: a histogram of the seconds from a consumer taking a merge webhook (`pull_request`
  `closed`, or a push holding GitHub's merge commit) to the actor's write that moved its task, whichever of the pull
  store follower, a projection or the webhook hand-off landed it. The receipt is kept in the worker's memory, so a
  merge whose webhook came before a restart is not observed, nor is a move `starpulse_task_merge_move_seconds` leaves
  out, one the board had refused (it waited on a repair), a merge that found its holder still at work (it waited on that turn
  or delivery run to end), or a reopened task moved again on the same merge. The pulls consumer claims such a delivery ahead of every older pending one, and hands it to the actor as soon as
  the pull store holds it, before the refresh read; the actor's write holds only that task's recording lock, so no
  other task's board write delays it.
- `starpulse_task_actor_pin_held`: a gauge of Waiting tasks whose dependencies are done but wait for a pin bump to
  merge (`PinGate.waiting_on`); one that stays above 0 is a pin that never merges. Each such hold comments the pull request
  and pin it waits on once. Only a cited pull request that can be the dependency's own delivery counts: one whose
  branch or title names another task is a reference.
- `starpulse_task_actor_recovery_finished`: 0 until the start has indexed the open tasks and sent the phase exits they
  were owed, then 1.
- `starpulse_task_actor_merged_review_waiting`: a gauge of Review tasks whose cited pull request merged, whether or not the
  actor has tried or been refused a move for them; compare with the moves landed, the `starpulse_task_actor_latency_seconds_count`
  rate. The actor reads its lock-held series (this one and `pin_held`) with a 2 s timed acquire and
  omits them when it cannot, so a stuck turn never blocks the scrape; the recovery gauge needs no lock.
- `starpulse_task_actor_idle_holders`, `starpulse_task_actor_idle_holder_since_timestamp_seconds` and
  `starpulse_task_actor_ready_tasks`: the In Progress tasks whose session reads settled (the harness machine not
  `active`) with no event to wait on (no open pull request whose checks verdict is not settled (pending, or failed with a required check still running), no awaited machine placement), when the
  oldest settled (epoch seconds, 0 when none), and the Ready tasks. The actor rewrites them after each of its turns, so
  a resume that wakes the session clears them; the holder's age is `time()` minus the timestamp, which keeps growing
  while nothing changes. A holder's repeated stop with nothing declared parks the task.
- `starpulse_task_actor_hook_since_timestamp_seconds`: when the oldest call still queued or running on the actor's hook
  queue (such as a holder nudge or pin, or a release or send-back wake) was queued; 0 when none. The `starpulse-hook-queue-wait` rule notifies when that is over 600
  seconds ago for 5 minutes.

A hold or flag comment lists the first three reasons and a count of the rest, and is clipped to 4000 characters
(`COMMENT_CAP`), so a failed probe of hundreds of references does not write a 26 KB comment.

Each move the actor writes names `starpulse/task-actor` on its `board:lanes` entry: the Delivery worker records the lane
change when it writes it, in the history and the log in one transaction, and the file scan that places the change
later finds the lane recorded. The same holds for every write `serve` makes on the native board, under the request's
actor. A change no such write recorded (a file edited by hand, a write that does not say the lane it
set) is recorded at its placement as `external`.

## History writes

The process that appends a `machine:events` entry writes its history rows in the same transaction, so the history never
trails the log. The history write has its own savepoint: one that fails is logged
(`EventLog: what follows machine:events was not written`) and rolled back, and the event stays in the log. Nothing
writes that row later.

## Reload

A `serve` that a `starpulse reload` re-executes writes its result first and re-executes after. A caller that has timed out and
left does not cancel the re-execution: the supervisor has halted and ended its non-socket children by then, so skipping the
re-execution would leave `contexts` stopped.

## Cold done tasks

A task is hot for 24 h after it enters `done`, then cold: the board feed holds only its `id`, `state` and
`entered` time, and the page's snapshot omits it. A hot task keeps its record in `flows`; a lane change out of `done`
(a reopen) reloads the cold task from its board file onto its new lane within that one change, and cooling itself
publishes nothing, so a page keeps a card until it reloads. The page's snapshot is slim:

- `flows` carries open and hot done tasks, each without `description` and `criteria` (read them from
  the Detail) except an In Progress task, which keeps both live; an active task keeps its `moves` inline; a Done task is a slim dot (`id`, `title`, `state`, `model`, `labels`, `milestone`, `created`, `entered`), here and in
  the `task` delta that moves it, for the Star Map's black hole and the counts (`done_dot` in `board/model/feed/views.py`);
- every other flow names its states and events once in `names`, and each task's `trail` is points `[state, event, dt]`
  indexing it (a sourced machine's step adds its `id` as a fourth member): `dt` is the whole milliseconds since the step
  before, the epoch for the first. A `move` delta carries `names` for its own agent's trail, which the page interns into
  the flow's. A step's `data` is not sent (`_interned` in `views/model/encoding.py`);
- `archived_today` counts the Archived lane's tasks (never a Done one, which is not archived) archived since the board's midnight (`[board] timezone`) by
  `archived_on`, the time of a task's last `Archived` event
  (one range of `ix_tasks_archived_on`, `archived_since`), never `updated_on`, which any later write
  to an archived task moves; an archived
  `task` delta carries the new number;
- `settled` keeps the tasks created or settled in the last 24 h, and `milestone_done` (`{milestone: count}`)
  counts every Done task by milestone;
- the page reads `/api/v1/jobs`, `/api/v1/tasks` and the routes above, the CLI their `/api/v1` forms, and a verb that needs a
  task's description or criteria reads the Detail.

`GET /api/v1/tasks?archived=true` pages the archived tasks
newest first from one range of `ix_tasks_archived_on`, and a `completedOn >=` filter keeps those completed at or after an instant. Task search by meaning is the service's at `task_search_url` (`POST /tasks/search`), not the task list's. A Done task is dated by its `entered` and `created`, never `updated_on`. A cold task has no
`moves`, so moving it is a 409; `task show` and the held stream read it whole through its record.

## Machine rows

The machines entered from an open machine (the In Progress one at the top) are its rows, newest activity first: a row is
as recent as the newest task of the machine and every machine nested below it, ties break by name, and a machine with no
task comes last. The snapshot's `flows` carries every machine and its ties, so the page draws every row from it and
pages nothing. A machine's **ties** are declared (a `submachines` link on another machine's state) or a DAG launch; a
machine is nested only where a file declares it, and one that nothing declares has no Star Map screen. Each machine
file declares its `type` and `parents`, and the loader refuses a file whose `parents` differ from the machines whose
`submachines` name it. `GET /api/v1/machines` and `GET /api/v1/machines/{name}` show that config.

The page scrolls the rows under the fixed top by the wheel, Page Up and Page Down, the arrow keys, Home and End and a
draggable thumb, with `↑ back to newest` once scrolled; the rows are drawn only while in view. The 24 h strip under the rows draws a tick per
entry, coloured by the state it was entered from (amber for a workflow launch), shades the rows in view as one
stretch, and a click on a tick scrolls to its row. A click on a state of the top scrolls to the first machine it
opens and picks it out; Escape steps back from the card, then the picked row, then the scroll to newest. A click on a task pins it and narrows the rows and the strip to
the machines it holds a session in (`N machines holding <task>`); closing its card restores every row.

## First install

The [quick start](../README.md#quick-start) runs this in the image, as
`docker compose run --rm starpulse starpulse init`.

`starpulse init [--dir DIR] [--harness claude-code|cursor] [--workspace none|harness|commands] [--account NAME ...]`
scaffolds a first install: `starpulse.toml` (`harness`, a `[workspace]` table, a native `[board]` with a
`[board.actor]` table, a `[scheduler]` table, an `[[accounts]]` table per account) and the `agent` adapter's row, whose
password it reads from `STARPULSE_TOKEN`, and `board.yaml`
(the lanes Backlog, In Progress, Needs attention, Review and Done; a created Task waits in Backlog, which
`POST /api/v1/tasks/{id}:start` takes a session from, and the task actor pins it). The policy it applies moves a task to
Needs attention when a session could not be started or the task actor faulted; `RESUME` takes it back to In Progress,
and is refused, as is an agent's archive of the Task, while its question to the operator is
unanswered. The operator alone can still take it back, with `OPERATOR_MOVE`, which the task actor carries out, or archive
it, with `DELETE`. It never writes a token.

The harness defaults to the first account's, else the first on `PATH` of `claude` (`claude-code`) and `cursor-agent`
(`cursor`), else `claude-code`. With no account that names a multiplexer, `init` says on stderr that StarPulse starts no
session, and still finishes. `--workspace commands` writes
`.starpulse/workspace.sh`, whose `make` adds a git worktree beside the project on branch `task/<id>`, started from
`origin`'s branch of that name (the last fetched one if `origin` is unreachable) when the project has no local one, else
from `HEAD`, and whose `remove` keeps one holding uncommitted work or a submodule commit no remote has. The first run
writes nothing, saying why on stderr and exiting 1, when a file it writes or the store exists.

At a terminal `init` asks for each account until a name is left empty. Each question is also a flag, and a flag that
names none is refused. `--account NAME` opens an account and the flags after it describe it; the fields are those of
[`[[accounts]]`](#accounts).

| Flag | Account field | Asked of |
| --- | --- | --- |
| `--account` | `name` | every account |
| `--account-harness` | `harness` | every account |
| `--multiplexer` | `adapter` | every account |
| `--socket-path` | `socket_path` | `herdr` |
| `--ssh-host`, `--ssh-user`, `--ssh-port`, `--ssh-key` | `ssh_host`, `ssh_user`, `ssh_port`, `ssh_key` | `ssh` |
| `--project-dir` | `project_dir` | `ssh` |
| `--starpulse-url`, `--usage-meter`, `--session-limit` | `starpulse_url`, `usage_meter`, `session_limit` | every account |

A Claude Code account's `env` also gets the variables that export its sessions' telemetry. Without an account StarPulse
starts no session, and `init` prints the table that adds one.

It is safe to run again: a run with the same answers, or none, changes no file, and one with another answer is refused,
naming it. To change an account, edit its table. Every run then prints, from what the install holds:

- For a `herdr` account, the compose file's `volumes:` line that shares herdr's socket.
- For an `ssh` account, the public key line for that machine's `~/.ssh/authorized_keys`, and the `ssh` command that
  accepts the machine's host key where StarPulse runs.
- For a Claude Code account, the one line a session you open yourself takes: an alias of `claude` carrying the hooks,
  the tool server and the telemetry. `init` writes no Claude Code settings file. An `ssh` account with no
  `starpulse_url` gets no line, since no fixed address of StarPulse works from its machine; `init` says to set it.

For a Cursor account that names a multiplexer, each run adds StarPulse's hooks to `~/.cursor/hooks.json` and the
`starpulse` tool server to `~/.cursor/mcp.json` on the account's machine, and prints the diff. The hooks name the
session on a `board_take` call, and post each prompt, each tool call as it starts and ends, each turn end and the
session's exit: Cursor exports no telemetry, so those posts are all StarPulse hears of a session, and one that posts
none is taken as never started. A turn that ends while a helper the session started in the background still runs reads as
working, and the lines waiting for the session stay until the helper ends. The helper is judged from its transcript, on
the machine of the session's account; one on a machine that cannot be read counts as running, and with no account that
names an adapter it counts as ended.
A shell command left in the background is not seen.
Cursor runs no hook for a killed session or a closed terminal, so the bridge ends a
session it opened when its terminal does, as it ends a Claude Code one; over SSH, which tells of no end, it finds out at
the next event. A wake that closes and reopens a session's terminal is no end. A missing key is added, a list gains the entries it lacks, and neither file is written when one holds
another value or is not JSON. On an SSH
account with no `starpulse_url`, both files name the `STARPULSE_URL` of the session reading them: a session StarPulse
starts there is given the address of the way back, and one you open yourself needs the variable set.

A run ends by checking each account that names a multiplexer, once StarPulse is running (`docker exec` into the
container, or beside `serve`); before that it says the accounts are not checked, so run `init` again after the start.
For each it reaches the machine, starts a throwaway session in the folder a Task's session starts in, sees it report in,
wakes it through its inbox, waits for its reply and closes it. A Claude Code account's session runs on Haiku, so a pass
does not show the account can use another model. A signed-out account fails before any session is
started; a Cursor account that signs in by a `CURSOR_API_KEY` or `CURSOR_AUTH_TOKEN` variable, or its `_FILE` form, is
not asked for its login, nor is a Grok account that signs in by `XAI_API_KEY`. The check answers no question a session
asks on its screen, so one in a folder Claude Code has not been told to trust fails at `report in`. A Cursor or Grok
account's session reports nothing: its machine asks StarPulse's health at the session's address, the session is closed
(a Grok one once Grok has saved it) and reopened by its id as its wake, and no reply is awaited. A failure names the account and
the step (`reach`, `login`, `start`, `report in`, `wake` or `close`) and `init` exits 1. It also fails two rows whose
harness reports one login and that name no shared `usage_meter`, and an account whose machine has neither `python3` nor
`nc`. It reads no credential: the login is what `claude auth status`, `cursor-agent status` or `grok whoami` says.

It also creates the store and applies the policy it writes to `policies/session-steps.json`, as
`POST /api/v1/policies` would: its `roles` names the ready, waiting, working and review roles, and its rules make the
workspace and launch the session of a start that found room, nudge a settled or silent session, resume a lost one,
stop a waiting task's session once it has settled and wake it when the task returns to work or review, and, once a task
has ended and its sessions have settled, stop them and remove its workspace. They also archive a Backlog, In Progress
or Review task an agent asked to archive, into the board's `archived` State; a State you draw needs its own `ARCHIVE`
move and watch. An operator's move of a task is a request the task actor makes, by the board's `OPERATOR_MOVE` moves and
the rule of the task's lane; an install without them, where such a move answers 202 and is never made, takes the
`OPERATOR_MOVE` of a new install's `board.yaml` and the bindings of its `session-steps` policy, whose `…-move_requested`
rules every other rule of a lane gives way to, since running `init` again changes neither. An agent's ask on an In
Progress task moves it to Needs attention once its turn ends; an install whose `board.yaml` has no `DEFER` move adds
`DEFER: [{from: in_progress, to: needs_attention}]` and the `in_progress-ask_requested` binding of a new install's
`session-steps` policy, since running `init` again changes
neither. A freeze or unfreeze request is carried out by the board's `FREEZE` and `UNFREEZE` moves, which keep the
State, and the rule of the task's lane; an install without them, where the request is recorded and never carried out,
takes both from a new install's `board.yaml` and `session-steps` policy, including the conditions by which the other
rules give way to them. The scaffolded board has no waiting State, so the two waiting rules act once you draw one with
`role: waiting`. A task a session takes moves from Backlog to In Progress; an install whose policy predates that rule
adds the `backlog-dispatch_in` binding of a new install's `session-steps`, since running `init` again leaves its policy
alone. Policy writes refuse two rules that could move one task at once, so a rule you add from a new install's policy
may also need a condition on a rule you already have: copy that policy's conditions with it. The scheduler, which alone starts a task unasked,
is off until it is switched on. It is then the owner's: `PATCH` and `DELETE /api/v1/policies/session-steps`
change or remove it. The store's migrations seed the role, kind and type lists, which are the owner's to apply through the API too.
