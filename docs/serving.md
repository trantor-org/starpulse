# Serve and configure

## Serve

Open <http://localhost:8766>. The first serve creates `.starpulse/board/` in the working directory (beside the config file when `--config`
names one): a `config.yml`
holding the project name (that directory's name, the team its tasks are in), the lanes (To Do, In Progress, Done) and an empty `tasks/` directory, one Markdown file per task. The
Kanban view starts with no tasks: **New task**, at the top right beside the task count, opens a form for its title, description, priority, impact, urgency, labels,
milestone, assignee, dependencies and acceptance criteria (at least one, or **Create** stays off) and adds it to the first column. The `starpulse` verbs, `task create`
among them, are written for an agent to run ([the Agent CLI](cli.md)) and work the same typed by hand; the page and the verbs write the
same board. While a board that can create tasks (the native one) has none, the Star Map says so under the breadcrumb, naming the `board_create` tool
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

A GraphQL query's fields run on a second pool, also `REQUEST_THREADS` wide, so one query that reads many tasks never
leaves the page or `/api/health` without a request worker; fields past that pool wait for a thread rather than being
refused. A list's cards share a field's read, so a `spend` of thousands of tasks reads their Stays in one hop. A query
whose client disconnects is cancelled, answered `499`, and starts no further field thread.

A subscription (`POST /graphql` answered as `text/event-stream`) leaves the request pool for as long as it stays open and is counted
against `STREAM_LIMIT` (256) instead, so a crowd of long-lived subscriptions never takes the worker a short request needs. A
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
snapshot body (`Encoded`) carries its own gzip, level 1, made by the request that encodes it, and is sent as it is. A file
of 64 KB or less is sent uncompressed.

The snapshot is taken and encoded for each request that asks for it (`views.adapters.inbound.snapshots`); no process
holds a Task, an encoded snapshot or its gzip between requests.

A stopping server first tells the feed it is restarting, ends every open stream, waits up to 8 s (`DRAIN_S`) for the
requests it took and closes.

### Worker processes

`serve` is a supervisor over three children, each a `starpulse worker <name>` process: `writer` (the store's writer, below), `api` (the Page API) and `contexts`, the one process that runs every background context as a thread: `pulls` (Delivery), `scheduler`, `runs` with each run adapter a `[[runs]]` instance names (`github-actions`, `systemd`, `temporal`), `signal-folds` (the per-session folds of the harness signals the per-task spend route reads and whose calls and first-request prompts it counts into the session series on `/metrics`), `flow-aggregates` (the done, transition, lane-duration and job-duration series and the no-event gauge, counted from the lane and machine streams and carried on across a worker replacement, whose text the Page API relays), and `board` (the Start Criteria dating). `serve` starts each as a child, restarts it with a growing delay (1 s, doubling to 60 s; a child that ran a minute restarts at once) when it exits, and stops it when `serve` stops on `SIGTERM` or Ctrl-C. The children read the same config and `database_url` and meet `serve` only in the event log. No unit file is needed to run StarPulse, and no setting turns a child off: `starpulse reload` picks the children whose code or config moved. The run adapters a config names do not change the set of children, which only `[bridge] mcp_listen_port` (below) extends.

The `writer` child starts first and is a Rust program, `starpulse-writer`, installed beside the interpreter. It makes the writes of the scheduler, page, harness and adapter settings and judges the rules that refuse them: a worker sends each as a named, typed write over a Unix socket beside the store file (`<store>.writer.sock`, or `/tmp/starpulse-writer-<hash>.sock` when that path is too long to bind), mode 0600, and is answered only after the commit, or with the rule that refused the write, which kept none of it. `serve` binds the socket and keeps it, so a write sent while the writer is replaced waits in the backlog; a second `serve` on the same store leaves it, and its workers' writes go to the first one's writer. An offline command, and any process with no socket to reach, writes the store itself. A caller waits 30 s at most. When the writer ends without answering, a write safe to repeat, as every settings write is, is sent again; when no answer arrives, a request is answered 503 with the code `write_outcome_unknown` and no `Retry-After`, since the write may have been saved. A writer told to stop commits and answers what it has read, tells the callers it has not read to send again, and exits.

The `api` child serves the page and the HTTP API. `serve` binds `--host` and `--port` once (or adopts the socket the service manager passes in), keeps that listening socket for the life of the process and starts `starpulse worker api` with it on the descriptor named by `STARPULSE_LISTEN_FD`. `serve` first builds the page's machines and board from the config and exits 1 with the reason when it cannot, so a bad `starpulse.toml` or `board.yaml` stops `serve` rather than a child that exits at every start; the child serves the page build of the release it runs from (`STARPULSE_STATIC` names another directory, as a test's stub page), so a reload after a merge that rebuilds the page serves the new build. The child reads the Board from the read model the `contexts` child folds and starts no adapter watcher. A reload of the child starts the new one on the same socket, waits until it reports (`STARPULSE_READY_FD`) it is about to serve, or 30 s (`warm`) at most, then stops the old: the old one stops accepting, finishes its in-flight requests (up to 8 s) and exits, so a connection made meanwhile queues in the backlog and none is refused. The child serves the snapshot the Board writer stored and builds none, so a connection that queued across a restart or a reload is answered from the store, never by a build in its request (a 503 with `Retry-After: 1` before the writer has stored one); an agent client (`starpulse` verbs) sends a GET once more when the server answered it with an empty reply.

The background contexts share one process so the interpreter, the imports and the database stack are paid for once, not once per context. A context that fails stops its thread alone and is restarted in place; a config-only reload sends the `contexts` child `SIGHUP` and it re-reads the changed context's settings under the same pid, while a change to code any context runs, or to a setting a context cannot take in place, replaces the child.

Every child is a `subprocess` child with its own imports, on every platform, and still dies with `serve`: it holds the read end of a stdin pipe `serve` keeps the write end of. The Page API child inherits `serve`'s listening socket and the `pulls` child the intake receiver's socket.

`starpulse reload` replaces the children whose installed code or Board machine file (`[board] machine`, by content hash) changed, tells the `contexts` child whose only change is a live config block to re-read it, and re-executes `serve` when its own code changed, handing every child whose own closure and config did not change to the new `serve` by pid and stdin pipe, so a deploy restarts only what it changed: a `serve`-only change never ends the `contexts` worker. See [Reloading a running serve](cli.md#reloading-a-running-serve).

With `[bridge] mcp_listen_port` set, `serve` also supervises an `mcp-listen` child, which holds the agent sessions' MCP `subscriptions/listen` streams. A session does not reopen a stream it lost, so `/mcp` requests whose `Mcp-Method` header is `subscriptions/listen` must reach that port through the proxy in front of `serve`; every other request stays with the `api` child. A reload keeps the running child unless its own module, its server packages or its port changed. A new `api` child, once the one it replaces has ended, posts the fingerprint of the served tools to it, and a changed fingerprint sends each stream `notifications/tools/list_changed`. A session that connected while the board could not be read lists `board_incident` alone, and the fingerprint does not change when the board can be read again, so the `api` child posts it twice (a blank one, then the real one) at the first read of the board after such a session, which sends each stream the notification. The bridge then restarts, with `[bridge] restart`, only a stale session that holds no stream told of the change.

`serve` also holds each child to a memory limit, sampled every 5 s. Past the soft limit it replaces the child: the old one is stopped (killed after 10 s if it ignores `SIGTERM`), then the new one starts, so the new one finds the ports and leases the old one held free; the Page API alone starts its replacement beside it, on the shared socket. Past the hard limit it kills the child and starts a new one at once. Each action is logged as a warning naming the context, pid, size and limit. The size is the proportional set size on Linux (`Pss`, which divides each page processes share among the processes that map it) and the resident size on macOS, read with psutil; where there is no reader, as on Windows, `serve` logs one warning and runs the children without limits.

| Child | `soft_mb` | `hard_mb` |
| --- | --- | --- |
| `writer` | 512 | 1024 |
| `api` | 4096 | 8192 |
| `contexts` | 1536 | 3072 |

`[worker_memory.writer]`, `[worker_memory.api]` and `[worker_memory.contexts]` override either key for a child (whole megabytes, 1 or more; `soft_mb` below `hard_mb`). An unknown child, an unknown key or a soft limit not below the hard one is refused at load by name, and so is a per-context key from before the contexts shared a process (`[worker_memory.pulls]`, `[worker_memory.scheduler]`, `[worker_memory.temporal]` and the rest): the message names `[worker_memory.contexts]` as the replacement. The `api` child holds the telemetry window and the read model, so its limit is set above the peak the deployment measures.

`GET /api/health` is the api child's readiness: each context stamps its start in the `ready:<boot>` worker state of the
boot token `serve` handed it (`STARPULSE_BOOT`), so a stamp left by an earlier boot, or copied with a store, never counts,
and a second `serve` on the same store never replaces the live boot's stamps. `starpulse rehearse` reads it (see the CLI
document).

A start publishes when that readiness first holds, so a deploy waits on an event instead of polling. `serve` notes the
wall-clock time of its start, or of the `starpulse reload` that replaced its children, in `STARPULSE_RESTARTED`, which a
re-exec that adopts the reload's children keeps. The api child publishes `starpulse.<board>.serve.ready`
(`{restarted, ready}`) once its readiness report first reads ready, checking it every half second until then. That report
counts only the contexts this restart started (each stamp holds `STARPULSE_RESTARTED`): a reload keeps the boot token, so
`/api/health` stays ready on the replaced contexts' stamps while the event waits for the replacements. And
`serve` publishes `starpulse.<board>.serve.crashed` (`{restarted, at, worker, code}`) when a worker exits non-zero soon
after it started. Both go straight to the bridge's NATS server, so the board stream keeps them without the bridge
context, and a publish the NATS child is not yet up for is tried once a second for a minute. A rehearsal publishes
neither. Each also carries `unit`, the systemd invocation `serve` runs under (`INVOCATION_ID`), so
`starpulse.runtime.serve_events.await_event`, which reads the first of a start at or after a given time, kept or still to
come, can take only the live unit's events and pass over another `serve` publishing on the same server and board.

### The NATS server

`serve` always supervises the writer, the Page API and the contexts worker and one more
child, `nats`, beside them (`starpulse/runtime/nats_server.py`), and `worker_memory` does not limit it. It
fetches the pinned `nats-server` release for the platform (Linux and macOS `.tar.gz`, Windows `.zip`), checks the archive
against the SHA-256 pinned beside the version in `nats_server.py`, and keeps the binary in the
user cache (`$XDG_CACHE_HOME/starpulse`, `~/Library/Caches/starpulse`, `%LOCALAPPDATA%\starpulse`) beside the digest it was
verified as. It runs on `127.0.0.1:<port>` only, with JetStream on and its store in `store_dir`; the supervisor restarts
it on exit, and it stops with `serve`. A download that fails its checksum, or a cached binary that no longer matches its
digest, starts no server: the child exits naming the two digests and is retried with backoff. NATS is required: the first
start needs network access to GitHub for the download, and a first start that cannot fetch, verify or start the server
(a port another server holds) refuses the config, and `serve` exits 1 with `serve: NATS is required and its server did
not start`, the child's reason above it. A change to `[bridge]` restarts `serve`.

### The bridge

The `contexts` child also runs the bridge (`starpulse/bridge/`), which publishes the event
log to the NATS server above. It reads `board:lanes`, `machine:events` and `runs:pipelines` in log order from its own checkpoint, `bridge:nats`,
which it saves after each entry the server acknowledged; a restart resumes at the first entry not published. A first start
has no checkpoint and starts at the newest entry, so a subscriber is given the latest state and never the history. The
server being down, or its store deleted, only delays an entry: the bridge declares the stream `starpulse-<board>` again
(`starpulse.<board>.>`, file storage, the newest 100 messages per subject) and retries until the entry lands. Delivery is
at least once: each message carries its entry's event id as `Nats-Msg-Id`, which the stream drops a repeat of within its
duplicate window, and a subscriber that must not act twice dedupes on the `event_id` in the body.

A subject is `starpulse.<board>.<entity>.<id>.<event>`, `<board>` being `[bridge] board`:

| Entry | Subject |
| --- | --- |
| `board:lanes` lane move | `starpulse.<board>.task.<task>.moved` |
| `machine:events` naming a pull request | `starpulse.<board>.pr.<number>.<event>` |
| `machine:events` of a task, no pull request | `starpulse.<board>.task.<task>.<event>` |
| `runs:pipelines` pipeline change | `starpulse.<board>.pipeline.<repository>-<number>.changed` |

`<event>` is the machine event lowercased without a leading `PR_` (`PR_MERGED` and `MERGED` are both `merged`;
`CHECKS_FAILED` is `checks_failed`). A pull request number is the event's `data.pr`, else the `/pull/<n>` in the `ci`
machine's event id. A machine event of a run alone, and every other stream, is not published. A character of a token that
NATS reads as structure (`.`, `*`, `>`, a space) becomes `_`. The body is JSON built through the `bridge-messages`
contract (`BridgeMessage`): `event_id`, `stream`, `at` and the entry's `fields` as its stream's record (`LaneEvent`,
`MachineEvent`, `PipelineEvent`). An entry the model refuses is logged at error and not published; it stays in the log.

The same thread keeps one durable consumer per session on the stream (`starpulse/bridge/consumers.py`), named for the
session (`--session`, else `STARPULSE_SESSION`, as a token) and starting from the newest message of each subject. Its filter
subjects are the session's subscription, and the origins of each subject ride in the consumer's metadata, so StarPulse
keeps no table of them. Four things add subjects:

- A move of a task: the session holding it (the task's assignee) gets the `claim` subjects of the `[bridge.subscriptions.<kind>]`
  table named for the task's `kind-*` label, with `{task}` the task id, and the `pr_opened` subjects of each pull
  request the task already cites, so a session claiming after its PR opened still hears its conflict. A session that took subjects from the task and
  no longer holds it, or whose task is done, completed or archived, drops them (a finished task keeps its assignee, so
  the lane decides). The bridge makes the same check for every task of every consumer once at start, so a consumer an
  older release left on a finished task's subjects loses them; a consumer left with none is
  deleted. A session whose process ended keeps its consumer while it holds a task, since the `resume` hook wakes it from it.
- A `PR_OPENED` machine event naming a task and a pull request: the holder gets the kind's `pr_opened` subjects, with
  `{task}` and `{pr}`.
- A session registering its inbox (`register_session`, run by the `session_register` hook at session start, each prompt
  and stop): the bridge adds `incident.global.>` under the `default` origin, so a session started before a board-wide
  incident opens receives it (an incident is published once, and a consumer made afterwards never sees it). The bridge drops it on the
  session's `SESSION_ENDED` machine event, and at its start and each `reconcile` for a session not running, so an ended
  session is never resumed for an incident. A bridge that is off or not answering skips it; the next registration adds it.
- `board_subscribe`, which asks the bridge to add full subjects in one consumer write under the `explicit` origin until `board_unsubscribe
  <subject>`; a task change leaves it alone. A subject written `incident.<topic>.<key>` (or `incident.<topic>.>`) is taken whole, not relative to the board;
  a skill step that starts using a shared thing subscribes to its topic this way (`incident.preview.>` before a preview starts).
  A task's session event (`session_started`, `tool_used`, `session_stopped` and the rest of `session-events`) wakes the session only through a subject that
  names the event; the bridge publishes one only when a subscription names it, so a wildcard such as `task.<id>.>` never sees it (delivery still acks one a wildcard reached with no line).

A task whose kind has no table, or that names no kind, takes `[bridge.subscriptions.default]`; with no `default` table,
or a rule with no subject, it subscribes to nothing. A session left with no subject has no consumer.
A subject in a rule is relative to the board and may not name `starpulse`; `serve` refuses a rule naming a value its
event does not know. `board_subscribe` and `board_unsubscribe` ask the running bridge on
`starpulse-bridge.<board>.subscription`, and the bridge applies the change under the same lock as its own grants, so it
alone writes a session's consumer; with no bridge running they exit unavailable.

#### Incidents

`board_incident` posts a shared fault to its topic through the task actor. A topic names a shared thing tasks use,
declared as `[bridge.topics.<topic>]`; an open of an undeclared topic is refused (exit 1 from the verb, 400
`incident_topic_undeclared` from the API) before any owner is filed.
The tool asks the actor to open the incident (`PUT /api/incidents`, `type` the topic, kept in the event log's
`incidents.requested` state until the actor makes it, so an open asked while the actor is down is made when it returns)
and touches no task itself; the request carries the finder's `failure` (required, the operation and its error line), kept per finder.
The actor holds the owner task: it joins the open one recorded for source
`incident.<topic>.<key>` (each token as `board_subscribe` writes one), else files one, so two finders never make two;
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
parks itself on the owner (`board_park` `until`). A session subscribes to `incident.global.>` always, to the topics
its task kind's `[bridge.subscriptions.<kind>] topics` name while it holds the task, and to a topic it starts using
(`board_subscribe`). The scheduler refuses every Ready task while a `global` incident is open, and admits while an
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
attention task the actor parked itself for a holder idle after its nudge: a join, or any unfinished dependency, moves it
to Waiting and drops that ask. The actor's `covering(task)` read answers the owners of the open `global` incidents, which
hold every task but their owner and the tasks it depends on, whatever its lane. A raw publish to the subject, with no verb, has no owner task.

A fix shipped by hand closes an incident as a delivered one does, once the owner's holder attaches it with a `delivers`
Link: no title or branch pairs a pull request with the owner.

A topic subscribes the sessions to its incidents: the bridge gives every registered session `incident.global.>`, and the
holder of a claimed task each `incident.<topic>.>` its kind's rules name beside the task's own subjects, dropping them
when the task leaves the working lane or finishes, so a session told of one incident is not woken by the next after it
has moved on. The notifier posts one line per incident (known by its subject and owner task, a board-down one for six
hours from the one heard). The line reads `incident.<topic>.<key>: task=<owner task> finder=<session> (<time>): judge
whether it touches your work; if it does, work on to the step that needs it, then board_park until <owner task>`. A
consumer created after an incident was published, and a session of an incident whose owner task is done or archived,
are delivered none.
An incident older than six hours is acked with no line, so a consumer first granted the subject is not woken by every
old key the stream still holds. The publish needs no API, but the line needs the bridge and the session's registration,
so a stopped `serve` delivers nothing and the finder's owner task is the record.

#### Notifying a session

`board_subscribe`, run by a Claude Code session, also registers how to reach it: the inbox socket and token the
harness gave its process (`CLAUDE_CODE_MESSAGING_SOCKET`, `CLAUDE_CODE_MESSAGING_TOKEN`) and its working directory, in an
owner-only file `starpulse-sessions/<session>.json` beside the config. The token never reaches NATS and no command prints
it. The `session_register` hook registers a session's inbox too, at its start, each prompt and stop, so a session that never ran
`board_subscribe` is registered and notified of the subjects it holds (a claim's, an incident's). `board_subscribe` adds
subjects under the `explicit` origin, so a session subscribes explicitly to be woken by a change it holds no claim on; a
session registered with no subject keeps its events on its consumer.

Once a second the bridge lists the consumers with messages waiting and, for each registered session, fetches a batch and
notifies the session's harness (`starpulse/sessions/ports/notify.py`). Claude Code's adapter
(`starpulse/sessions/adapters/outbound/claude_code_notify.py`):

- posts one line per event, `<subject>: <event> <task> <data> (<event id>)` (the first 20 data pairs; every key and value
  loses `<`, `>` and line breaks and is cut at 120 characters, so none can close the envelope), to the session's inbox
  socket, wrapped in the
  `<cross-session-message from-mode="bypass">` envelope that Claude Code accepts from an attested sender in
  `bypassPermissions`. It posts to the socket of the running process the sessions directory
  (`$CLAUDE_CONFIG_DIR/sessions`, else `~/.claude/sessions`) names for the session id, else to the registered one;
- resumes a session whose process has ended, under the same session id, with `[bridge] resume` and one prompt holding
  the newest event of each subject, so ten events on one pull request read as one line. It does not resume the same
  session again for 120 s, until the new process shows in the sessions directory;
- leaves the events unacknowledged when the session did not take them, so the server redelivers them after its ack wait.

Before it notifies, the bridge drops the lane moves `[bridge] quiet_moves` names, by destination lane and writer (the
move's `actor`, or `self` for a move the receiving session wrote, its URL and local ids read as one), and acknowledges a
batch left empty without notifying or resuming anyone. The subjects stay published, so a consumer's newest-per-subject
start still reads the latest move. With no table every move is delivered. A deployment quiets the moves its holders take
no action on (a move it wrote itself, a merge's Done, a green PR's Review) and keeps the ones that take work from a
holder or hand it back, such as an operator's close or a red PR's return to the working lane.

A dependency edit that parks held work reaches its holder another way. When `PATCH /api/tasks/{id}` makes a working-lane
task wait on an unfinished task, and the writer is not the session holding it, the Page API publishes `FEEDBACK` on the
task, telling a running holder to stop work and end its turn. The holder's own park or edit publishes nothing.

A resumed process has a new socket and token: it registers again by running `board_subscribe` for any subject.

### Browser timings

With [`faro_url`](#settings-reference) set, the page loads the Grafana Faro SDK after its Board has drawn and sends the web vitals and its own timings
(`board_drawn`, `view_switch`, `task_modal`, `fly_to`, in ms, as measurements of type `board`) to that collector, every page load. It captures no console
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
| Restarting | amber, pulsing | `restarting · HH:MM MST` | The `health` subscription sent `restarting` before the server exited. |
| Stale | amber, pulsing | `stale · HH:MM MST` | The connection dropped and the page still shows the Board it drew, until the new read replaces it. |
| Retrying | amber, pulsing | `retrying · HH:MM MST` | The stream dropped with no announcement. |
| Offline | red | `offline · HH:MM MST` | The stream has been down for 20 s, from the drop or the announcement. It keeps retrying. |
| New build | green | `updating when idle` | The `health` subscription's `build` is a page build other than the one loaded. |

The dot does not pulse under `prefers-reduced-motion`.

The page reconnects at once after a drop, then waits 250 ms, 500 ms, 1 s, 2 s and 3 s between tries and keeps trying at 3 s.
Each connect replaces the page's Board with a fresh snapshot.

The page keeps nothing between loads. The Kanban reads `GET /api/board`, the `GET /api/tasks` list and its `doneWithinDays=1` part and `GET /api/machines/<name>`,
then `GET /api/milestones?ids=`, `GET /api/machines/<name>/rows?task=` and, for each working task, `GET /api/tasks/<id>/rows`; the Star Map reads the Board, the open list and the `completeTime=` and `archiveTime=` lists of the last day, every machine's record and `GET /api/machines/-/rows`.
A view that draws jobs also reads `GET /api/jobs` (`limit=500`, again with `limit` set to `total` when the server lists more) and builds the job rows and panes itself; that list holds the jobs active or run in the last 24 hours (the Star Map also draws the read's `tied` jobs), and opening one reads `GET /api/jobs/<name>`. Until its Board is read the page follows `GET /api/health`'s event stream ({components, build, restarting, at}), which drives the link dot, the
build check and the clock. It then closes it and follows `GET /api/stream`, which carries the health, each Task change from the list's `position` and, on the Kanban, each session, and follows the `GET /api/jobs` event stream from that read's position. A browser opens six HTTP/1.1 connections to an origin and a
cleartext port speaks HTTP/1.1 to it, so a tab holds one of them, one more once it reads the jobs and one more on the Clusters view, which follows `GET /api/tasks` itself; a port with `tls_cert` negotiates HTTP/2 and has no such limit. A page holds what it drew through a drop, marked `stale` after `GRACE_MS`, until the next read replaces it; a server
still `reading` its board does not replace it. A position the server no longer holds answers `410` and is read again at once.

While the Board is replaying after a start, the feed publishes no delta, so a consumer such as the
scheduler never acts on a delta twice; the Board it reads then is the one the replay built. `FEED_EVENT_RESEND` in the feed
module is the table of kinds a restart resends: only `snapshot`.

The `health` subscription carries what the page needs besides the Board:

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

Every HTTP endpoint `starpulse serve` answers, with its payload and refusals. The OpenAPI 3.1 document of every JSON route, which FastAPI generates from the routes it serves and which holds their schemas, is not tracked: the server builds it on the first read and keeps it, serves it at
`GET /api/openapi` and draws it at `GET /swagger` (Swagger UI from a pinned jsDelivr release, so the page needs internet); the implementation of a pull request row is `PullRequests._row`.

### Version 1

`/api/v1` is served beside the unversioned routes and listed in the same document. It holds `GET /api/v1/board`, `/doctor`, `/health`,
`/harnesses`, `/sessions` and `/scheduler`, `PATCH /api/v1/harnesses`, and `POST /api/v1/tasks/{id}:start` and `:restart`; the
other resources are under `/api` only. It follows
[Google's AIPs](https://google.aip.dev/), with named exceptions. Where it differs from the unversioned route:

- `board` answers `{taskPrefix, roles}`, with no `views`.
- `harnesses` names `runEfforts`, carries an `etag` over its tiers and harnesses, and is changed by `PATCH`.
- `sessions` answers `{sessions, nextPageToken, totalSize, position}`, each session `{session, harness, taskId, state, lastTurnOn}`.
  It takes `pageSize` (default 50, at most 250), `pageToken` and `filter`, and no `task`. A `filter` compares `session`, `harness`,
  `state` or `lastTurnOn` with `=`, `!=`, `<`, `>`, `<=`, `>=` or `:` (contains), and `taskId` (a task's UUID or key) with `=`,
  `!=` or `:` (the same as `=`), joined by `AND` and `OR`, `OR` binding tighter. Sessions of an archived task are read only when the
  filter names it. `stream=true` takes the same filter, and also sends the change that takes a session it sent out of the filter.
- `scheduler` names `sampledOn`.
- A server that is not ready refuses `health` with reason `NOT_READY`, its `components` in the `metadata`.
- `tasks/{id}:start` and `:restart` take the unversioned bodies and answer 202 `{id, key}` (the task's UUID and key) once the task
  actor has been handed the request. `:restart` refuses as `/restart` does, then the actor posts the checkpoint comment, stops the
  session and resumes it; a session that turned busy or did not stop is said on the task, and one that did not resume moves it to
  Needs attention, or is said on the task in a lane that parks no failed start.

A refusal under `/api/v1`, the router's 404 and 405 included, is AIP-193's:
`{error: {code, status, message, details: [{reason, metadata}]}}`. `code` is the HTTP status, `status` its `google.rpc.Code` name,
`reason` the cause (the unversioned `code` in upper case) and `metadata` the cause's other fields, camelCase. The document's
`ErrorDetail.reason` lists every reason. A route under `/api` alone keeps the flat `{code, error}` body.

```text
Every write (POST /api/..., PUT /api/admin, PATCH /api/tasks/{id}) must be `Content-Type: application/json` (else 415) and carry
no `Origin` or this server's own (else 403), so a web page on another site cannot write through the operator's browser.
It listens on --host, 127.0.0.1 by default.
Every handler returns a model, and a refusal is one typed class per cause in `contracts/api/dto/errors.py`, a subclass of
its status's class. Its body is `{code, error}` plus the fields its cause names (`skill`, `noun` and `ref`, `stale` with
`current`). Branch on `code`; `error` is the message for a reader, rendered from the fields. The document answers each
status of more than one cause with a `oneOf` told apart by `code`, and lists each class under its own status, so no schema
stands under two. A cause is raised as `Class(...).refused()`; `errors.refusal(status, body)` builds a site whose cause has
no class yet, coded by its status. Until a site moves to its cause's class it answers
that status code (`not_found`, `unprocessable`, ...), though the document already lists the cause, so a client handles both. A body its request model refuses answers 422 `invalid_body` with `{code, error, detail, model, schema}`, or `unknown_field` with `field`, `accepts` and `client_stale` too for a key the route does not take;
`detail` naming each faulty field with Pydantic's `ctx` (a string for an integer field is one); a request model stays strict, and
an operator ask outside its shape is the same 422; any other refusal a command makes after the parse, such as a `filter` combination or a link URL, stays 400. Each operation declares exactly one
2xx status: 200, 201 for a create, and 202 only for `PUT /api/incidents` and `POST /intake/grafana`, which queue everything they accept.

GET /              the page, built by `pnpm --filter @starpulse/web build` into static/: one view
                   that drills Board → Board state → machine, or Board → workflow. After its first
                   reads it follows streams; the Kanban, on a change of the `GET /api/tasks` stream, reads only a
                   machine it has not read (`GET /api/machines/<name>`) and the counts a moved card changes (`GET /api/milestones?ids=`)
GET /board, /flow/<name>, /runs
                   the same page; it opens the level that draws that graph, then rewrites the address to /
POST /graphql      the reads of `starpulse doctor` and of every client: they ask its
                   `board`, `tasks` and `task` fields, and a verb that needs a task's description or criteria reads the task query's `record`
GET /api/jobs      {position, items, total, workflows, tied, domains, cues, pools, error}; the query is `offset` and `limit` (0 and 50 by default;
                   any other parameter, or a value out of range, is 422). It answers a page of the jobs, the runs workflows with a run in flight or in the last 24 hours, `total` counting them all, each with its latest run and its runner's `startUrl` (empty when the instance sets none) and none of its runs; `workflows` names every workflow, listed or not, with the config's domains and cues, the concurrency pools (`<instance>/<pool>`), and what a runs instance reported, beside the page. `tied` holds `{name, status, finishedAt}` of each unlisted job that the Board's writers or cues name, whatever `offset` and `limit` say; the Star Map draws its Board link from it. `starpulse doctor` reads every listed job, asking again with `limit` set to `total`
                   With `Accept: text/event-stream` and `from=<position>`: a `next` event for each change to the runs after it, a `JobsChange` holding its stream
                   `position`, the `rows` of the jobs it changed (as the model's rows below, whole) and the `pools` and `error` as they are now; a `runs:events` entry the Run History takes is one such change, for the job it names; 422 for no usable `from`, 410 `{error, code: "REREAD"}` when the
                   position is no longer held, and 503 when the runs' changes are unavailable
                   Each job also holds `phase` (`running` for a job with a run in flight, `queued`, `failed`, an aborted job included, `idle`
                   before any run, else `ok`); `note`, the line of the run the job is in, else of its newest failed run, empty when neither has
                   one to tell; `stepStatus`, each step's status in the first run in flight, else as the latest run left it; `step`, the step
                   that run is in; `runStartedAt`; `runCount`, the runs that began in the last 24 hours; and `failureShare`, of those
                   over, the share that failed (null when none is). A stream row's `job` holds the same
GET /api/jobs/<name>  one job, listed or not: the list item with its `active`, `failed` and `closed` runs, `runs`, the runs in flight
                   then the closed ones newest first, each `{key, status, line, url, live, startedAt, endedAt}`, and `p95Seconds`, the
                   95th percentile duration of the runs that began in the last 24 hours and ended; 404 for a name no instance serves
GET /api/views/jobs/model
                   The Jobs View model, which the page no longer reads: `{view, template, position, model}`. `model` holds `rows` (one per job, with its `phase`, run
                   line `note`, `facts` (`schedule`, `runCount`, `failureShare`, `rerun`) and `group` caption (the adapter instance that lists the job) already decided, and the job as the list holds it in `job`), the `panes` (the names of
                   Processing and of Idle in display order), `domainCounts` and the `domains`,
                   `cues`, `pools` and `error` the list carries. The page, which builds the same rows from `GET /api/jobs`, filters and lays them out by
                   its search, its Domain, its width and its own clock, by which a job leaves the list 24 hours after its last run; a closed run's
                   duration it reads from the run's `startedAt` and `endedAt`, and a live run's from that clock
GET /api/board     {taskPrefix, roles}: the prefix of the board's task keys and which State plays which part; the machines
                   are `GET /api/machines`
GET /api/views/kanban/model
                   A built-in View's model (the page draws the Kanban from the list and detail reads instead): `{view, template, position, model}`. `model` holds the columns in lane order, each
                   with its count and milestone stacks of Card fields (the drawn ones alone, an empty one left out) already in display order; the page then applies the
                   `GET /api/tasks` event stream from `position`. 404 for a key that names no built-in view
GET /api/scheduler {position, status}: the scheduler's status (see Scheduler) and the stream position it was read at; 404 on
                   a server that runs no scheduler. With `Accept: text/event-stream` and `from=<position>`: a `next` event
                   for each status published after it; 422 for no usable `from`, and 410 `{error, code: "REREAD"}` when
                   the position is no longer held, on which the client reads the status again
GET /api/sessions  {position, items}: each harness's sessions bound to an open Task, as `{session, harness, task, state,
                   lastTurnAt}`, `task` a `{uuid, key}` and `state` one of `working`, `idle`, `ended` (no process runs it) and
                   `unknown` (its adapter reports none); `?task=` (key or UUID) keeps one Task's, archived too. With
                   `stream=true`: a `next` event holding each session as it stands, then one for each whose state a harness
                   event changes; turns send nothing. It takes no `from`: a reconnect is sent the sessions as they stand. A
                   Cursor session publishes no turn event, so the stream hears it only when its Task's harness machine moves
GET /api/stream    the page's one event stream: `from=<position>` is required and
                   `sessions=true` adds the sessions. Each `next` event holds one of `health` (as `GET /api/health` streams it, on
                   connect and on each change), `task` (the change `GET /api/tasks` streams past `from`) or `session` (as
                   `GET /api/sessions?stream=true` sends it). It replays the changes past `from`, then the sessions, then a ping.
                   422 for no usable query, 410 `{error, code: "REREAD"}` when the position is no longer held, 503 when no
                   stream can be opened now
GET /api/tasks     {items, next, position}: a page of Tasks in the fixed Summary shape (identity, state, Card fields and `rel.pull_requests`; no
                   record or history), in id order, and with `archived=true` newest first. The query names what every row must
                   hold: `ids` and `state` (comma-separated), `label`, `milestone`, `assignee`, `source`, `q` (id, title or label,
                   case aside), `pull` (`owner/name#N`), `archived` and `doneWithinDays`, the Tasks that entered the Done lane
                   within that many days; `completeTime` and `archiveTime` (ISO 8601 with an offset), the Tasks completed or
                   archived at or after it, however long ago the Board stopped drawing them; `limit` (50 by default, at most
                   250) and `cursor`, a page's `next`, walk it. Each row carries `stateTime` (`{seconds, stays}`, the closed stays
                   in its lane), `completeTime`, `archiveTime` and, on each dependency, `done`. `limit=0` answers only `{total}`. Any other parameter is 422. With no `archived` the list, and so its
                   total, holds the open Tasks and the Done ones changed in the last 24 hours, plus archived ones that
                   `ids` or `doneWithinDays` names: an older Done Task is otherwise left out. `position` is the stream position
                   the page was read at; 503 when the Board's changes are unavailable. With `Accept: text/event-stream` and
                   `from=<position>`: a `next` event holding `{position, id, event, card}` for each later change to a Task the
                   filters keep. `event` is the machine event that moved it (`{task, machine, event, from, to, at}`), and then
                   `card` is null; else `card` is the Task's Summary as it stands, a Board lane move included, and null when the
                   Task left the list (archived). `from` a change's `position` resumes after it. `limit` and `cursor` are not
                   read. A Task an edit takes out of a filter is sent nothing, so a filtered reader keeps its old card until it
                   reads again; an archived one is sent to every stream whose filters other than `state` and `pull` held it. 422 for no usable
                   `from`; 410 `{error, code: "REREAD"}` when the position is no longer held
GET /api/tasks/{id} a Task's Detail by key, alias or UUID, an archived one too: its Summary row plus `sessionActivity`, `record`, the fields the
                   Task owns (`description`, `notes`, `plan`, `finalSummary`, `comments` as `{n, at, actor, text}`, `references`,
                   `documentation`, `criteria` and `definitionOfDone` numbered, `mode`), `model` and `effort` as the Task itself names
                   them (null for none, where a list row draws the board's default profile, so an edit diffs against the Detail),
                   `moves`, `spend` (null on a server with no harness telemetry), `lanePath`, `planRevisions`, `stateTimes` (by lane), `creation`,
                   `machineTasks`, `finishedRounds` (machine to rounds finished; a machine with none is left out), `incident`
                   (the scope of the incident it owns, else null), `rel.pull_requests` in full (each Summary card plus `headSha`, `headBranch`, `mergeCommit` and `mergedAt`) and `rel.sessions`, the
                   harness sessions bound to it, oldest first, each `{session, harness, boundAt, replaces, model, effort, reason}`, `reason` being why
                   it started (`claim` for a dispatch nothing woke; the events that resumed its ended session, as `task.holder_resume` or
                   `incident.ci.<key>`; or the board's cause, `released`, `holder_lost`, `host_boot`, `operator_answer`, `restart`,
                   `usage_limit` or `policy`; null for a session the board drove no start of), `model` and `effort` being the pair that did most of its main-thread work (null before its telemetry named one), `replaces` being a UUID or
                   a claude.ai session link, else null. No Event history or machine path; 404 for a task the board does not
                   hold. No read answers Details in bulk
GET /api/tasks/{id}/rows   {position, items}: the Task's row on the Board (machine `board`, a step per lane change, the first
                   `by` the Task's creator) and on each machine, each with its whole `trail` (steps name `by`, the actor, where
                   one was kept) and `finishedRounds`
GET /api/tasks/{id}/moves  {items}: the verdict on each column the Task may move to, judged now
GET /api/tasks/{id}/spend  {items}: the Task's tokens by phase with peer norms; 501 on a server with no harness telemetry
POST /graphql      `subscription { health { components { name ready detail } build restarting at } }` sends the readiness components (the `GET /api/health` read, which stays for probes), the page build id, whether the server announced a restart, and the server's clock `at`, on connect and again whenever the components, the build or the restart change; the page's link state, idle reload and clock offset read it, and it reads the components again at least every 15 s, however busy the stream, and on each delta while one is unready, never per delta in between while all are ready
POST /graphql      `subscription { jobs(from: <position>) { jobs error domains cues pools } }` streams the full job list on each change after `position`; a `from` the server no longer holds answers 410. The page no longer opens it: it follows the `GET /api/jobs` event stream
GET /metrics       Prometheus text: `starpulse_page_build_info{build}`, 1 for the page build id the `build` event
                   names (none without a build); `starpulse_streams_open`, the event streams open now; `starpulse_docs{type}`, the open board docs of each type; `starpulse_open_pulls{repo}`, the open pull requests the PR store holds in each repository; `starpulse_snapshot_build_seconds_count` and `_sum`, the snapshots the API built and the
                   seconds they took (0: it serves the stored one). Also this process's `process_resident_memory_bytes`,
                   `process_threads`, `process_open_fds` and `process_start_time_seconds`, which moves on every
                   restart. With `[board.actor]`, also `starpulse_task_actor_refusals_total` and the
                   `starpulse_task_actor_latency_seconds`, `starpulse_task_actor_projection_seconds` and
                   `starpulse_task_actor_handoff_seconds`, `starpulse_task_merge_move_seconds`,
                   `starpulse_task_park_release_seconds` and `starpulse_task_receipt_done_seconds` histograms, and the gauges
                   `starpulse_task_actor_recovery_finished` and `starpulse_task_actor_merged_review_waiting`
GET /api/doctor    {ok, checks}: the `cue:` and `repo:` checks of `starpulse doctor` against this server's snapshot and config,
                   each {check, status (pass, warn, fail), reason}, held for a minute.
                   No checks (and ok) when the server runs with no config to check
GET /api/openapi   The OpenAPI 3.1 document FastAPI generates from the routes it serves, built on the first read and kept
                   (no file is read or tracked). It names no `/api/openapi`, `/metrics` or `/swagger`, which are no JSON
                   API route
GET /swagger       Swagger UI drawing that document (loads a pinned release from jsDelivr)
GET /api/health     {ready, components}: 200 when the event log opened at the schema head (one a deploy's migrate moved ahead since still counts), the Board is assembled and every
                   context this `serve` supervises has started, else 503 naming each component (`store`, `board`, `writer`,
                   `contexts`) that is not, each {ready, detail}; reads no task and writes nothing. `starpulse doctor` and
                   `starpulse rehearse` read it. With `Accept: text/event-stream`: `next` events holding
                   `{components: [{name, ready, detail}], build, restarting, at}`, as the `health` subscription sends them
GET /api/machines  {items, total}: a page of machines by name, each `{name, type, parents}`: the store's active ones and
                   the ones the server serves that the store holds none of (`ci`, the session table, the task actor's
                   failures), each of those read from its machine document. The query is
                   `offset`, `limit` (default 50) and `name`, which keeps one machine; any other parameter, or a value
                   out of range, is 422. `type` is `machine`, `phase machine` or `sub-machine`;
                   `parents` the links that run it, each `{machine, state, exits, routes, when, skill}`
GET /api/machines/{name}/rows
                   `{position, items}`: the rows a machine other than the Board holds, none with a trail, `task`
                   (repeatable) naming the tasks, each a row in the order named, in the machine's initial state where it
                   places none. A `name` of `-` reads every such machine's rows in one answer (AIP-159), one machine after
                   another; a run that is no Board task then has a row only where a machine places it. A machine the server
                   does not serve, or a task it does not hold, is 404
GET /api/machines/{name}
                   One machine's definition in the structured shape the writes take: `{name, type, skill, source, states,
                   transitions, writers, launches, parents, children, layout, next, hash}`, each state, event
                   row, writer and launch a row with its `id`, `event` or `name`, and `parents` and `children` the links
                   both ways. `skill` is the one its first parent link runs it with (empty when none names one). `hash` is the `base` of a
                   write, an opaque token for the store's active version (null when the store holds none). An unknown
                   name is 404
POST /api/machines, PUT /api/machines/{name}
                   Write a machine in that same shape: `POST /api/machines` creates it (201; 409 when the name is taken),
                   `PUT /api/machines/{name}` writes a new version over `base` (200; 409 on a stale `base` or a stranded live task, 404 for an unknown name). Both reply `{accepted, hash}`; a definition the machine file
                   schema refuses, or a parent link its parent does not hold is 422
DELETE /api/machines/{name}
                   Archive a machine, keeping every version: `{machine}` (404 with no active version; 409 for the Board's
                   machine or one an active machine lists as a submachine)
POST /api/machines/batch
                   `{ops}`, each `{op: "create", body}`, `{op: "put", name, body}` or `{op: "archive", name}`, `body` the
                   single write's. 200 with `{results}`: per op, in order, what its single route answers, applied in its
                   own transaction, so a refused op leaves the others applied. A refused op's result is the `{error}` body
                   alone, with no status: `error` says why. A malformed batch is 422 and applies none
GET /api/policies  {items, total}: a page of the policies by name, each `{id, name, on, bindings, version}`, `version`
                   the hash of the policy as written. The query is `offset`, `limit` (default 50), `name` and `on`
GET /api/policies/{name}
                   One policy; 404 for a name no policy has, a deleted one included
PUT /api/policies/{name}
                   Write a policy whole, `{name, on, bindings}`, creating or replacing it; `on` false switches it off.
                   It governs at once, with no `base` and no guard: every running board and task actor judges by its rules
                   and checks its watches with no reload. Every version is kept by its hash; nothing runs a
                   binding yet. A binding is `{name, hook, condition?, action}`, whose hook points, condition operators
                   and action kinds `GET /api/openapi` lists. 422, nothing stored, for a hook or `post_event` action naming a
                   machine, event or state the server lacks (the message names the binding and the key), a body named
                   apart from its path, a binding name listed twice, or a `refuse` binding the board cannot load: one with no
                   `condition`, or one whose pattern or parameters it cannot read, a binding on a `milestone` move with a
                   condition or an action other than `run_command` or `create_task`, or a `create_task` on any other hook
                   point. A `task_change` field is not checked.
                   A `write` hook with no key judges every write.
                   503 where the server keeps no policy store (the reads then answer empty and 404)
DELETE /api/policies/{name}
                   Archive a policy, keeping its versions: `{policy}`; 404 with none. A later PUT of the name brings it
                   back under the same `id`
POST /graphql      a Task's history is five fields of the Task detail: `lanePath` [{at, from, to, by}], `machinePath(machine)`
                   {path [{at, event, state}], steps}, `planRevisions`, `events(since)` [{at, machine, event, from, to}], and
                   `stays(machine)` [{machine, state, enteredAt, seconds, reconstructed, spend [{model, effort, steps, input,
                   output, cacheRead, cacheWrite, wte}]}], each state the task has left oldest first, on every machine when
                   `machine` is null, computed by the task's UUID from its `machine_events` rows; spend is stored once per event
                   (`task_spend`), a Stay's being the events inside it, so spend sums within one machine
                   without counting a request twice, and leaves out the open Stay and any time the task was off that
                   machine; `spend` is [] for a Stay no session spent
                   in, and `reconstructed` is false for every Stay (a task's past is never rebuilt).
                   An unknown `machine` is a GraphQL error, and an id the board does not
                   hold, a run id included, answers `task: null`. The machine events are copied from their stream as they
                   arrive into the history database (`database_url`, else starpulse-history.sqlite beside
                   the config), so the path outlives the stream's trim. A trim past entries the copy never read leaves it resuming at the oldest kept row
POST /graphql      the views a board shows come from the task query: each Task carries `phase`, `substate`, `skill` {name, states, current, next},
                   `criteria` [{text, checked}], `pauseReason` and `readable`,
                   and `board` answers `columns`, `roles` (the state roles), `machines` (each machine's states, transitions, submachines and next edge),
                   `dags` and the runs `error`
GET /api/harnesses  {tiers, harnesses} as the last PUT set them, else from the config's `harnesses_file`; both empty with no file
PUT /api/harnesses  {tiers} and/or {harnesses: [each harness that changes, whole, as GET answers it]}, kept in the history
                   store, which `POST /api/tasks/{id}/start` checks too; 400 for a body that leaves a harness without every tier,
                   404 with no `harnesses_file`. A client that reads `harnesses_file` itself sees no PUT
POST /intake/temporal-completion?workflow=<type>  Temporal's close callback (`Nexus-Operation-State`, `Nexus-Link` headers) with the `[[producers]]` bearer of a producer
                   named `temporal`; writes the run's close to `runs:events`. 201 {accepted}; 400 for a missing state, link or workflow, 401 for a wrong token
POST /intake/grafana  a Grafana notice, with the `webhook_token_env` bearer; saved as one `alert-notice` event under `webhook_producer`, answered 202 with no command run, 503 when the log took nothing; 404 where none is configured
```


### Aggregates leave only through `/metrics`

StarPulse serves no report, trend or other aggregate over a date range. Counts and durations leave as `/metrics` series
(`starpulse_machine_moves_total{machine,from_state,to_state}` and `starpulse_machine_move_seconds_total` count the moves
of the `harness` and `pr-checks` machines as each is recorded; every process that records one keeps its own counts, the
Page API sums them, and a restart starts that process's counts at zero). Prometheus is not required: StarPulse runs, and
its views work, with nothing scraping it. Anything older than 30 days lives only in a metrics backend that reads
`/metrics`, since StarPulse keeps no record of a Done task past 30 days, and its views show the last 24 hours.

## Event store

`starpulse/event_log/store` writes a task's Events onto its row. It keeps no stream: a task's row in `tasks` is its
only record. The `EventStore` name stays because the board still speaks in Events.

- `EventStore.append("task", id, expected_version, events)` is the one write path. It folds the Events onto the row
  (`fold_appended`) and swaps `tasks.version` from `expected_version` to the last Event's version in the same
  transaction, so a write that read an older row raises `StaleVersion` and nothing is written. A new task takes its
  UUID and a `TaskKeyed` Event before its `TaskCreated`, in memory only, so a created row is at version 2. A kind
  other than `task` is refused: a milestone swaps `milestones.version` in `stored_milestones`, a task link is its row
  in `task_links`, and a run appends nothing.
- An append first validates each payload, strictly, against its type's model in `starpulse/contracts/task_events.py`
  and raises `InvalidPayload` naming the field, appending nothing; a type with no model is refused the same way. Every
  writer (the board's verbs, import, migrations) passes this check. `TaskHistory` turns the refusal into a failed board
  write.
- What a reader took from a task's stream is a column of its row: `plan_revisions` (the count of `PlanRevised`),
  `pins` (the session each `Claimed` pinned, once, at its first claim) and `lane_request` (the `LaneRequested` the task
  actor has yet to settle, with its version and time) and `seed` (the `SeedReopened` that reopened the task, with the
  `SeedCleared` that cleared it once one did; the task's entry to Done again empties it). The task record serves it as `seed`.
- `state_times` holds the closed time the task spent in each state, `{seconds, stays}` by state key, a stay's length added
  when the task leaves the state (`import-history` totals it again from the machine events); `completed_at` is when it reached a done state, kept once archived from there and null
  again once reopened; `task_dependencies.done` is whether the task waited on is archived or done, restated by a save of
  either end.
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
included), and one active hash per machine in `machine_active`. Nothing prunes or rewrites either table.

- `MachineRegistry.append(...)` is `EventStore.append` for a command: it checks each State an Event names against the
  active `board` version and stamps the Event's `definition_hash`, so each Event names the version that
  wrote it. It checks State existence only, not the legal From-To move.
- A change that drops or renames a State holding live Tasks is accepted only with a top-level `migrations` map in the
  machine file (`migrations: {doing: in_progress}`); a Task holding a lane the active version lacks, shown as a label or
  alias the new version declares, is carried onto that State without one. `activate` then appends a `Remapped` Event to each affected Task and
  switches the active version in one transaction, each append checked against the Task's expected version: a Task that
  moved since it was read raises `StaleVersion` and rolls the whole change back.
- Without a mapping the change is refused, naming the States and Task ids. A mapping names one target per State, so a
  split of one State into two cannot be expressed and is refused until Tasks are moved by hand; a mapping to a State the
  new version lacks is refused too.
- Archived Tasks count as live. The live board is still file-based, so only the event-sourced Task streams are remapped.

`serve` reads no machine file at start or on a reload: the store is the source, and a machine changes only through
the `/api/machines` writes (a `PUT` over the `hash` that `GET /api/machines/{name}` reports). The files are an optional
copy. `starpulse machines import [PATH ...]` (`starpulse/runtime/machine_files.py`) activates the Board's `[board]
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
event is placed on its `machine_tasks` row by the writer `write_history_with_events` installs. The task rows (`tasks`, `task_criteria`,
`task_comments`, `machine_tasks`) are durable on the table registry: they carry no stamp, no start, deploy or machine change
folds them again, and only a migration changes them. Nothing rebuilds a row, and `starpulse replay` is gone: a row is the record.

- `tasks` has a typed column per StarPulse field, and
  `seq`, the position of the last event folded into the row; a fold skips an event at or before it, so a
  second fold of the same Event adds no Criterion twice. A row already at every event of a batch, as a write that
  saves its row beside its events leaves it, is not rewritten or restated. `task_criteria` holds one row per Criterion.
  `task_comments` holds one row per comment, unique by task UUID and position, so a new comment
  writes one row; a fold does not load a Task's comments. The JSON `comments` column on
  `tasks` is frozen, kept for the release before it, and a later release drops it. A new Task field is a read-model change, not a deployment's declaration.
- Partial indexes `WHERE archived_on IS NULL` (`ix_tasks_live_{id,state,milestone,assignee}`) keep the live set small
  whatever the archive holds. `ix_tasks_seq` serves the delta read. `ix_tasks_dependents`
  covers `(id, dependencies)` for rows listing a dependency, so restating a folded Task's dependents reads it rather
  than scanning every row's long text.
- `ReadModel(engine)` is the query surface: `task(id)`, `snapshot(done, since)` (the live set: unarchived Tasks
  outside the done lanes, or in one and changed at or after `since` (`LIVE_WINDOW_S`, 24 h before now); partial index
  `ix_tasks_live_set` on `(archived_on, state_id, updated_on)`), `held_tasks()`,
  `ready(state, done)` (live Tasks in `state` whose every dependency is in `done`; a dependency with no row blocks) and
  `since(seq, limit)` (the delta: rows changed after a cursor, archived included). Each statement is a SQLAlchemy `Select`
  in `readmodel.queries`; its test asserts the plan uses an index and has no table scan.
  `archived(before, limit)` pages the archive newest first (partial index `ix_tasks_archived_updated`, which also holds each
  Task's labels, title, state and lane entry, so a search and a finished count of the archive read no row) and
  `position()` is the highest `seq`, the cursor a cache keys on.
- Only `readmodel` reads `readmodel.tables` (the `readmodel-table-private` import contract).

`BoardFeed(read_model=ReadModel(engine))` serves the page from it: the reader switch, with no bridge between the two
paths. The feed holds no Task: each `snapshot()` queries the live set, so a Task Done more than 24 h ago is off the
Board and read only by id; `task`, `held` and `is_done` are single-row reads, `is_resident` is always false,
`cold_page` pages `archived`, and the snapshot carries no archived Task. The Scheduler's
`open_tasks` and the write guards go through the same reads. `follow_read_model()` publishes the Tasks changed since it last
ran as page deltas, to run after each commit. Without a read model the in-memory path serves unchanged. `serve` wakes the `read-model-follow` thread on each commit to the store, which runs `follow_read_model` so the page never waits on the index, and draws the board from the rows
so the board reader opens no task file. The read model is the only read path; a config that still sets the old `read_model` key is refused as unknown. Run `starpulse import-board` first. In this mode entered and workable-since times are approximated, and the overlays for runs,
pulls and acceptance criteria are empty on the board card; the task query's `record` (`POST /graphql`, `task(id) { record }`) returns the full record, whose `createdBy` is who filed the task (`operator`, `<harness>:<session>`, an actor name or `anonymous`; empty when unknown); a selection of only `id`, `record`, `archived`, `entered` and `finishedDependencies` (the ids its `record` depends on that no longer wait: each archived or Done) reads the stored file, so it reaches an archived task in the archive too, `archived` true and `entered` when the read model last changed its row (a Done task's entry into Done); the record carries the stored pull requests it cites as `pulls`. The search index is its
own tables of task text and piece vectors, queried by meaning and never by loading Tasks; `put` still feeds it, so the cutover feeds it from the read model.
`ci/test_read_model_surfaces.py` (nightly) serves 20,000 Tasks with 18,000 archived, reads every surface and holds the board
to its soft memory limit.

## Task History

The native board appends every Task write to the Task's `task` stream (`board/task_history.py`) first; no task file is written. A verb reads its base from the History and appends with a compare-and-set at the head it read; one wrapper around the board's `writer`, `assign`, `edit`, `archive`, `restore`,
`complete`, `retire` and `create` covers every entry path: the board tools, `POST /api/tasks`, `POST /api/tasks/batch`, `PATCH /api/tasks/{id}`, the page, the
Scheduler and the task actor, which all call those verbs.

- The Events are the intent the History's replay and the verb's result show: `TaskCreated`, `FieldsEdited` (own columns),
  `Transitioned` (both states), `CriterionAdded`, `CriterionChecked`, `CommentAdded`, `Claimed`/`Released`, `Archived` and
  `Rehydrated`. A refused write appends nothing.
- A plan rewrite on a started task also appends `PlanRevised` (`ordinal`, `reason`, counted per task from 1), after the
  `FieldsEdited` it accompanies. The `PATCH /api/tasks/{id}` change `planReason` carries the reason; the edit is refused without it.
  The fold ignores the Event; a Task's `planRevisions` field reports the count.
- A request the task actor carries out (`wait`, `ask`, `archive`, `move`, `freeze` or `unfreeze`) appends `LaneRequested` (`kind`,
  `by`, `reason` and a move's `lane`) last in the write that makes it, beside a plain comment; the actor answers a request that
  leaves the lane as it is with `LaneRequestSettled` (`request`, the version of the `LaneRequested`). A request is pending
  until a `Transitioned` or a `LaneRequestSettled` follows it; the newest wins. `PATCH /api/tasks/{id}` takes a `move_to` lane
  with a `comment` to ask for a move on an operator's relayed answer. The fold ignores both Events.
- A red post-merge check that reopens a task from Done sends `PATCH /api/tasks/{id}` with `changes.seedReopened`
  (`check`, `commit`, `pipeline`) beside the `status` move and its `Reopened from Done:` comment, which appends
  `SeedReopened` last in the write. The next green run that contains the red commit sends `changes.seedCleared` (`commit`,
  `pipeline`, `red`) alone, which appends `SeedCleared` beside a comment saying so. The task actor reads the clear from the
  task's `seed`, never from comment text; a clear naming another red commit than the held one changes nothing.
- A Task with no History takes no write (`<task> has no History, so it takes no write`) and a create over an existing
  History is refused: `starpulse import-board` gives a file its `TaskImported`.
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

`starpulse serve --config starpulse.toml` reads one TOML file; `starpulse.toml` in the working directory is read
when it exists.

The default SQLite store must be on a local disk because WAL mode does not work on network filesystems such as NFS
or SMB. When the project or config lives on network storage, set `database_url` to a SQLite file on a local disk instead.

On every SQLite connection the store sets `journal_size_limit` to 64 MiB, so a checkpoint that resets the WAL
truncates it to that bound instead of leaving the file at its high-water mark, and runs `PRAGMA optimize` so
the planner statistics stay fresh. The limit bounds the file after a checkpoint; it does not cap growth between them,
and SQLite restarts the log only when no reader is on it. The api worker therefore runs one thread that, every
5 s the `-wal` file is past the limit, runs a `TRUNCATE` checkpoint, which waits up to a second for the readers on old
frames, so readers that always overlap no longer keep the log from restarting. A connection checkin in any worker runs
no checkpoint and holds no writer off.

```toml
# Every top-level key and table is described in the settings reference below; a setting left out takes its default.
database_url = "sqlite:////var/lib/starpulse/history.sqlite"
# pull_requests = true
# webhook_producer = "grafana-alerts"
# webhook_token_env = "STARPULSE_WEBHOOK_TOKEN"

# [worker_memory.contexts]
# soft_mb = 1536   # the default
# hard_mb = 3072   # the default


# The board's settings. With no [board] table the view draws its own Markdown board.
[board]
# path = ".starpulse/board"  # the board's directory, relative to this file; created empty when absent
# machine = "board.yaml"     # a machine file for the Board: its transitions and `writers` decide which moves are offered, and to whom; every other file in `.starpulse/machines/` is drawn as a flow. Every lane must be one of its states; a state that is not a lane must be `initial` or `final`, is drawn, and is never offered as a move (a creation or archive state), else `serve` refuses to start
# transcripts = "~/.claude/projects"  # where Claude Code writes each session's transcript; the harness telemetry reads a session's last turn there, and a terminal halt (a synthetic error reply opening `Autocompact is thrashing`) ends the session with a `SESSION_ENDED` event; only the transcript's last 64 KiB is read
# Default profiles: the model and effort a task of a kind and size draws on entering a lane (see Entry effects). Each kind is a table
# of size to a `{ model, effort }` cell, checked at load: the kind and size must be ones the board allows, and the model and effort in their sets.
# [board.default_profiles.execute]
# 2 = { model = "standard", effort = "medium" }
# Time budgets: the minutes a task of a kind and size is meant to take in the working lane. The Kanban card's time there
# takes the warning colour from the budget and red from 1.5 times it, each to the nearest 5 minutes; a cell with none
# uses 15 and 30 minutes.
# [board.time_budgets.execute]
# 3 = 20
# complete_done = false     # true: a task landing in Done, and each Done task left in `tasks/` at start, is archived, which the reader and search still find
# complete_keep_labels = "" # a regex: a Done task with a label that fully matches it stays on the board, Done and writable, where `complete_done` would archive it

# Rules every task write must satisfy, whoever makes it: the agent CLI, the page or a workflow (see Board guards in
# docs/public-surface.md for every primitive). Each is judged on the task as it will be after the write, by the actor
# that makes it, and the first one broken refuses the write with its `reason` (and `skill`), the same text to the CLI
# and the page; nothing is written. A board with no rules accepts every write it accepted before. A move by an actor
# the board's `warn_actors = ["operator"]` setting lists that breaks a lane rule (`to`, `from`) lands instead, and the
# answer's `warnings` lists the rule's reason; a write rule (`write = true`, `create`) still refuses that actor. The
# page reads the same rules beforehand from the task's `moves` in `POST /graphql`, as `warnings` (`reason`, `skill`) on that actor's
# verdict (the stream's snapshot leaves its moves unguarded), so the kanban asks the operator to confirm before it posts
# the move.
#   on       = { to = "Done" }                 a write that enters Done (`from = [...]` narrows it to those states)
#            | { to = "Done", while = true }   ... and a write that leaves the task in Done
#            | { write = true }                every write, whatever the task's state
#   require  = one primitive: field, label, section, body, block, dependencies, checklist, readable, retained, no_implied_dependency, no_added_dependency, pull_proof, matrix_profile, pulls_linked, pulls_ready, pulls_failing, pulls_merged, pulls_clear, lens_verdict, archive_cited, or all_of, any_of, exactly_one,
#              none_of over a list of them
#   unless_actor = ["temporal/reconciler"]         actors the rule does not judge: operator, agent, <instance>/<workflow>
# [[board.guards]]
# on = { to = "Done" }
# require = { field = { field = "references", matches = "/pull/\\d+$", min = 1 } }
# reason = "Done needs a pull request in references"
# skill = "completing-tasks"
# unless_actor = ["temporal/reconciler"]

# Entry effects: what entering a lane does to a task, whoever moves it (the page, the agent CLI, the task actor, a
# create). Each fills a front matter field the task holds none of; the one value is `{ matrix = true }`, which
# reads `[board.default_profiles]` by the task's `kind-*` and `size-*` labels (`model` and `effort`; a cell naming a model or effort outside its set is refused at load). It runs before the
# lane's guards judge the write, so a Ready guard that wants a model and effort finds the ones the matrix gives.
# A criterion opening `Operator approved the render:` lifts a `standard` cell to `deep`, `high`; an edit adding it in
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

[[producers]]
name = "ci-bot"
token_env = "CI_BOT_TOKEN"
machines = ["delivery"]
actors = ["ci"]
# adapter = "github_actions"  # optional: a run adapter type whose own status labels its Step events carry, read through its `status_of`

[[repos]]
name = "skills"
path = "skills"

# [release]
# settle = "pin-bump"  # or "release", with `repo = "owner/name"`


# Optional: the scheduler's policy. Every key is optional; with no [scheduler] table the defaults below apply.
# [scheduler]
# lane = "to_do"          # the lane whose tasks are eligible; unset: the board's initial lane
# review_lane = "qa"     # the lane whose tasks' points are the review load; unset: the board's lane that waits on a pull request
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
GET /api/admin/adapters          every adapter the server knows, enabled or not: {items: [{name, enabled, settings}], total}
GET /api/admin/adapters/{name}   one adapter; a known adapter never configured is off with no settings, an unknown name is 404
PUT /api/admin/adapters/{name}   {"enabled": true, "settings": {...}}: enable, disable or configure; omitted `settings` keep the stored ones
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
| `github` | `secret_env` (required), `organisation` or `repositories` (one required), `max_body_bytes` (default 5 MiB), `host` (127.0.0.1), `port` (8767), `reconcile_token_env`, `external_consumers`, `head_checks` |
| `claude_code` | `host` (127.0.0.1), `key`, `branch`, `key_format`, `redactor` |

Both adapters are served by one intake receiver, in the `pulls` child. It listens on the `github` row's `host` and `port`; with
`claude_code` alone, on its `host` and port 4318. With `claude_code` enabled the receiver also serves Claude Code's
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
models in `starpulse/runtime/config_model.py`, which the loader takes its keys and defaults from: edit a description there, run
`python -m starpulse.runtime.config_reference`, and commit the result. CI fails when this section differs from the models.

Release note: these keys are deprecated. A config that sets one still loads, logs a warning and ignores the value, and
release 0.7.0 removes them: `mode`, `[level]`, `[[repos]] applied_by`, `[board] type`, and `[scheduler]` `verify_lane`,
`verify_model`, `verify_effort`, `unsized_points`, `tier_weights`, `priority_matrix`, `session_limits` and `state_dir`.
The verify admission pass is gone, so no session starts from a verify lane. Points (3 for an unsized task), tier weights
(standard 2, deep 4) and the Priority matrix are fixed at their former defaults; every harness takes `limits.sessions`
unless Admin sets its cap; the older switch file is read beside the config. `starpulse config check` no longer lists
`mode` or the removed scheduler settings.

<!-- config-reference:begin (generated by `python -m starpulse.runtime.config_reference`; edit the Field descriptions in starpulse/runtime/config_model.py) -->

#### Top level

- `database_url` (text): The `sqlite:///` URL of the history store's file; unset, `starpulse-history.sqlite` beside the config. SQLite is the only store StarPulse supports.
- `worker_memory` (table of `[worker_memory.<context>]` table): The memory limits (proportional size on Linux, resident size on macOS) `serve` holds its worker children to, in megabytes (see Worker processes), set as `[worker_memory.writer]`, `[worker_memory.api]` and `[worker_memory.contexts]` with either key left out. Past `soft_mb` it replaces the child, past `hard_mb` it kills and restarts it. Defaults, soft/hard: `writer` 512/1024, `api` 4096/8192, `contexts` 1536/3072, `pulls` 1024/2048.
- `host` (text, default `"127.0.0.1"`): The address `serve` and `worker api` listen on; the default answers this machine only, and `0.0.0.0` answers the network. The `--host` flag overrides it.
- `port` (whole number, 1 or more, default `8766`): The port `serve` listens on. The `--port` flag overrides it. The intake receiver or the `[bridge]` listener on the same host and port is refused at load.
- `writers` (list of text, default `["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]`): The networks a write may come from (CIDR), judged by the last `X-Forwarded-For` entry behind a loopback proxy; any other source is 403. No write takes a token, so leave out any network that runs code you do not trust, such as a CI runner's. The default is loopback and the RFC 1918 ranges.
- `tls_cert` (text): The TLS certificate, relative to this file's directory; set with `tls_key`, else both unset.
- `tls_key` (text): The TLS private key, relative to this file's directory; set with `tls_cert`.
- `session_start_url` (text): The session-start service a started task is sent to (`POST <url>/start/TASK-N?harness=&mode=`); unset: the task actor and the scheduler use the built-in tmux starter, and the Start route answers 404.
- `faro_url` (text): The Grafana Faro collector the page sends its web vitals and its own timings to: an absolute URL, or a path on the page's own origin that a proxy forwards. Unset: the page sends nothing.
- `start_sessions` (true or false, default `true`): false: this server starts and resumes no session, through `session_start_url` or the built-in starter. Set it on a copy of another server's store, whose held tasks it would otherwise resume.
- `alert_owner_prefix` (text): The label prefix marking a task as the owner of the alert the rest of the label names, such as `alert-owner-`; `/metrics` then carries `starpulse_alert_owner_task`. Unset: no series.
- `harness` (text, default `"claude-code"`): The harness adapter a session runs in: its session records, transcripts and inbox sockets are read through it. `claude-code` is the only one that ships.
- `harnesses_file` (text): A file, relative to this one, that declares the tiers and per-harness models.
- `pull_requests` (true or false, default `true`): `serve` keeps a pull request store, current from the lifecycle events and GitHub's webhook deliveries, that the task detail's `prs`, the `pull` query, the `ci` trail and `[release]` read. false never updates it: no event is applied, tasks carry no PR state, and those answer only from rows the database already holds. Set it on a second instance beside one that reads the same repositories, so one store is kept.
- `webhook_producer` (text): The `[[producers]]` name `POST /intake/grafana` saves each notice under, once the bearer token `webhook_token_env` names matches: one `NOTICE_RECEIVED` event of the `alert-notice` machine, answered 202 with no command run. 503 when the log took nothing, so the sender retries. 404 when this is unset. Needs `webhook_token_env` and the producer's `alert-notice` machine.
- `webhook_token_env` (text): The environment variable holding the bearer token `POST /intake/grafana` requires; the value is the name, never the token.
- `github_token_env` (text): The name of an environment variable holding a GitHub token. `serve` exports its value as `GITHUB_TOKEN` and `GH_TOKEN` before it starts any worker, so the GitHub reads and the child processes sign in with it; unset, or naming an unset variable, leaves both as they were. The value is the name, never the token.
- `runs` (list of `[[runs]]` table): One instance of a runs adapter per `[[runs]]` table.
- `producers` (list of `[[producers]]` table): A system that posts machine events as CloudEvents (see docs/sources.md, Post machine events as CloudEvents). The JetStream ingest applies nothing until one is declared. A producer writes only the machines and actors listed here.
- `repos` (list of `[[repos]]` table): A repository whose merges apply through the parent's pin bump rather than a run of their own.
- `ci` (`[ci]` table): Draws each task's pull-request CI as a sub-flow of these Board states.
- `release` (`[release]` table): Releases Waiting tasks natively. With the table present, `serve` moves a Waiting task to Ready once every task it depends on is Done (see Release); with no `[release]` table it releases none. The board must edit tasks and draw `waiting` and `ready` lanes, else `serve` refuses to start.
- `board` (table): The native board's settings, shown in the Board examples above. With no `[board]` table the view draws its own Markdown board.
- `scheduler` (table): The scheduler's policy; every key is optional (see Scheduler).
- `analytics` (table): What harness telemetry is read against (see docs/sources.md).
- `project` (table): The project's own command line for each step a shipped skill names.
- `sequences` (table of list of text): The phases a task goes through, in order, keyed by task type (`story`, `bug`), with `default` for a type it does not name. A lifecycle machine link that lists `routes` sends a task to the route its sequence names next.
- `awaits` (list of text): The lifecycle machines whose unfinished placement of a task ends in an event, so a session that settles meanwhile is not resumed: a link's lens in the phase it runs, or a machine with no link until it ends.
- `account_room_alert` (text): The name of the alert that fires while no account has room to start a session. The scheduler starts nothing while that alert's latest event is `firing` and wakes on `resolved`; the task actor keeps a resume or restart waiting the same way; `fullAccounts` lifts both; unset, nothing waits for room.
- `board_fault_deploy` (text): The deploy component whose `applied` event releases a task whose session start failed on a board fault (the session-start service refused the board's request with 400, or answered 5xx): the task actor parks it in Waiting on `starpulse.<board>.deploy.<component>.applied`; unset, it asks the operator in Needs attention.
- `bridge` (`[bridge]` table): The NATS server `serve` supervises, which it requires (see The NATS server).

#### IncidentTopicFile

- `requires` (list of `"change"` or `"commit"` or `"session"` or `"repository"` or `"check"` or `"pipeline"` or `"test"`): Refuse an open whose `cites` names no ref of one of these kinds (`pipeline`).

#### SubscriptionRulesFile

- `claim` (list of text): Subjects a session subscribes to when it claims a task of this kind, relative to the board and with the task as `{task}`: `task.{task}.>`.
- `pr_opened` (list of text): Subjects the session holding the task adds when a pull request of the task opens, with `{task}` and the number `{pr}`: `pr.{pr}.>`.
- `topics` (list of text): Incident topics the session holding a task of this kind subscribes to, `incident.<topic>.>` for each, beside `incident.global.>` every session holds: `ci`. Each is a `[bridge.topics.<topic>]` table.

#### [bridge]

- `port` (whole number, 1 or more, default `4222`): The port the server listens on, on localhost only.
- `store_dir` (text): Where JetStream keeps its streams. Default: `starpulse-nats` beside the config.
- `sessions_dir` (text): Where `board_subscribe` and `register_session` record each session's inbox socket and token, and where `serve` reads them. Default: `starpulse-sessions` beside the config, which a CLI run from another checkout than the served one does not share; name a state path when they differ.
- `board` (text, default `"trantor"`): The `<board>` token of the subjects the bridge publishes, `starpulse.<board>.<entity>.<id>.<event>`.
- `subscriptions` (table of `SubscriptionRulesFile` table): The subjects a session subscribes to, by the `kind` field of the task it holds, `[bridge.subscriptions.<kind>]`. A task whose kind has no table, or that names no kind, takes the `default` table's, or nothing without one; a session leaving the task drops the task's subjects.
- `topics` (table of `IncidentTopicFile` table): The topics `board_incident` posts an incident to, `incident.<topic>.<key>`, each naming a shared thing tasks use, `[bridge.topics.<topic>]`: an open of an undeclared topic is refused. The board parks only the finder's task on the owner; a subscribed session judges its own hold. `global` (the board itself) is the one whose finder publishes straight to NATS and the one that pauses admission.
- `quiet_moves` (table of list of text): The lane moves a session's consumer acks without notifying the session, by destination lane: `review = ["starpulse/task-actor"]` quiets the task actor's moves into Review. Each value names writers as the move's `actor` records them, or `self` for a move the receiving session wrote itself: the task actor's In Progress move for a recorded answer is written under the answering session, so a holder's own answer matches it. A lane with no entry notifies every move, and the published subjects are unchanged.
- `resume` (list of text): The command that resumes a session that has ended when an event on its subjects arrives, ending in the flag that takes the session id; the id and the events follow it as arguments. `{session}` and `{cwd}` in an element are replaced by the session's id and working directory, and the command runs in that directory. `{why}` is replaced by `restart` for `POST /api/tasks/{id}/restart`, else `event`.
- `end` (list of text): The command the task actor runs when a task enters a lane `end_lanes` names, and again each time the task's holder settles or ends while the task still sits in one; `{task}` in an element is replaced by the task id. It ends the task's idle session, so it should return at once rather than wait on the end. Up to four of these run at once, and one task's run in turn. Empty runs none.
- `end_lanes` (list of text): The lane ids a task's entry runs `end` for, such as `done` or `archived`. Empty runs none.
- `pause` (list of text): The command a policy's `pause_session` runs to freeze a task's session without ending it; `{task}` in an element is replaced by the task id. Empty means the host cannot pause: the action is recorded as failed and the session is left running.
- `unpause` (list of text): The command a policy's `resume_session` runs to thaw a paused session; `{task}` as in `pause`. Empty fails the action.
- `restart` (list of text): The command the bridge runs, before it posts an event to a live task session, when that session's process started before the MCP tool set the service serves last changed: a running client keeps the tools it listed at its start. `{task}` in an element is replaced by the task id. The command restarts the session in place and exits nonzero while it is mid-turn, so the next event asks again. Empty restarts none.
- `mcp_listen_port` (whole number, 1 or more): The loopback port of the `mcp-listen` child `serve` then supervises, which holds sessions' MCP `subscriptions/listen` streams across reloads and tells them of a changed tool set, so `restart` is left for a session with no open stream. A proxy in front of `serve` must send `/mcp` requests whose `Mcp-Method` header is `subscriptions/listen` to it. Unset starts none.

#### [ci]

- `states` (list of text, required): The Board state ids the shipped `ci` machine is attached to as a sub-flow; one the Board lacks is refused. StarPulse ships one `ci` machine, which GitHub moves and StarPulse only observes (its `source` is GitHub). With `gh` available, each task with a PR is one agent in that flow, and its trail is the PR's pushes, check results, re-runs, conflicts, rebases, merge and close, read from GitHub every minute and kept in the event log (`machine:events`).

#### [[producers]]

- `name` (text, required): The CloudEvents `source` its events carry; unique.
- `token_env` (text, required): The environment variable holding its bearer token, never the token; no two producers share one.
- `machines` (list of text): The drawn machines it may write; leave out with `actors` for a producer that only reports runs.
- `actors` (list of text): The actors it may write as.
- `adapter` (text): A run adapter type whose own status labels its Step events carry, read through that adapter's `status_of`.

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

#### [worker_memory.<context>]

- `soft_mb` (whole number, 1 or more): Past this the child is replaced: the old one stops, then a new one starts (the Page API starts its replacement first).
- `hard_mb` (whole number, 1 or more): Past this the child is killed and restarted. Above `soft_mb`.

<!-- config-reference:end -->

## Tracing

The Page API exports a span for each request to a read or write route, but not for a stream, which stays open too long
to be one span. Nothing is exported until the standard OpenTelemetry environment names an endpoint:
`OTEL_EXPORTER_OTLP_ENDPOINT` (or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`) turns it on over OTLP/HTTP, and
`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` and the other `OTEL_*` variables apply as the SDK reads them. The config
file has no tracing setting.

A span is named `<method> <route>` (`GET /api/docs/{id}`) and runs from the request's arrival to the last byte sent.
Its attributes are `http.request.method`, `http.route`, `http.response.status_code`, `starpulse.stream`,
`starpulse.workers_busy` and `starpulse.streams_open`. `starpulse.stream` is true for a request that answers as an event
stream, and Tempo's span metrics carry it as a dimension, so the Latency dashboard and the p95 alert leave streams out of
the request figures; `workers_busy` and `streams_open` are the request workers in use, the request itself included, and
the streams open when it arrived.

Its children are `queue` (the wait for a handler thread), `compute` (the answer built) and `write` (the answer sent),
and a `sql` for each statement the request ran, with the statement's first 500
characters as `db.statement`. A slow read is a TraceQL query, such as `{ span.http.route = "/graphql" && duration > 1s }`.
A `/graphql` span also carries `graphql.operation.name` and `graphql.operation.type` (`query` or `subscription`), bounded as the
request metric's `operation` label is: a name a view declares, else the `root.child` fields selected, else `other`, never a
client-chosen name. One operation's slow traces are `{ span.graphql.operation.name = "task.spend" && duration > 1s }`.

## Scheduler

The scheduler is a switch, a capacity reading, an admission rule and a loop that acts on the rule. The switch is persisted in
the `enabled` column of the history store's `scheduler_settings` row, so it survives a restart, and it starts off. A missing row,
an unreadable store or a malformed value reads as off. The older switch file (`TOGGLE_FILE` in
`scheduler/model/toggle.py`) beside the config is imported once by `starpulse migrate`, keeping its modification
time as the row's `updated_on` (a row the store already holds wins), then renamed to the same name plus `.imported`. An
install that set `[scheduler] state_dir` moves that file from there to beside the config before `starpulse migrate`, or
switches the scheduler on again in StarPulse Admin.

`GET /api/admin` answers any address with every setting the Admin view governs, in the shape of the approved mock's Admin
plus the settings the Autopilot card writes:

```json
{
  "autopilot": false,
  "harness": "claude-code",
  "fullAccounts": false,
  "quietHours": {"start": "22:00", "end": "07:00", "timezone": "America/Phoenix"},
  "sessionCap": null,
  "cpuLimit": 95.0,
  "memoryLimit": null,
  "pauses": {"claude": "2026-09-01T18:00:00Z"},
  "theme": {"pack": "starpulse", "background": "slate", "imported": []},
  "prefs": {"scale": 100, "motion": true, "opensOn": "star-map", "density": "comfortable", "clock": "24"}
}
```

`autopilot` is the switch. `fullAccounts` (default `false`, kept in the history store so it survives a restart) lets a
Claude session start on an account at its usage cap when no account is under it; a live rate-limit hold still marks an
account full, and session-start reads it from this `GET` on each start. `sessionCap`, `cpuLimit` and `memoryLimit` are the Admin overrides, `null` when
`starpulse.toml` sets the value. `pauses` maps each paused harness to when its pause ends; it is read-only, and a `PUT`
naming it is a 400. `prefs` and `theme` are the choices every device draws the page in, held in the one row of the
history store's `ui_preferences` table, so they survive a restart and a new browser starts on them. A row never written reads as the defaults above.
`prefs` holds `scale` (font size in percent, 85 to 150 in steps of 5), `motion`, `opensOn` (what a bare address opens:
`star-map` or `kanban`), `density` (`comfortable` or `compact`) and `clock` (`24` or `12`). `theme` holds `pack` and
`background`, the ids of the chosen color pack and background (built in, or one in `imported`), and `imported`, the packs
(`{id, pack}`) and backgrounds (`{id, name, n}`) an operator imported. A `PUT` with `{"prefs": {"clock": "12"}}` changes only
the fields it names, and so does a `theme` in a `PUT`, with `imported` replaced whole. An unknown value is a 400 and changes nothing.
The scheduler's status is `GET /api/scheduler`, `{position, status}`, and the GraphQL `scheduler` query on `POST /graphql`,
`{ scheduler { position status { ... } } }`; the event stream of `GET /api/scheduler` and the `scheduler` subscription
follow it from `position`, one status for each the scheduler publishes, and every `PUT /api/admin` that changes a
scheduler setting publishes one. `status` holds:

```json
{
  "enabled": false,
  "harness": "claude-code",
  "sampledAt": "2026-09-02T00:00:00.500000Z",
  "dimensions": [{"name": "cpu", "use": 35.0, "limit": 80.0}],
  "inFlight": [{"task": "TASK-1", "title": "First", "model": "standard", "started": "2026-09-01T23:56:40Z", "url": "https://claude.ai/code/session_01"}],
  "next": {"task": "TASK-2", "title": "Second", "verdict": "waits", "reason": "cpu", "priority": "high/low"},
  "pauses": [{"harness": "claude-code", "until": "2026-09-02T10:20:00Z", "reason": "usage limit"}],
  "sessionsByHarness": [{"harness": "claude-code", "use": 1.0, "limit": 3.0}],
  "needsOperator": [{"task": "TASK-3", "title": "Choose the store"}],
  "blockedBy": [{"name": "cpu", "use": 95.0, "limit": 80.0}, {"name": "start-limit", "use": 48, "limit": 48, "count": 3}],
  "gateHistory": [{"at": "2026-09-02T00:00:00.500000Z", "dimensions": [{"name": "cpu", "use": 95.0, "limit": 80.0}], "blockedBy": [{"name": "cpu", "use": 95.0, "limit": 80.0}]}]
}
```

`harness` is the harness the loop starts sessions on (default `claude`); `PUT /api/admin` with `{"harness": "<name>"}` selects another.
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
- `sessions` counts the tasks with an active harness session; with a dispatch loop it counts the selected harness's `inFlight` sessions that are active, so a session stopped between a reply and its next tool result frees its slot.
- `review` sums the `size-N` labels of the tasks in `review_lane`; a task without one counts 3.

`inFlight`, `next`, `pauses` and `needsOperator` come from the dispatch loop, so a server that runs none leaves them out.

- `inFlight` lists every live session holding an In Progress task, oldest first, each with its task, title, agent
  model, start time (ISO 8601) and session address (`url`); it is `[]` when none runs. It includes the
  sessions `POST /api/tasks/{id}/start` or the operator opened, which have no known address (`url` is `""`) and count against the
  default harness's cap; a session is live while its harness machine has an event in the last 30 minutes, active or stopped,
  because every mid-turn reply stops the machine until the next tool result. A task whose assignee session wrote a transcript under `[board] transcripts` in the last 30 minutes is listed too when no harness
  row is on the task (a session opened on another branch keys its events there); it has no `url`, and is not counted against a cap.
- `next` is what the next pass would do, whatever the switch says: the task `decide` ranks first among those that fit, with
  `verdict` `starting` and `reason` `goes next`; when none fits, the top-ranked task with `verdict` `waits` and the first
  dimension it overfits as `reason`. Inside the quiet hours the top-ranked task `waits` with `reason` `quiet hours`,
  whatever room the host has. While a harness pause holds, it `waits` with `reason` `<harness> <pause reason>`, such as `<harness> usage limit`. It is
  `null` before the first sample or with no workable task in the eligible lane. Reading it logs no decision. Its `priority`
  names the Priority matrix cell the task ranked by (`high/low`, or `default`).
- `pauses` lists each harness whose admission is paused until `until` after a usage or credit-limit
  start, with `reason` `usage limit`, or an hour after a start halted on a missing binary, with `reason` `start halted: <the
  refusal, which names the path>`. The key is absent when none are paused.
- `needsOperator` lists the `kind-decide` tasks in the eligible lane, each with its task and title. Admission starts one
  last (see Fit and Order); its session frames the choice and parks for the operator's answer. It is `[]` when there
  are none.
- `blockedBy` lists every gate holding admission back now, each as `{name, use, limit}` for `sessions`, `cpu`, `memory` or
  `review`, in that order (`next.reason` still names the first). While the start service refuses a start with "N of M task
  sessions are live" it adds `{name: "start-limit", use: N, limit: M, count}`, where `count` is the refusals since the
  last accepted start. It is `[]` when nothing holds.
- `gateHistory` is the last 20 gate readings (`at`, `dimensions`, `blockedBy`) the loop kept in its event log, newest
  last. A row is added when the blocking gates change, or five minutes after the last row; the log keeps 100.
  It is the loop's own record and needs no Prometheus.

`PUT /api/admin` with `{"autopilot": true}` or `{"autopilot": false}` sets the switch, and with
`{"quietHours": {"start": "HH:MM", "end": "HH:MM", "timezone": "<IANA zone>"}}` or `{"quietHours": null}` sets or clears
the quiet hours; `{"fullAccounts": true}` or `{"fullAccounts": false}` sets that choice; `{"sessionCap": <whole number above zero>}` or `{"sessionCap": null}` sets or clears the selected
harness's session cap; `{"cpuLimit": <percent above 0, up to 100>}` or `{"memoryLimit": <percent>}` sets, and `null` clears, that
admission limit; a body may carry several. It answers the same body as the `GET`, and a body with anything wrong is a 400
that changes nothing. It answers only the `writers` networks, with 403 elsewhere, and like every write it needs
`Content-Type: application/json`. A `serve` that runs no scheduler, an adapter-kit server, answers 404.

The sampler reads every 60 seconds. The first sample is a baseline; after it, a dimension going from below its limit
to at or over it, or back, logs one `StarPulse scheduler: <dimension> is full|free (<use> of <limit>)` line.

StarPulse Admin's Scheduler card shows it: the switch with **On** or **Paused**, a meter per dimension (amber from
80% of its limit, red past it, dimmed while the switch is off), the next pick as text (its task, title and `starting`
in green or `waits: <reason>` in yellow, or **Nothing eligible**), the count of sessions in flight (the Sessions
dimension's use, or the length of `inFlight` without it), the session cap row, the CPU and memory limit rows, and the quiet hours row. A click on the switch sends the
`PUT` with no dialog, and a refusal shows its reason under the switch. The card reads `next` from the same body when it
carries it, and shows no pick without it. It reads once when Admin opens and follows the `scheduler`
subscription after. A server with no scheduler (404) shows the card with its reason and no controls. The Kanban draws no
scheduler control.

### Session cap

The Scheduler card's **Session cap** row sets the selected harness's cap from StarPulse Admin, over `starpulse.toml`.
`PUT /api/admin {"sessionCap": 12}` keeps 12 for that harness in the history store (a
`session_cap_<harness>` column of `scheduler_settings`, one per harness); `{"sessionCap": null}` clears it, and the config's cap applies again.
Anything but a whole number above zero is a 400 that changes the stored cap not at all. The admission loop reads the
override on every pass and a save wakes it, so a new cap takes effect with no restart; sessions already running past a
lowered cap continue and the admission loop starts nothing new until the count falls under it. The cap bounds only
autopilot admissions: an ad hoc start (`POST /api/tasks/{id}/start`) goes through past it. The override survives a restart. The
sampler's full/free log lines still read the configured limit.

### Capacity limits

The Scheduler card's **CPU limit** and **Memory limit** rows set the two host limits from StarPulse Admin, over
`[scheduler.limits]` in `starpulse.toml`. `PUT /api/admin {"cpuLimit": 95, "memoryLimit": 70}` keeps both in the
history store (the `cpu_limit` and `memory_limit` columns of `scheduler_settings`, one percent per dimension); `null` clears one, and the config's limit
applies again. Anything but a number above 0 and up to 100 is a 400 that changes neither stored limit. The sampler reads
the limit on every call and a save wakes the loop, so the next admission pass judges cpu and memory against the new limit
with no restart, and the sampler's full/free lines follow it. The override survives a restart and a reload; the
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
- **Order.** The admitted tasks go first by tier: `regression` (a stored override), then `bug` (type `bug`), then
  `standard`, then `decide` (kind `decide`); a `blocker` task goes before every tier. Within a tier they go by the
  heaviest Priority weight, then the most open tasks waiting on them directly, then the deepest critical path (the task
  itself plus the longest chain of open tasks waiting on it), the lowest id breaking a tie. The weight is the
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

The `sessions` context owns whether a new session process may start: the `sessions` cap and the `cpu` and `memory`
limits, with the Admin overrides read at each ask. It is asked only where a process would start: a Ready pick, a restart,
a resume or revive of a task with no live session and the launch for an unheld task the operator moved to
`in_progress`. A nudge, a resume into a live session and a lane move ask nothing, so they need no running scheduler.
`cpu` and `memory` refuse at or over their limit; the built-in CPU reading averages the last minute and, after a minute
with no reading, samples one second afresh. A refused start is kept in the `state` bucket's `starts.waiting` entry,
holding no slot; the task actor sends it when a run or a setting changes, and tries one refused for headroom again after
the start bound. A freed slot goes first to the held starts other than the scheduler's picks, the one refused first
first, then to the picks in the scheduler's admission order; a start already being sent keeps its slot.
The operator-move launch stays there until the start service accepts or refuses it, so a restart sends it again. The scheduler leaves a task with a waiting start out of Ready work.

### Dispatch

While the switch is on, the loop calls `decide` and asks Sessions to start the admitted tasks. A task a post-merge QA miss sent back to
`in_progress` (it carries the `regression` label) with no live session counts as eligible-lane work, so it is picked and
ranked first; once its run ends it is held until the task leaves `in_progress`. The loop runs on events, never on a dispatch timer:

- a task enters the eligible lane (or a task there becomes workable), or enters `in_progress` labelled `regression`;
- a harness session stops, or a started task changes;
- the switch turns on;
- the sampler's reading of a dimension crosses its limit;
- the feed's `scheduler` status event of a new sample says the next pick would start: a task's demand can fit a
  dimension's headroom without the dimension ever having reached its limit, so a crossing alone would leave it waiting.
  The loop reads that event from the feed it already subscribes to once per sample.

Each pass starts the first admitted task, then decides again over readings that carry that task's demand, so two tasks that
do not fit together are never both started in one pass. A run holds its capacity from its start until its task leaves
`in_progress`; until the harness reports the session active the loop adds that demand to the sampler's readings itself.
A start that fails (`StartFailedError`) is logged and its task skipped for a backoff of 30 seconds that doubles with
each further failure, up to 30 minutes, unless the refusal names a usage or credit limit: admission for that harness then
pauses until the reset clock the message names (or five hours when it names none), `GET /api/admin` lists it under
`pauses`, the `scheduler` query's status lists it with its reason, and the next pick `waits` with `reason` `<harness> usage limit`. A refusal that names a missing binary
(`the starpulse binary is missing: <path>`, `needs <binary> on PATH`) fails again until the host changes, so it halts
admission for that harness for an hour after the first occurrence: one `ERROR` journal line names the refusal and path, `pauses`
lists it with `reason` `start halted: <refusal>`, and one start tries again when the hour ends. A start that succeeds comments
`Scheduler started <task>: <session address>` on the task; a board that refuses the comment leaves the session started.
The loop keeps a start's time before it sends the start, so a StarPulse restart while the session still launches does
not start the task again inside the 15-minute start cooldown; a failed start drops that time unless its
`StartFailedError` is `unanswered` (a start the service gave no answer to, timed out or unreadable), whose session may
still be launching. A start or resume the service refused with HTTP 400 or 5xx (`StartFailedError.board_fault`: the board's own request or the service failed, not the task) parks the task in Waiting on the `board_fault_deploy` component's `applied` event, so the next such deploy resumes it; with none set, or any other failure parks it in Needs attention. A start or resume refused because another session holds the task (`is held by running session`) parks nothing, since the task is running; a Ready start so refused keeps its cooldown. A start the board or the session-start service did not answer (`did not answer`, or `timed out`) leaves its task Ready for the next admission; any other failed start is handed to the task actor, which moves the task to Needs attention with the reason.

A session starts through `session_start_url` when the config sets it; the loop's request is
`POST <url>/start/<task>?harness=<selected harness>&mode=interactive&by=scheduler`, so the service can brief an unattended session
unlike one an operator opened (an operator's start has no `by`, and the page's `POST /api/tasks/{id}/start` body names `harness` with
`mode` defaulting to `interactive`). With none, the built-in starter runs
`tmux new-session -d -s starpulse-<task> -c <config directory> claude --session-id <uuid> --name <task> "Start <task>"` and
needs `tmux` and `claude` on `PATH`, so a board with no `[scheduler]` table and no `session_start_url` starts a task out of the
box. The task is held by that new session id, and its spend bills there; for Cursor the id is the chat
`cursor-agent create-chat` makes, which the launch then resumes. The built-in starter starts only the configured
`harness`: with another one selected it refuses the start, naming `session_start_url`, and ignores `mode`. The built-in
starter is tmux only and has no multiplexer setting: a board whose sessions run in another
multiplexer (herdr) sets `session_start_url` to a service that starts them there. `start_sessions = false` turns off both, and the
`[bridge] resume` command: the task actor's and the scheduler's starts and resumes are refused naming the key, and the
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

A dependency settles when its task is Done (in the `done` lane, or completed) or archived. Archiving a task keeps every
dependent's link to it. A task whose description declares Start Criteria that name event subjects is left to those events, whatever its dependencies.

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
editor as actor `starpulse/task-actor`. The board must edit tasks, else `serve` refuses to start. The table's keys are `repo`, `owner_source`, `gitmodules` and `branches`. `repo` (`owner/name`) names the board's own repository: its pull
requests read as `PR #N` in a closing comment, every other repository's as its URL. `owner_source` is the `source` prefix of the tasks that own a shared check failure; with it and `repo` set, the `owner_stale` fact (below) reads that repository's `main`. `gitmodules` (a path from beside the config) names the parent's `.gitmodules`: with `repo` set, the actor answers the unfinished work of a task citing pull requests itself, the repositories its Modified Files name (a file under a submodule's path belongs to that submodule, any other to `repo`) with no merged pull request in the store, so a merge spawns no process. `branches` (a glob, `{id}` the task's id in lower case, as `claude/{id}-*`) names a task's pushed branches in `repo`: a task citing no pull request has unfinished work for each such branch the forge reports with commits not on the default branch, read through the `GITHUB_TOKEN` or `GH_TOKEN` the server holds. With no token, no `repo` or no `branches` the actor reports none and nothing fails; it reads no local git state, so commits never pushed are invisible.

The actor reads the `waits` of the Board machine and the transition each wait's event draws, so it moves only along a
move the machine declares. For a task in a state with `waits`, the first fact that holds fires its event:

- `pr_terminal`: every pull request the task cites is merged or closed in the PR store. A merged one is written with its
  merge commit as the proof in the edit's comment. A record that says merged with no merge time (an event's word, not
  a read of GitHub) is not terminal until the store's next read settles it.
- `pr_merged`: `pr_terminal` holds and at least one cited pull request merged, so a task whose every pull request
  closed unmerged stays. A state that parks work for a person may declare `waits: {pr_merged: MERGED}` to close a task
  whose delivery merged while it waited there. In the working lane a merge older than the task's latest entry (a
  reopened task) holds only when the task's `SeedReopened` event (a red post-merge check's reopen) has a `SeedCleared`
  event after it, the reopening check's word that its failure cleared without a change, or when its holder's session settles on a newest comment
  opening `No merge needed:`, the holder's word that the reopen left nothing to fix.
- `pr_closed_unmerged`: `pr_terminal` holds and no cited pull request merged. A state that waits on it moves the task
  to Needs attention, asking whether to redeliver or archive it.
  A task whose comments show an `Operator answer` after the last comment carrying an ask's question is not parked on it
  again (`overdue`, `pr_failing`, `pr_closed_unmerged`); a different question parks it.
  Outside Review it does not hold when each of the task's own closed pull requests was superseded: a dependency, or a
  task citing that pull request, delivered a later one in the same repository that is on `main`.
- `pr_closed_unmerged_complete`: `pr_terminal` holds with no cited pull request merged, every acceptance criterion and
  Definition of Done item is checked or struck through, and a task comment opens `No merge needed:` (the work landed
  elsewhere or needed no merge)
  or a final summary is recorded, so a finished task has nothing to ask. An `Operator answer` after the last ask outranks
  the summary: at the task's session settle the newest one is the statement too, since a session that ended its turn on
  the answer redelivered nothing. An answer whose recorded choice is archive,
  redeliver or wait is not that statement. A checked task with none of these is a rejected change and keeps the
  `pr_closed_unmerged` ask. A state that waits on it may declare an event that closes the task.
- `pr_merged_unfinished`: `pr_merged` holds and the actor finds work the merge leaves (the Modified Files left unmerged, or a pushed branch
  the forge reports, see `branches`), so a task whose planned pull request in another repo never opened does not close. The edit's
  comment names the merge proof and the work left. A state lists it before `pr_merged` and maps it to a move into
  Ready. With none found it never holds. A read that fails
  holds it, with the error as the work left: a task is not closed on a board that cannot say what is unfinished.
- `pr_ready`: the task cites a pull request and any cited one is merged (with a merge time) or open and not a draft.
  After a `pushback` Start Criterion with `needsCommit`, an open one counts only with a head pushed since.
  A delivery run not yet finished (`DELIVER_STARTED` with no `DELIVER_FINISHED`, for at most four hours) holds the
  fact, and so does a `COMMITTED` with no later `PUSHED` or green run: green checks can be an older head's.
  The edit's comment names the ready and merged pull requests as the evidence. In the working lane a pull request
  merged before the task's latest entry to that lane (a post-merge send back) is the shipped work and does not hold
  the fact. A state may declare `waits: {pr_ready: REVIEW}` to move its tasks to Review once a pull request is ready.
  A Review state may map it to a route whose target is Review itself: the task stays in Review.
  A task moved from `review` to its working lane holds, for each pull request it cites, the head it was moved on: an open
  pull request still on that head is the reviewed work, so the fact does not hold for it until a push changes the head
  or the lane changes (the actor remembers it in memory only, so a restart clears it).
- `pr_failing`: any pull request the task cites as its own delivery is open and its checks verdict is `failed`. The comment names the pull requests, then `Blocker:`, `Options:` and a question, and is also the
  task's `## Needs attention` reason. A state may declare `waits: {pr_failing: DEMOTE}`.
- `pr_draft`: any pull request the task cites as its own delivery is open and a draft. A state may declare
  `waits: {pr_draft: SEND_BACK}` to return its tasks to the working lane, which wakes the holder with its next step.
- `pr_conflicting`: any pull request the task cites as its own delivery is open and conflicts with its base. The same
  `SEND_BACK` move serves it.
- `deps_done`: the task has dependencies, every one is Done or Archived (or owns a check failure, by `[board.actor] owner_source`, while `repo`'s `main` passes every required check, in any lane), its description declares no Start Criteria, and, under
  `[release] settle = "pin-bump"`, every dependency's pin bump has merged (the rule in Release).
- `deps_done_with_pr`: `deps_done` holds and `pr_ready` holds (the task cites a ready or merged pull request). A state lists it before `deps_done` to
  return a task that has a delivery to another lane than the one a task without one returns to.
- `deps_done_unasked`: `deps_done` holds, the task has at least one dependency, it stores no ask, and a dependency reached `Done` after the task entered the lane. A state that
  holds the operator's questions maps it to a resume, so a task parked there on a blocker since Done is not stranded.
- `deps_unresolved`: a dependency is not Done.
- While a turn is open the actor holds every move it derives into the attention lane, the operator's own apart, and derives the task again when a settle or the session's end closes the turn. A turn a blocking Stop hook never lets end holds nothing: its task parks. A task in the attention lane with an unanswered question stays there while its holder works: only the operator's answer or move takes it out. The one exception is the ask of a start that failed: once the holder is at work it needs no answer, so the actor clears it and moves the task to In Progress.
- `answer_recorded`: the task's `operator_answer` criterion is met by a recorded answer (`board_answer`; its citation is not checked against any transcript), and its
  comments read. A section the task already left the attention lane with holds it no more, so an operator's drag back
  stays; a new ask or a new answer holds it again. After the move the actor wakes a holder whose session still runs or cannot be read, and asks for a session through the `resume` start for a holder that ended, unless an open incident
  covers the task. An answer the holder's own session recorded, or one citing it as `<harness>:<session>#<turn>`, wakes nobody while that session's turn is open. When the session settles with the move unheard, the settle resumes it as any idle holder.
- `owner_stale`: the task's `source` starts with `[board.actor] owner_source`, no open task lists it in `dependencies`, and `repo`'s `main` passes every required check (`MainGreen`: the head commit's required checks roll up to passed; a pass is cached per commit, any other read is retried after 60 seconds, and a failed read reads as not green). A red or pending `main` closes nothing, because the check logs do not say which failure signature `main` still hits. A Ready state maps it to `CLOSE`, and the closing note names the green commit.
- `criteria_met`: an event the task is parked on arrived (below) and no dependency is open.
- `overdue`: a Waiting task is past its service level expectation, which the lane's state declares as
  `sle: {days, grace_days}` (default 7 and 2): `days` from the lane's `entered` time, or `grace_days` past the latest
  `expect_by` its Start Criteria declare (an ISO date or timestamp; one with no zone is UTC).
  A task gated only on dependencies is exempt while every open dependency is in the working or review lane. A state
  lists it last, so a gate that holds wins, and maps it to a move into the attention lane; the actor sets the task's
  ask to the age, the SLE and the gate, the blocker, the options and the question the operator answers. The gate names the open
  dependencies and Start Criteria, else the pin; a task nothing gates is not parked, as `deps_done`
  releases it. A lane that waits on it also gets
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
`criteria_met` event on the first event, of any of the task's subjects, that the bridge publishes for a machine event.
When a task enters Waiting, the actor reads each subject's latest event from the log (`latest`) and counts the subject
heard only when that event was recorded at or after the park, so an event that raced the park releases at once and one
from before it never does; an entry that sets `accept_met: true` accepts an event of any age. A pull request's events
are the exception: the latest read is the pull store's row (`MERGED`, or the head's rollup), a standing state, so a
pull request already merged or green releases the park at once whenever it did. An alert subject's rule
matches the published one whatever its case and punctuation, so a wait spelled `disk-full` is released by the rule
titled `Disk Full`; a uid that differs from its title by more than that names no published rule. With `[board] alert_rules`
set, a park on an alert subject no declared rule publishes is refused and writes nothing, naming the published subject when
one spells alike. The key names a Grafana alerting provisioning file (`groups[].rules[].title`), from beside the config; a
named file that does not exist is refused at load, and unset accepts any rule name. A subject the log cannot answer is
refused at the park, as is one whose alert, deploy component or job has never recorded an event, or whose pull request the pull store does not hold:
it may never release. A
restart rebuilds the index from the records.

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

A park that names `TASK-X#K` records the criterion the dependent needs (`dependency_needs`). A dependee's state change or
a criterion it checks re-derives its dependents. Once every criterion a dependent needs of an open dependency is checked,
that dependency counts as met: `deps_done` fires, and the release is one write that drops the dependency and its needs and
comments `Stale dependency TASK-X`. A lint refusal of the release is commented once on the task (a comment-only edit skips
the board's guards, so the comment lands) and the actor retries when the lint record changes.

A move from Waiting to Ready, Review or the working lane makes the task actor wake the task itself: a Review or working-lane task gets
its session from the session-start service, which reuses the live one or starts one on the task's profile. For the working lane, a start's return does not prove a session
started: when 300 s pass with no `SESSION_STARTED` and no session at work, the actor resumes the task again, whatever work is left (a start that fails because the board did
not answer, timed out, is still starting or did not record the claim is answered the same way; any other failure parks the task instead). A task In Progress whose holder
settles (the harness machine's `SESSION_SETTLED`, from the session's Stop hook, which carries the turn's `background_tasks`) is judged by the actor: a settle that lists a running background task,
whose holder's transcript shows a command moved to the background and not yet exited (a settle's list may be lost, or
never sent), or that leaves a delivery or lens running is a wait, and the next settle decides. Otherwise the actor nudges the holder in place with the time and its next step (the recorded Review refusal, else its open phase
and state, then each open criterion; the time keeps a step that is due again from reading as words the session already received), once per progress (a phase or submachine event, a new pull request head, or a criterion resolved). The next idle settle with no progress since moves the task to
Needs attention, with no restart in between and its session kept; the reason names the nudge, when it was sent and that no progress followed. Only a dispatched session that never
starts gets one `resume` restart, once Sessions has room for it, before its task moves to Needs attention. A holder with no live session is resumed instead of nudged; a resume the
session-start service refuses moves the task to Needs attention at once. A holder that settled while the task actor was down is treated as settling when the actor has indexed its tasks,
unless a later harness event for the task shows it started again.
On a board that declares a `phase_machine`, two parks bound a phase whatever its holder does. A task still In Progress, unfrozen and with no park of its holder's own in flight, whose phase machine
has had no phase-final event (a move to another state; a wake's self-loop is none) for 6 hours since that move or the start of its working visit moves to Needs attention naming the phase and
when it began. A holder resumed 3 times in one phase with no phase-final event moves the task to Needs attention on its next loss, however much submachine progress each session made; a
resume after a host boot does not count.
A move the board refuses by a rule or guard (an open review thread, a conflict, an unchecked criterion) tells the task's holder when its session is alive and moves the task to Needs attention with the refusal when none is (the row's other effects run only after a move lands). A refused move to Review publishes the `in-progress` machine event `REVIEW_REFUSED` once (reason and, with an own pull request, its `head` in its data, so `task.<id>.review_refused` on the NATS bridge), until the task's facts change, so the holder is told why a ready pull request did not reach Review. A move from Review back to the working lane runs the board's `returned` command the same way, so a board can wake the session that delivered a pull request that turned draft or conflicting. A move to an archived lane runs the board's `archived` command once the same way, so a board can close the pull requests the archived task leaves open. A move to Done runs the board's `closed` command once the same way, so a board can file what follows the close, such as a
check that waits on time after the merge. A command that exits nonzero is logged; the move stands.

A task the board itself strands, rather than one waiting on an operator's choice, goes to Needs attention with the failure as its reason, and the actor files no task and carries on with the others. The stranding cases are a start the scheduler could not make, a session that no
session can resume, a session that keeps ending after its one resume, a holder's nudge that fails, and a task that left
Waiting with no session started. The ask of a park for no progress, a holder still idle after its one nudge or a session that keeps ending after its one resume, gives way to a wait: an unfinished dependency or an incident join moves the task to Waiting and drops the ask, and a task whose criteria now close it with no pull request moves to Done and drops it too, while an ask a session or the operator raised keeps waiting for its answer. A session's end is no second loss when it is the stop of a restart: each restart route keeps a checkpoint for the task before it stops the holder, and withdraws it when the stop fails. The `Restart checkpoint` comment is the resumed session's handover and no program reads it, so a later comment changes nothing. From the kept checkpoint until the resumed session starts, the actor starts no session of its own for the task, a policy's `start_session` included, and a start that fails parks nothing; a checkpoint whose stop is never heard holds a resume only for the 300-second start bound. Neither does a start that fails while the task's holder runs and is at work. The ask of a task parked for a session that could not start is cleared, and the task returns to the working lane, as soon as its holder reports work (a prompt or a tool use; a dispatch alone is none). A dispatch whose session reports no start within the 300-second start bound is restarted once, then reported as never started; a session that sent an OTel record since the dispatch is at work, as one that claims its task mid-turn reports no start, and gets neither. A resume or restart the board or the session-start service did not answer (`did not
answer`, `timed out`) strands nothing: it runs again once the 300-second start bound has passed, unless a session started
meanwhile.

A write the board refuses is logged and counted, and is not retried until the task's facts change or a policy is
written; a restart alone retries no refused move. A refused Board phase exit is not marked sent, so the next start sends
it again. Checking the last
Definition of Done item of a task (`definition_of_done` in its record) is such a change, so a Done move a guard refused
for an unchecked item is tried again. A refused move to Done with a live holder is also commented on the task as
`Held from Done: <reason>` and publishes `DONE_REFUSED` once per reason (`task.<id>.done_refused`, reason in its data): a retry whose
`Held from Done` comment the task already holds writes and wakes nothing. The first wake keeps the task from sitting in its lane unread. A refused move into any other lane
is commented `Move refused: <reason>` and woken on `REVIEW_REFUSED` the same way. A task with no live holder whose move a rule or guard refuses
(a release to Ready that a declared guard refuses, a Review move a merged Ready task is kept out of) goes to Needs attention with the refusal,
through the same `ACTOR_FAULT` event as the faults below. A step that raises (a fact read, a comment read), a move with no route or into a closed
lane, and a write the board refuses for any other reason (a locked database is not a fault, and a rule's refusal is told to a live holder first)
park the task in Needs attention through the `ACTOR_FAULT` event, legal from every open lane and written only by
`starpulse/task-actor`. The reason opens `Task actor fault: <step>: <error>` and the log line at ERROR names the task, step and error;
the line under it tells the operator to fix the cause and move the task back to In Progress.
A task already in Needs attention keeps its lane and gets both lines ahead of its earlier text. The board draws an `actor error`
chip on the card of a task whose reason opens so. A fault is written once and never retried on a clock or health event; a
failed board write of it is logged and counted in `starpulse_task_actor_refusals_total`. A fault whose lane the machine draws no event into its attention state from (the event is `ACTOR_FAULT` when the machine names it, else the first one into the attention role's state), a refused fault write, and a refused park into Needs attention leave the task in its lane and publish `ACTOR_FAULT_UNMOVED` on the engine's one-state `task-actor` machine, keyed by the task, with the failure as `reason`, kept in the task's history. `GET /metrics` carries:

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
  out, one the board had refused (it waited on a repair), or a reopened task moved again on the same merge. The pulls consumer claims such a delivery ahead of every older pending one, and hands it to the actor as soon as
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
  while nothing changes. The actor nudges an idle holder once, then parks the task.
- `starpulse_task_actor_hook_since_timestamp_seconds`: when the oldest call still queued or running on the actor's hook
  queue (such as a holder nudge, pin or end, or a release or send-back wake) was queued; 0 when none. A closed-lane end
  handed to its own end threads is not counted. The `starpulse-hook-queue-wait` rule notifies when that is over 600
  seconds ago for 5 minutes.

A hold or flag comment lists the first three reasons and a count of the rest, and is clipped to 4000 characters
(`COMMENT_CAP`), so a failed probe of hundreds of references does not write a 26 KB comment.

Each move the actor writes names `starpulse/task-actor` on its `board:lanes` entry: the Delivery worker records the lane
change when it writes it, in the history and the log in one transaction, and the file scan that places the change
later finds the lane recorded. The same holds for every write `serve` makes on the native board, under the request's
actor. A change no such write recorded (a file edited by hand, a write that does not say the lane it
set) is recorded at its placement as `external`.

With [`alert_owner_prefix`](#settings-reference) set, `GET /metrics` also carries `starpulse_alert_owner_task{alert,task,lane}`, the
seconds since each open task was created, one series per label `<prefix><alert>` the task carries. A task in the done lane or archived has no series, so the
`task` label is bounded by what is open now.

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
  the task query's `record`) except an In Progress task, which keeps both live; an active task keeps its `moves` inline; a Done task is a slim dot (`id`, `title`, `state`, `model`, `labels`, `milestone`, `created`, `entered`), here and in
  the `task` delta that moves it, for the Star Map's black hole and the counts (`done_dot` in `board/model/feed/views.py`);
- every other flow names its states and events once in `names`, and each task's `trail` is points `[state, event, dt]`
  indexing it (a sourced machine's step adds its `id` as a fourth member): `dt` is the whole milliseconds since the step
  before, the epoch for the first. A `move` delta carries `names` for its own agent's trail, which the page interns into
  the flow's. A step's `data` is not sent (`_interned` in `views/model/encoding.py`);
- `archived_today` counts the tasks archived since local midnight by `archived_on`, the time of a task's last `Archived` event
  (one range of `ix_tasks_archived_on`, `archived_since`), never `updated_on`, which any later write
  to an archived task moves; an archived
  `task` delta carries the new number;
- `settled` keeps the tasks created or settled in the last 24 h, and `milestone_done` (`{milestone: count}`)
  counts every settled completed task by milestone;
- the clients read `/api/jobs`, the task query and the routes above, and a verb that needs a task's description or
  criteria reads the task query's `record`.

The task query reads the cold done tasks, page by page: `tasks(filter: {archived: true}, offset, limit)` pages the archived tasks
newest first from one range of `ix_tasks_archived_on`, and `doneWithinDays` keeps the Done ones that entered a done lane
in that many days. Task search by meaning is memory-search's (`POST /tasks/search`), not the task query's. A Done task is dated by its `entered` and `created`, never `updated_on`. A cold task has no
`moves`, so moving it is a 409; `task show` and the held stream read it whole through its record.

## Machine rows

The machines entered from an open machine (the In Progress one at the top) are its rows, newest activity first: a row is
as recent as the newest task of the machine and every machine nested below it, ties break by name, and a machine with no
task comes last. The snapshot's `flows` carries every machine and its ties, so the page draws every row from it and
pages nothing. A machine's **ties** are declared (a `submachines` link on another machine's state) or a DAG launch; a
machine is nested only where a file declares it. Each machine file declares its `type` and `parents`, and the loader
refuses a file whose `parents` differ from the machines whose `submachines` name it. `GET /api/machines` and
`GET /api/machines/{name}` show that config.

The page scrolls the rows under the fixed top by the wheel, Page Up and Page Down, the arrow keys, Home and End and a
draggable thumb, with `↑ back to newest` once scrolled; the rows are drawn only while in view. The 24 h strip under the rows draws a tick per
entry, coloured by the state it was entered from (amber for a workflow launch), shades the rows in view as one
stretch, and a click on a tick scrolls to its row. A click on a state of the top scrolls to the first machine it
opens and picks it out; Escape steps back from the card, then the picked row, then the scroll to newest. A click on a task pins it and narrows the rows and the strip to
the machines it holds a session in (`N machines holding <task>`); closing its card restores every row.

## First install

`starpulse init [--dir DIR] [--harness claude-code]` scaffolds a first install: `starpulse.toml` (a native `[board]` with
one `[[board.guards]]` rule, a `[board.actor]` table, a `[scheduler]` table and a `[[producers]]` entry reading `STARPULSE_TOKEN`), `board.yaml`
(five States, every role declared; a created Task waits in Backlog, which `POST /api/tasks/{id}/start` takes a session from, and the task actor pins it) and the harness's telemetry settings (`.claude/settings.json`). It never writes a
token, and writes nothing, naming the file on stderr and exiting 1, when any of the files exists.
