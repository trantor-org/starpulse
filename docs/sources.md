# Connect sources

Each source moves tasks or runs through a machine on the page: agent sessions, scheduler runs, pull requests.

## Show your Claude Code sessions

`starpulse serve` takes Claude Code's log export itself when the `claude_code` adapter is enabled (`host`, `redactor`,
set through the Admin API or `starpulse init --adapter claude_code`; see [Adapters](serving.md#adapters)): the routes are
on its intake receiver, on the `github` adapter's port or else 4318, and no second process or unit is needed. The
[quick start](../README.md#quick-start) enables it. Start Claude Code with its log export pointed there:

```sh
claude --settings '{"env": {
  "CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_LOGS_EXPORTER": "otlp", "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
  "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318", "OTEL_LOG_TOOL_DETAILS": "1",
  "OTEL_RESOURCE_ATTRIBUTES": "vcs.ref.head.name='"$(git branch --show-current)"'"}}'
```

A launch also appends `claude_code.entrypoint=<cli|sdk-cli>` to `OTEL_RESOURCE_ATTRIBUTES` to name how it started. StarPulse copies it onto each signal and into the `entrypoint` field of session rows, beside
`first_request_tokens`, the prompt tokens (input, cache read and cache write) of the session's first main-thread request, null when it made none. A session whose launch sets no entrypoint, such as a Desktop one, has it empty.

A row's `role` is the furthest of the `[analytics]` table's `phases` (skills in lifecycle order) the session loaded on its task, `other` when it loaded none or none are declared, and its `agents` sum each subagent type's tokens (the `agent` of a side request that names one), so spend reads per phase and per qa lens.

A launcher of your own can append `starpulse.session=<the id it gave the session>` to `OTEL_RESOURCE_ATTRIBUTES`. Claude
Code gives a session a new id on `/branch` or `/clear`; the receiver then links the new id to the task the given id is
bound to.

A run that helps on a task without holding it, such as a scripted `claude -p`, appends
`starpulse.spend_task=<task key>`. Its spend counts on that task, in the phase the task is in at the time of each
request, and no step of it is marked as building or as the session's opening step. The run does not become the holder and is not listed under the holder, whatever
`starpulse.session` it inherited, so the holder resumes its own conversation. A session already bound to a task ignores
the attribute and keeps billing its own task, but a new id it gets from `/branch` or `/clear` is not linked to that task, because a resource carrying the attribute has its `starpulse.session` dropped. A key the board does not hold counts nowhere, and unset (the default) changes nothing.

An eval or judge run that is not work names itself by appending `<eval_attribute>=<purpose>` to `OTEL_RESOURCE_ATTRIBUTES`, the attribute the `[analytics]` table's `eval_attribute` names (with none, no run is an eval).
StarPulse copies the purpose onto each signal and into the `eval` field of session and step rows, and the trace-cluster
view leaves those sessions out.

Pass the variables through `--settings`, not the shell: an `env` block in your user-level `settings.json` overrides
`OTEL_*` variables set in the shell, so a shell export can leave a session exporting somewhere else. The session
moves the task the board bound it to when it dispatched it; a session the board never dispatched is keyed by its
session id, and no branch or command names its task.

The receiver decodes each export but publishes only which session moved, on which event and when; prompt,
reply and tool text is never stored.

## Know whether a session runs

StarPulse opens no session file on its own disk, and reads no process id from one. What neither a session's hooks nor its
account's adapter tells, it does not answer. Two sources say what runs:

- **Whether the session runs** comes from what opened it. The account's multiplexer adapter answers for a session it
  opened. For any other Claude Code session, Claude Code's own listing does (`claude agents --json`, run on StarPulse's
  machine with the config directory it runs with). Where that lists none, StarPulse asks the listing on the machine of the session's
  account, and counts the session as running if that machine cannot be read: delivery to the session, the removal of its
  registration, and the task actor's holder check, restarts and policy actions all do. With no adapter having opened it,
  nothing stops it there, so a stop or restart of it is refused. The listing takes about 0.4 s of CPU, so nothing asks it on a timer, and the questions
  of one second share an answer. While Claude Code does not answer, a session counts as running. A machine without
  `claude` runs none. StarPulse has no listing for a Cursor or Grok session, so one no adapter opened runs while its
  account's machine, read through the adapter, shows its transcript written in the last 10 minutes; a bound one whose
  machine cannot be read counts as running. With no account that names an adapter it counts as not running, so it cannot
  claim a new task, and another session can take the task it holds.
- **Whether a turn runs** comes from the session's hooks alone: `UserPromptSubmit` opens one and `Stop` settles it.
  A card's working or idle state, and since when, is what they last told. No hook tells of a turn the user interrupted,
  so that turn reads as running until the next hook. A restart asked for after an interrupt waits until the session is
  sent another message and that turn ends. An answer to a session its user stopped is the one exception: it reads the
  stop from the transcript, on the machine and by the way [a session's tool calls](#read-a-sessions-tool-calls) are
  read, so it is submitted at once. While that machine cannot be read, or a session that only its account's adapter
  reaches has a background command running, the answer goes to the session's inbox.

A session that ends without a hook, by a kill, a crash or its machine stopping, is ended by what opened it, and its turn
with it. herdr tells StarPulse of the end at once. An SSH account, and a session no adapter opened, are asked when the
bridge handles an event of any task or session and when a session posts its inbox, as it does at each prompt and stop,
at most once every 30 seconds. A session no check has seen yet is checked at once, as its end can be told only after it
was seen running, and so is every session when an account comes back. No check runs once every registered session has
told its end. So such an end is told at the latest at the first event or inbox post at least 30 seconds after the last
check, and on a board where nothing happens it waits for the next one.

A session no adapter opened is looked for on the machine of the account that ran it, and when StarPulse cannot tell
which, on each account that names an adapter, for the one that holds its transcript. StarPulse runs Claude Code's
listing there and reads the transcript's age there, through the adapter, so a session that ended while StarPulse was
down is told ended after the start. While the machine cannot be read the session is not ended, and is
asked again. When a transcript was written, and a read of it that failed, are kept 30 seconds, and a machine that runs
no command is waited on once in that time for all its sessions. On an account that names no adapter, StarPulse reads no transcript to tell an end: such a session that
ends while StarPulse is down stays shown as running.

## Read a session's tool calls

The MCP tool `board_session_records` answers a Claude Code session's transcript records, each tool call's input and
result among them, grouped by the task each belongs to. The files are read when asked, and no record is stored.

- A session is read on its account's machine, through the adapter, from `CLAUDE_CONFIG_DIR` (the account's `env`, else
  that machine's own), else `~/.claude`. That machine needs `sh`, `tail`, `head`, `tr` and `base64`. A large transcript
  is read in pieces and answered whole. A machine that cannot be read answers the reason, not an empty list.
- A session that no account with an adapter holds is not found.

## See what a session's files say

A Claude Code session's terminal halt, last message and background commands come from its transcript, and whether a
Cursor or Grok session's turn or background helper has ended comes from its harness's files. StarPulse reads them on the
machine of the session's account, through that account's multiplexer adapter, and looks for a session no adapter opened
on each account that names one. That machine needs `sh`, `ls`, `tail`, `grep`, `stat`, `base64` and `tr`. With no such
account there is no halt, last message or background command to show, and a Cursor or Grok session is not resumed.

- A halt is read once as each turn settles. While the machine cannot be read, it is read again later, for a report over
  the API and a `Stop` export alike.
- A card never waits for its last message: it shows the one last read, none before the first, and is sent again when a
  read finds another. One is read as a turn starts or ends, else at most every 30 seconds, and none is shown once a read
  fails.
- Background commands are read when the task actor asks whether a silent holder still works.
- In the session list, a session's last turn is what its hooks said: the newest start of a working one, else the last
  end.

## Fold what each session did

The same receiver also reads each Claude Code export for what a session did, and the server folds each batch into
per-session rows as it arrives (the `skill_cost` follower counts them into the session series on `/metrics`; no route serves them).

A session is one harness session id. All its steps belong to the task the board dispatched it on (its first
dispatch), including those folded before the dispatch landed that later exports bill again; a session the board never
dispatched has none.

What the server keeps of a session is its ledger (the settled tail and the state the folds resume from), a key of the
`ledgers` JetStream bucket that the OTel intake's `session-ledger` consumer advances as each batch of its signals arrives, and two
results it holds for the series:

- `calls`: what the session series count: the main thread's tool calls per activity and the prompt tokens of its first
  main request that held any.
- `cost`: one row per task and skill of its model requests: the requests, a subagent's, the wasted ones, the seconds and
  the peak context.
- `spend`: the running token totals of each Stay of a task and its compactions; `GET /api/v1/spend` with `view=FULL`
  groups them by phase.

A turn is the signals that share a Claude Code `prompt.id`. A prompt is labelled `injected` when its opening
matches an `injected_openings` prefix and `human` otherwise; with an `[analytics.labeller]` configured, a `human`
Claude Code prompt's text is also sent to that typed-decision endpoint, which names its intent (one of the table's
`criteria`, else `unsure`). The label is kept on the prompt signal and the text never is. An endpoint that is
unreachable, slower than its `timeout` (default 2 s) or answers nothing usable leaves the label empty and ingest goes
on.

What an export cannot say is absent rather than guessed: Claude Code exports no user interrupt.
A signal at or before its session's settled cut is dropped, and a session in flight when the folds started advancing
at ingest begins from its first later signal. No signal is kept: the server folds each batch into the rows above and
holds nothing to refold, and the folds table has no prune, so it grows with the sessions.

One signal is one step of the record the steps-per-clean-completion ledger counts: a `request` is one model call, with
its model, effort, duration and the four token counts, and a `compaction` names its trigger. Two fields say whose step
it was and whether to count it, and a third holds a command:
- `agent`: the subagent that made a `request` or `tool` step, from the export's `agent.name` or, for Claude Code, its
  `query_source` when that names a subagent. Empty for the main thread. A
  subagent's steps carry the parent's session id, so they count toward the task that spawned it.
- `captured`: false for a stored signal of a harness the ledger does not cover, so a ranking leaves it out.
- `command`: a Claude Code shell result's command, empty otherwise. A heredoc body is first replaced by
  `[heredoc length=<bytes> sha256=<hex>]`. With `--redactor MODULE:FUNCTION` the function filters that text, which is
  kept, and a function that raises keeps no command. Without a redactor only `sha256:<hex>` of that text is kept: a
  repeated command is still told apart, and no command text is stored. No
  exit status is stored, because the export carries none; `ok` is the result's `success` and `seconds` its duration.

## Report each task's spend by phase

Each of the `phases` of `GET /api/v1/spend` (`view=FULL`) is one phase of one task, drawn from the running
token totals each of the task's Stays holds (a subagent's steps counted to its task, a session billed to a task from its
first request, an uncaptured session left out); there is none for a task with no spend in the window, and an instance that
receives no telemetry answers 501. The record names its task (`taskId`, `key`), `kind` and `size` (the board labels
`kind-<kind>` and `size-<n>`, null when it has none) and `sessions`, the sessions bound to the task. Each phase holds:

- `phase`: `setup`, `discovery`, `implement`, `qa`, `deliver` or `review_fix`. `setup` is what was spent before the
  WORKTREE_READY of the task's `build` rows, plus each session's opening step (its first main-thread request, which writes its base
  context), a later or fresh session's included, counted in no other phase; `discovery` is those rows' `discovery` Stays (a task with no `build` rows has neither), from WORKTREE_READY to the first
  edit; `qa`, `deliver` and `review_fix` are the in-progress machine's Stays of those states; `implement` is the rest of
  what the board machine's Stays hold, rework after review included, all of a task with no WORKTREE_READY, and the fixes
  a qa round that ended `advised` asked for: what `deliver` holds from the round's end until the deliver machine first
  moves to a state after `start`, its first gate. A phase with no step, no compaction and no tokens is not reported.
  In the `qa` Stays, `qa` keeps the reviewers' steps and the main session's work of running a round; building is
  `implement`. A round runs from a subagent launch until the next edit, so the main session's steps before the first
  launch, and from an edit until the next launch, are building, and a rejected call is no edit. So are all the steps of
  a subagent that is no reviewer. `reviewers` under `[analytics]` lists the reviewers' names as shell-style patterns, as
  `reviewers = ["code-reviewer", "judge-*"]`; it is read at start and does not recount stored spend. With none
  listed, every subagent's steps stay `qa`, so review may read too high and is never hidden. An export that hides a
  subagent's name calls it `custom`, and its steps stay `qa`; Claude Code sends the name with `OTEL_LOG_TOOL_DETAILS`
  on.
- `steps`: model requests, a subagent's included.
- `input`, `output`, `cacheRead`, `cacheWrite`: the phase's tokens. `wte` weighs them as the provider prices them
  against one uncached input token of the model that used them: an output token 5, or 3 on Grok 4.7; a cache read 0.025
  on Fable and Mythos 5.1 and 5.2, 0.05 on Opus and Sonnet 5.5 and 5.6, 0.25 on Grok 4.7, 0.4 on Composer 2.5, else
  0.1; a cache write 1.25 when kept five minutes and 2 when kept one hour. A subagent's and a background call's are kept
  five minutes. An export names no lifetime, so the main thread's is taken as one hour unless the request's cost is its
  five-minute price at the model's list price per million uncached input tokens: $15 on Opus 4 and 4.1, $10 on Fable
  and Mythos 5 and 5.1, $8 on Fable and Mythos 5.2, $5 on Opus 4.5 to 4.8 and 5, $4 on Opus 5.5 and 5.6, $3 on Sonnet
  4, 4.5 and 4.6, $2 on Sonnet 5, 5.5 and 5.6, $1 on Haiku 4.5, and $0.10 or $0.50 on Haiku 5.5. A request with no
  cost, one billed any other amount (a surcharge, a changed price) or one of another model counts as one hour, so its
  five-minute write reads high. Past figures are estimates: migrating a store infers how long its earlier cache writes
  were kept. An opening step's writes count as one hour. A stored row's other writes count as five minutes when no
  session on the task ran its model and effort, 70% as one hour when one did, and 50% as one hour when no session on the
  task has a recorded model.
- `compactions`: the compactions that fell in the phase. `models`: the models used. `backgroundModels`: the `models` every request of which was a background call, one Claude Code makes beside the work with no subagent behind it (a prompt suggestion, a session title); they stay counted in `steps`, the tokens and `wte`, and the task view's Spend section names them apart, as `background:`. A request recorded before the count was kept reads as no background call.
- `phaseNormWte`: the median `wte` of the tasks of its kind and size that
  ran this phase mostly on the same `<model>-<effort>` (the pair that spent the most `wte`, each `unknown` when the harness
  recorded none); a pair with under 5 such tasks falls back to the kind and size cell, and null under 5 there. A task as
  a whole is recorded under the pair that spent the most building `wte` (not its reviewers'), else, with no building
  spend, the one whose phases sum the most.
  `normProfile`: the pair of the cell used, `mixed` for the fallback pooling every pair, null with no norm. `phaseAboveNorm`: `wte` is over 3 times it. The record's `wte` is the sum over its phases, and its `normWte` the sum
  of `phaseNormWte` over the phases the task ran (null when any is null), so a task that ran qa is weighed against
  peers' qa; a task that ran neither qa nor deliver takes its cell's median whole-task `wte` instead. `normRatio` is `wte` over `normWte`. A task
  holding tokens under no step, as a Cursor turn's are, is in no norm or step median; its own figures hold all of it.
  A phase of such turns alone is never `phaseAboveNorm`, and a qa or deliver one leaves `normWte` the whole-task median.
- `overcounted`: true when two of the task's events before `[analytics] counted_once_since` hold spend. Until an
  install reaches that time's fix, a model call is stored once per machine tracking the task, so `steps`, the tokens and
  `wte` read high; the stored rows are left as written. Set the key to when this install upgraded; without it no task is
  marked. The task view's Spend section says "reads high". The norms and the `starpulse_slice_*` metrics carry no mark.

The norm ratio and the size goal reach `/metrics` as these series. A task is counted once, at its first settle, with the spend
and norm it had then, and never revised; an `overcounted` task and a task with no spend add to none of them.

- `starpulse_slice_norm_ratio{profile,kind,size}`: a histogram of `wte` ÷ `normWte`, buckets 1, 1.5, 2, 3, 5, 10 and +Inf, so
  the share at 2× or 3× is exact. A task with no norm is not observed.
- `starpulse_slice_goal_ratio{size}`: a histogram of `wte` ÷ the size's goal, buckets 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 5
  and +Inf; its `le="1"` bucket is the share at or under goal. A size with no goal is not observed.
- `starpulse_size_goal_wte{size}`: each `[analytics] size_goal_wte` amount (read at start; a fixed amount the operator sets,
  never derived from the norm or a rolling statistic).

No series names a task. `GET /api/v1/spend` answers each finished task's record: its norm ratio, steps ratio (steps
over the median of its cell's tasks of the same profile), weighted tokens per step ratio, `wte` and steps, weighed
against the norm its cell has now.

```toml
[analytics]
size_goal_wte = { 1 = 250000, 2 = 600000, 3 = 1000000, 5 = 2250000, 8 = 5000000 }
```

Blind spot: a task with no WORKTREE_READY has only its sessions' opening steps in `setup`; the rest of the work
before its first edit reads as `implement`. A task with no labels has no norm. A finished `batch-umbrella` task (nothing files one now) is in no norm cell, so its fixed size-8 label leaves size 8's norm to the tasks that do
one job (90 of 116 size 8 execute tasks in 192 hours, median 1.29 M WTE against 3.81 M for the other 26, above size 5's
2.72 M). It has no norm of its own, and `no_norm_reason` reads "no kind or size" for it. The per-member norm and the `members` record are gone; the
event log still holds the `members` an older Event wrote, which the fold skips.

## Time each command

Each tool call's seconds are also the series `starpulse_command_seconds_{count,sum}{harness,command}`, so a test or lint run
is told apart from other tool time. `command` is the first name of `[analytics] commands` the call ran: a program a shell
command runs (`run-tests`, past wrappers such as `uv run`), for `command_runner` its first operand (`acme lint`, past
flags), or the `name` a `command_run` call gave. Any other call is labelled by its tool, an MCP tool by its server alone, which keeps the labels few. A
shell call that ran several is counted once, under the first. A `command_run` call and an MCP server are named only with
`OTEL_LOG_TOOL_DETAILS` on.

```toml
[analytics]
command_runner = "acme"
commands = ["lint", "run-tests", "check"]
```

## Group recurring work

The same signals say what each session did, not only how long it took. A tool call is lifted to *activities* with no
argument, so work recurs across sessions: a non-shell tool is its bare name (an MCP call Claude Code reports as
`mcp_tool` takes it from `tool_parameters.mcp_tool_name`); a shell call is each statement's leading
command, as `git status`, `gh pr view`, `make test`, `bin/<script>`, `ssh <user@host>`, `shell_read`, `shell_search`,
its binary name or `shell_other`. An export that carries no command (`OTEL_LOG_TOOL_DETAILS` off) leaves a shell call
as its tool name. Claude Code caps each `tool_input` string over 512 characters, so a shell call reads its command from
`tool_parameters.full_command`, which is whole, and falls back to `tool_input`. `uv run` is unwrapped through its flags,
including the directory after `--project` or `--directory`. The path a file tool read or wrote is kept raw and cut at read time to an *area*, its first two
components below an `[analytics]` root. A session the board never dispatched has steps with no task, unless its export names `starpulse.spend_task`.

A session's fold counts them as each skill case ends, in `starpulse_skill_cases_total{skill,outcome}`,
`starpulse_skill_case_seconds{skill}`, `starpulse_skill_case_activities{skill}` and
`starpulse_skill_activity_total{skill,activity}`; no row of a case is kept.

## Take GitHub webhook deliveries

Enabling the `github` adapter (settings `secret_env`, `organisation` or `repositories`, `max_body_bytes`, `host`, `port`,
`reconcile_token_env`, `external_consumers`, `head_checks`, `summary_checks`; see [Adapters](serving.md#adapters)) makes `serve` run the shared intake receiver for a GitHub
App's webhook, in the `pulls` child beside the task actor. Without it none runs. `external_consumers` names durable consumers on `intake.github.>` that another process pulls: `serve` creates each and never runs it, so the stream keeps a delivery until that process acked it. `head_checks` lists `{repository, branch, check}` entries: a pull request whose head branch matches the glob `branch` also needs `check` green before its checks read passed, beside what the base's rules require, and reads pending while the check is not posted. `summary_checks` (default none) lists `{repository, check}` entries for checks that only sum up other checks: a listed check's failure sends the session no second line once another required check on that commit has failed, and it still reads as failing. A failure of its own that only the listed check reports is then not announced; it shows only in the check results. Point the App's webhook URL at
`/ingest/github` on that address, set its secret in the environment variable `secret_env` names, and the receiver answers each POST in this order:

1. A missing or non-numeric `Content-Length` is 400, a body over `max_body_bytes` is 413, and a body that stops
   arriving within 15 seconds is 408.
2. A missing or wrong `X-Hub-Signature-256` over the raw body is 401; nothing is parsed before it matches.
3. An `X-GitHub-Event` outside the allowlist is 204. For an allowed event, a body that is not a JSON object, or a
   request with no `X-GitHub-Delivery`, is 400, and a repository outside `organisation` and `repositories` is 204.
4. The delivery is published as a CloudEvent to `intake.github.<event>` on the `intake` JetStream stream, with the
   message id `github/<X-GitHub-Delivery>`, and the answer is 202 once the stream acked it. A delivery already held is 202 too, and adds no message.
5. A stream that cannot take the message, or a store that cannot be read, is 503, so GitHub keeps the delivery as failed.

The stream keeps a message until every consumer of its subject acked it, for at most 3 days; it holds the only copy of the raw payload.
If the variable `secret_env` names is unset or empty, or the address is taken, the `pulls` child fails to start, and `serve` restarts it with the usual backoff; no request is answered meanwhile.

The API's document (`GET /api/openapi`, drawn at `/swagger`) describes what `/ingest/github` and the sender
adapters' routes (`/ingest/job`, `/ingest/deploy`, `/ingest/grafana` and `/ingest/agent`) take and answer, under the
receiver's own server entry.

A receiver's `GET /metrics` serves what its process counted: `starpulse_intake_requests{adapter,verdict}`,
`starpulse_intake_applied{adapter,consumer,outcome}` and `starpulse_sieve_events_total{adapter,rule,stage}` (the events
each sieve stage dropped, kept or projected). The `contexts` child serves its own on `[bridge] contexts_metrics_port`.
Sum these series over every endpoint. The `contexts` child's `/metrics` also serves `starpulse_intake_dead_letters` (the messages
`intake-dead` holds) and, for each durable consumer of the stream, `starpulse_intake_consumer_pending{consumer}` and
`starpulse_intake_consumer_oldest_pending_seconds{consumer}`. The receiver shares its port with the metrics, and with Claude Code's routes when `claude_code` is enabled, without
authentication: keep `host` on loopback or a network you trust, and have the proxy that faces GitHub forward only the
`/ingest/github` route.

### Turn deliveries into machine events and pull requests

With the `github` adapter enabled and its settings naming a `token_env` and `machines: ["pull-request"]`, the `pulls` child also runs the `events` consumer (`github-events`), which publishes
one CloudEvent per pull request fact to the bridge's JetStream ingest (`ingest.<board>.github.<type>.<task>` on the `[bridge]`
`port`) as the `github` actor, and the `bridge` context applies it. Without the bridge, that variable or its value in the environment, the stream keeps every delivery.
The `pulls` consumer folds `pull_request` deliveries of linked pull requests into the pull request store, and the `pull-reads` consumer makes the GitHub reads a `push` or `repository_ruleset` delivery calls for.
A consumer that is down delays its work only: the stream holds its messages.

1. Each consumer keeps its own place in the stream. A failed apply is delivered again after 30 seconds and dead-lettered to `intake-dead` after
   40 deliveries; a delivery GitHub or the store refuses for good (400, 403 or 413) is dead-lettered at once.
2. `pull_request` opened, reopened, closed and merged give `PR_OPENED`, `PR_REOPENED`, `PR_CLOSED` and `PR_MERGED`, and
   an edit that changed the body gives `PR_EDITED`, which asks the store to read that pull request from GitHub, and a
   conversion to draft gives `PR_DRAFTED`, which a policy can bind to; opening a pull request or pushing to it
   (`synchronize`) also gives `PUSHED` with the head commit (`key`) and its `branch`. A check delivery on a head gives the head's checks
   verdict from its rollup of the required checks: `CHECKS_PENDING` while one has not finished and none failed,
   `CHECKS_PASSED` once all passed, `CHECKS_FAILED` once one failed, with `settled` false until every required check has finished
   and true after, so a verdict is published again when only `settled` changes (the ci trail also writes `CHECKS_PASSED`, with the head's `key`). A
   `CHECKS_FAILED` names the latest required check that failed, a cancelled one only when the head had named none, and a
   session already sent that failure of the commit is not sent it again, nor, once sent any failure of the commit, one
   naming no check. After a
   new head, the pull reads answer whether it merges (`MERGEABLE` or `CONFLICTED`) from the head and the base tip. The
   event id is a SHA-256 over repository, number, event type and the head or merge SHA, so a repeated fact collapses on the ingest. The subject is the open task whose references hold
   the pull request URL. A delivery about one pull request that no task links (`pull_request`, review comment or
   thread) is dropped before any consumer reads it, with no row, retry or log; a `check_suite` or `check_run` naming only
   unlinked pull requests, is acked as `no-task` at once. A bot's `pull_request` delivery posts only `PUSHED`, so a
   linked pull request's verdict follows its head; its head's checks verdict is posted as any other's. Writing a link stores no record.
   The task actor asks GitHub once how a linked pull request stands, and stores an open one's draft flag, head and verdicts
   where no `pull_request` delivery wrote the record, so the task sees its state without a later delivery.
   When the verdict's head changes, the actor reads that head's checks again. A verdict left unknown on whether it merges,
   while the record already holds GitHub's answer for that head and base tip, has the answer posted as its event.
3. The `pr-checks` rollup reads GitHub once per head: its open pull requests and posted checks, kept in memory and
   updated by each later delivery, so a restart costs one read per head. A check whose payload names only unlinked pull
   requests reads nothing. A rate-limited read (403 or 429 with a reset time) is delivered again after the
   reset with no attempt spent, and no read is made before then. A `ROLLUP_FAILING` carries a `reason` a policy can
   quote: the failed check and the first error line of its check run summary or commit status description, its link when
   there is none, or the failed checks' names when no report named the failure.
4. The `pulls` consumer applies deliveries in the stream's order and hands a merge to the task actor in the same process as it commits, so a Review task moves to Done with no wait on a poll.
   The `pull-reads` consumer takes only `push` and `repository_ruleset` deliveries and makes their GitHub reads on a
   thread of its own, so a push's mergeability read per open pull request never holds up a `pulls` write. A push to a base branch
   also asks GitHub whether each open pull request it may have moved still merges. GitHub sends no delivery for that, so
   when the answer differs from the record's for the same head, the consumer posts the `pull-request` machine's
   `CONFLICTED` or `MERGEABLE` for the task that holds the pull request; its event id names the head and the base tip.
5. The reads' cursors and ETags live in the `github-reads` NATS key-value bucket, one JSON value `{"cursor", "etag"}` per name.

### Redeliver failed deliveries

GitHub never retries a delivery the receiver refused or missed, so the `pulls` child asks for it at its start: at each start it
reads the App's deliveries, newest first, back to one hour before the start of the last finished pass (never past
GitHub's 3 days, and 3 days back with no finished pass), and asks GitHub, with `POST /app/hook/deliveries/{id}/attempts`,
to redeliver the newest attempt of each GUID with no 2xx attempt (the receiver answers 2xx only for a delivery the stream holds
or it chose to ignore as another event or repository). GitHub's record is the only one it trusts: it reads no stream, and
the stream's dedup on the message id makes a repeat harmless. A pass that finishes with every request accepted keeps its start under the
`redelivery` key of the `github` NATS key-value bucket. The read runs on its own thread, so a slow GitHub does not delay
the receiver.

It runs with `reconcile_token_env` set in the `github` adapter's settings; without it the start logs a warning and asks for nothing. GitHub
accepts only the App's own JWT on `/app/...`, so each request is signed with a nine-minute RS256 JWT minted from
`GH_APP_ID` and the key file at `GH_APP_PRIVATE_KEY_PATH`. With either unset, or when GitHub answers an error, the start
logs `github start: redelivery failed` with the cause; a redelivery GitHub refuses logs its path. Each start that read the
list logs one line, `github start: requested N redeliveries`, and `N` is 0 when nothing was lost.

A delivery that fails while the receiver runs, such as one GitHub timed out, does not wait for the next start. Each signed
delivery that arrives starts a check, at most one a minute and on a thread of its own: it reads only the deliveries GitHub
lists as failed (`status=failure`) since the last check, and asks for each again. No timer runs it, so in a quiet spell a
lost delivery waits for the next one to arrive. A check asks only for a first attempt, so a delivery the receiver always
refuses is not sent round again and again; a redelivery that fails waits for the next start. A check that asked for any logs
`github arrival: requested N redeliveries`, and one GitHub does not answer logs `github arrival: redelivery failed` and is
made again by a later arrival. It needs `reconcile_token_env` too.

A fact GitHub never sent, and an outage longer than 3 days, are not recovered.

## Report runs from any scheduler

A cron line, a systemd unit, an engine that can only send webhooks (Cronicle, Rundeck, a GitHub `workflow_run` relay) or
a producer on another host reports a run as a Step CloudEvent to the same ingest that takes machine events
([Post machine events as CloudEvents](#post-machine-events-as-cloudevents)). It posts with the password of a sender
adapter (`job`, `deploy`, `grafana`, `agent` or `github`); one that only reports runs needs no `machines`, pulls nothing
and starts nothing (set `start_url` on its `[[runs]]` instance for the page's `Run in <runner> ↗` link):

```json
{"enabled": true, "settings": {"token_env": "CRON_INGEST_TOKEN"}}
```

Name the token's variable with `--token-env` and emit the event:

```sh
starpulse event emit --source cron --type StepStarted --subject 2026-10-03 \
  --token-env CRON_INGEST_TOKEN --data workflow=nightly --data status=RUNNING
```

A Step event is `type` `StepStarted` or `StepFinished` with no `machine`. `subject` is the run's id; `data` holds the
`workflow`, the `status` (`NOT_STARTED`, `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `ABORTED` or `SKIPPED`) and, for a
step's own entry, `step` and optionally `depends`, the steps it waits on. A run's own entry names no `step`. A run's or step's `data` may also carry the facts a Jobs row draws, each when known: `task` (`TASK-N`), `pr` and `attempt` (whole numbers, 1
or more), `commit`, `failure` and `url` (text), and for a step `startedAt` (RFC 3339 with an offset), when it started. A workflow's own facts are
their own events: `type` `WorkflowDeclared` (sets what `data` carries and resets the rest) or `WorkflowChanged` (sets only what it
carries), `subject` the workflow, `data` its `workflow` and optionally `schedule` (a list of cron texts), `pool`, `startUrl` and `rerun`
(`key`, `repeats` and `step`, each text or null). The ingest appends every such event to the Run History in the transaction that
publishes it, and folds it there into the `runs` and `workflows` rows (one per run, one per workflow), so a post answers 503 and
leaves nothing when the store takes none of the three. `starpulse refold-runs` deletes those rows and folds them again from the Run
History alone. A workflow no adapter lists is drawn from the
step graph its events add up to, which a restart draws again from the `runs` and `workflows` rows. Each step of it also serves its
`last` outcomes, up to five, newest first, for the runs read since the start; a pushed workflow serves no `schedule` (empty), `rerun`, `precondition` or
`lock`. `starpulse event emit` exits 0 once JetStream stores the message, even one the
bridge then drops. The bridge refuses a missing or wrong token and logs 401, an event the contract does not allow 400 (422 for one its model refuses), and none of
them writes anything; the other statuses are in the machine events' table below.

A commit that broke the default branch is a `postmortem` doc, linked from the task that broke it through the task's
`documentation` list. StarPulse keeps no breaking-change event, table or route: `BreakingChangeRecorded` and
`BreakingChangePostmortemed` answer 400 like any unknown type, and `/metrics` counts the postmortems with the other docs
(`starpulse_docs{type}`).

## Post machine events as CloudEvents

A build job, a bot or any service posts a lifecycle machine's event as a [CloudEvents](https://cloudevents.io) 1.0
event, through `starpulse event emit` to the JetStream ingest, or over HTTP to its adapter's intake route. An adapter declares what its senders post: its
settings name `token_env`, the variable holding its password, and `machines`, those whose events it keeps. Write them
with `PATCH /api/v1/admin/adapters/<name>` and set the variable in the server's environment; the server applies nothing
from the ingest until one is declared, and refuses and counts any other event:

```json
{"enabled": true, "settings": {"token_env": "CI_BOT_TOKEN", "machines": ["delivery"]}}
```

```bash
starpulse event emit --source ci-bot --type BUILT --subject PROJ-1 --machine delivery --actor ci --data sha=abc123
```

`starpulse event emit` builds `starpulse.contracts.CloudEvent`, the model the ingest reads, and publishes it to the JetStream ingest of the `[bridge]` in `--config` (default `.starpulse/starpulse.toml`) with the token
in `STARPULSE_PRODUCER_<SOURCE>_TOKEN`. It exits 0 once the stream holds the event and 1 when the server is unreachable.
The `bridge` context applies the event with the ingest's checks (token, machines, writers), so one it refuses is logged
there, not answered to the emitter. It applies one event at a time in the order the stream took them: an event the log does
not take is redelivered and holds the ones behind it until the log takes it.

A sender with no `starpulse` command posts the same CloudEvent to `POST /ingest/<adapter>` on the intake receiver, for the
`job`, `deploy`, `grafana` or `agent` adapter, with the adapter's password as its bearer token:

```bash
curl -H "Authorization: Bearer $CI_BOT_TOKEN" -H "Content-Type: application/cloudevents+json" \
  -d '{"specversion": "1.0", "id": "b-1", "source": "ci-bot", "type": "BUILT", "subject": "PROJ-1", "machine": "delivery", "actor": "ci"}' \
  http://127.0.0.1:4318/ingest/agent
```

It answers 202 once the stream holds the event, and 400 for an event no machine in the adapter's `machines` declares; the
ingest's other checks run when the event is applied. A `grafana` or `agent` adapter that names no `machines` has no route.

The ingest stores only the `data` fields StarPulse declares or the machine's guards name. Every machine keeps `reason`,
the text of why the event happened, cut at 2,000 characters and dropped when it is not text; a policy rule can test the
event's fields and put the reason in its message ([policies](endpoints/policies.md)).

An adapter whose senders report a run system's Step events may set `adapter` to that system's run Adapter type
(`"adapter": "github_actions"`): its events then carry the system's own status label in `data.status`, and the ingest reads it
through the adapter's `status_of`, so a hook posts the label as it is and an unknown label is a 400.

### Waiting on an event

A task parks until a machine event arrives by naming its subject, `starpulse.<board>.<machine>.<run>.<event>`, for the
`alert`, `deploy` or `job` machine. To let tasks wait on a recurring job's runs, declare a `job` machine and have the job
post to it with the job's name as `run`: `SUCCEEDED` or `FAILED` when a run ends, and `DECLARED` with run `<job>:declared`
before its first. A run's end is published as `starpulse.<board>.job.<job>.succeeded` or `.failed`, lowercased. A park is
refused on a job that has posted neither, and on any other event of a job. An edit that adds an event wait to a task
already waiting is judged as a park is. Either is refused on a subject whose `<board>` is not `[bridge] board`.

A message of content type `application/cloudevents-batch+json` carries a JSON array of up to 200 such events. The attributes map to a
`machine:events` entry:

| CloudEvents | Entry | |
|---|---|---|
| `id` | `event_id`, as `<source>/<id>` | posting an event again writes it once |
| `source` | the sender | its own name, with no `/` |
| `type` | `event` | an event the machine declares |
| `subject` or `run` | `task` or `run` | exactly one of the two |
| `machine`, `actor` | the same | extensions; the machine must be drawn, the actor one of the event's declared writers |
| `time` | `time` | optional RFC 3339 with an offset; the server's clock when left out |
| `data` | `data` | optional JSON object, at most 8 KiB as JSON |

A batch is checked whole before anything is appended, so one refused event writes none of them. An accepted event is
a `machine:events` row like any other: it moves the task on the page and in the `tasks` subscription. The bridge logs a
refused message with its status and drops it; a 503 one is delivered again. The statuses:

| Status | Meaning |
|---|---|
| 201 | every event is in the log |
| 400 | not JSON, a wrong content type, an event or actor the machine does not declare, a machine the server does not draw, or an entry keyed by neither or both of `subject` and `run` |
| 422 | an envelope or verdict its model refuses, such as `specversion` other than `1.0`, a bad `time`, or `data` that is not an object: `{code: "invalid_body", error, detail, model}`, `detail` listing each fault's `loc`, `type`, `msg` and `ctx` |
| 401 | a missing or unknown token |
| 403 | a `machine` the adapter does not keep |
| 413 | `data` over 8 KiB, or a body over the ingest's size limit |
| 503 | the event log did not take an entry; every entry has a stable id, so the redelivery writes each once |

The ingest's NATS server listens on localhost, so a producer on another host needs a listener that the
`nats-server` config file named by `STARPULSE_NATS_CONFIG` adds.

Release note: the Connect and gRPC service `starpulse.v1.CloudEventsIngest` is gone, and a POST to its path answers 405.
Publish through `starpulse event emit` instead.

## GitHub Actions

`type = "github_actions"` reads one repository's workflows: each active workflow file is a workflow named for the file
(`ci.yml`), its jobs are the steps (waiting on their `needs`), and a job a run took once also lists its steps. A run's
`status` and `conclusion` become StarPulse's statuses (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `ABORTED`,
`SKIPPED`) and GitHub's own label stays in `raw`; a label the mapping lacks is an error, never a failure. A
GitHub-managed dynamic workflow (`dynamic/dependabot/update-graph`) has a path that is no file: it is listed from its
latest run's jobs alone and cannot be started.

```toml
[[runs]]
name = "gh"
type = "github_actions"
url = "https://github.com/trantor-org/starpulse"   # or `owner/name`
start_url = "https://github.com/trantor-org/starpulse/actions"   # the page's Run in GitHub ↗ link
```

- **Adapter worker.** `serve` starts it as a child for each instance that names this adapter (`starpulse worker github-actions --config <this file>`). It
  beats into the event log, and with the worker down or never started the page shows the instance with the error "the
  `<name>` worker has not reported" or "last reported Ns ago" (a beat older than 60 s).
- **Credentials** come from the environment: `GITHUB_TOKEN` or `GH_TOKEN` (read and `actions: write` on the repository),
  and `GITHUB_API_URL` for GitHub Enterprise Server. Without a token the repository is still read, at GitHub's lower
  unauthenticated rate limit, and nothing starts.
- **Starting.** StarPulse starts nothing: the page's `Run in GitHub ↗` link opens `start_url`, and a run is started there.
- **Events.** The repository is read every 60 s: the workflow list and the repository's latest runs, two calls however
  many workflows it has, and a workflow again only when it is new, its file or latest run changed, or its latest run has
  not ended (its jobs move without the run moving). A quiet repository costs about 120 calls an hour. A `workflow_run`
  the adapter does not receive webhooks itself, so a deployment with no relay GitHub can reach shows a run within the 60 s.

## systemd timers

`type = "systemd"` reads a declared allowlist of a host's timers, not every timer on it. Each timer is a workflow named
for its stem (`apt-daily`) with one step, the service it activates (`apt-daily.service`), and that service's latest run.

```toml
[[runs]]
name = "timers"
type = "systemd"
url = "systemd-tmpfiles-clean, apt-daily.timer, user/backup"
```

- **Adapter worker.** `serve` starts it as a child for each instance that names this adapter (`starpulse worker systemd
  --config <this file>`). It reads the timers of the host it runs on, or of the machine the entry names. The page shows
  an instance whose worker never reported or stopped, as for the other adapter workers.
- **Another machine.** `ssh_host`, with `ssh_user`, `ssh_port` and `ssh_key` (each `ssh`'s own default when unset),
  reads and follows that machine's timers over one kept SSH connection; StarPulse offers only that key and refuses a
  host the `known_hosts` file beside the settings file does not name. That machine needs an SSH server, `systemctl`, `gdbus`
  (`libglib2.0-bin`) and `systemd-stdio-bridge` on the `PATH` of a non-interactive SSH command; a `user/` timer needs
  the signed-in user's own systemd running there (`loginctl enable-linger`). A machine that cannot be reached shows its
  reason as the instance's error and sends nothing.

  ```toml
  [[runs]]
  name = "far-timers"
  type = "systemd"
  url = "apt-daily, fstrim"
  ssh_host = "build.example.test"
  ssh_user = "agent"
  ssh_key = "timers-key"
  ```
- **`url` is the allowlist:** comma-separated timer units. A bare name reads the system manager and a `user/` prefix
  reads `systemctl --user`; a name without `.timer` means `<name>.timer`. Two timers with one stem are refused.
- **Status** comes from the service's `systemctl show`: an `ActiveState` of `activating`, `active`, `reloading` or
  `deactivating` is `RUNNING`; otherwise a `Result` other than `success` is `FAILED`, and `success` is `SUCCEEDED`, or
  `NOT_STARTED` when the service has never started. The engine's own state stays in `raw` as `<ActiveState>/<Result>`.
  The run starts at `ExecMainStartTimestamp` and ends at `ExecMainExitTimestamp`.
- **Errors.** An allowlisted unit that does not exist, or a `systemctl` that fails or answers a timestamp not in UTC,
  shows as the instance's error, which names each such timer. The timer stays in the view with its last reading, or
  with no run when it was never read, and the other timers are read as usual.
- **Events.** The allowlist is read once at start. After that a `gdbus monitor` per manager (system, and user when an
  entry has `user/`) streams the D-Bus `PropertiesChanged` signals of the units, and a change to a timer or its service
  re-reads only that timer, a third of a second after the signals settle. A monitor that exits, or whose far
  `systemd-stdio-bridge` exits, is started again and its timers are read again; a resync signal naming the instance reads them all again. Idle, the adapter starts no
  `systemctl`. systemd sends those signals only while a client holds `Manager.Subscribe` and `gdbus monitor` never
  subscribes (the system manager has other subscribers, the user manager none), so each monitor also holds that
  subscription on a socket of its own for as long as it runs. Each `gdbus` child ends with the stream that reads it
  (terminated when the stream closes, SIGTERM from the kernel when its parent thread dies), so a restart leaves none
  behind. The adapter reads no event-log entries. It starts nothing: starting a root unit needs a polkit grant,
  and a timer has no runner page, so `start_url` stays unset. Without `ssh_host`, `systemctl` and `gdbus`
  (`libglib2.0-bin`) must run on the host that serves StarPulse; with it, that host needs the `ssh` client, and the
  subscription is held through `systemd-stdio-bridge` on the far machine.

## Temporal workflows

`type = "temporal"` reads the Temporal server that runs the engine's own workflows and shows them beside the scheduler's
DAGs. `url` is the Temporal UI server (`http://host:8233`); its HTTP API lists the default namespace. Each
workflow type the server holds, whatever its name, is a workflow once it has a running execution or one closed in the last day.

```toml
[[runs]]
name = "temporal"
type = "temporal"
url = "http://temporal.internal:8233"
```

- **Active runs.** Every running execution is an active run with the Board task its workflow id names (`TASK-N`; an
  alert has none), the activity it is on, that activity's attempt and the message its last attempt failed with.
- **Recent runs.** The last day's closed executions, the newest 100 closed and the newest 100 failed, each with its Temporal
  status. A failed one carries the activity it failed on, that activity's attempt and the failure message, read from its
  history once, since a closed execution never changes.
- **Graph.** Each workflow draws the steps of its oldest running execution, else of its newest closed one, from that
  execution's history (events up to 500). The mapping is below. A history the adapter cannot draw (the server will not
  give it, a second page of events, more than 60 nodes, an event it cannot read) leaves the workflow with no graph, and the
  page lists its runs as before.
- **Polling.** The server pushes no change, so the adapter lists it every 15 s: three listings, and one describe for each
  running execution, plus one history read for each workflow's drawn execution (a closed one is read once). A server it cannot reach shows as the instance's error, with the last reading kept.
- **Adapter worker.** `serve` starts it as a child for each instance that names this adapter (`starpulse worker
  temporal --config <this file>`). These workflows start from the Board's lifecycle and from the Temporal UI that `start_url` names.

### Temporal graph mapping

| Temporal | Drawn as |
| --- | --- |
| Activity (`ACTIVITY_TASK_SCHEDULED`) | A node named for the activity type; a `run_command_step` activity is named for the `id` of the command step it runs. A name that repeats becomes `name #2`. |
| Child workflow (`START_CHILD_WORKFLOW_EXECUTION_INITIATED`) | A node named for the child's workflow type. |
| Node state | Scheduled only is `QUEUED`; started is `RUNNING`; completed is `SUCCEEDED`; failed or timed out (an activity, a child, or a child that failed to start) is `FAILED`; canceled or terminated is `ABORTED`. |
| Retry | Not a node: the attempt number is the node's `raw` (`attempt 3`) once above 1. |
| Order | A node waits on the nodes that had closed when it was scheduled, less the ones another waited-on node already follows. Nodes scheduled together, such as a fan-out, are parallel. |
| Timer, signal, marker, search-attribute update, workflow task | Not nodes. A wait or signal only separates nodes in time. |

What does not map cleanly:

- An edge is the order the workflow scheduled work in, not a dependency it declared. A step the engine held back for a
  concurrency limit looks like it waits on the step that freed the slot, and a fan-out of unrelated steps scheduled
  one after another looks like a chain.
- Only work that has been scheduled is drawn: a step still to come, or skipped because its dependency failed, is absent.
- A loop (a workflow repeating `dispatch_step`) draws one node per pass as a chain; a long-running
  workflow that waits on signals (`task_lifecycle`, `task_phases`) draws what has run so far, and past 60 nodes or one
  page of events is listed, not drawn. Such a workflow is always a finite DAG of its history, so none needs another view.
- The active run's `steps` (the pending activities) keep their activity names, so a `run_command_step` node takes its
  state from the graph, not from the run.

## Woodpecker pipelines

`type = "woodpecker"` reads a Woodpecker CI server and shows each repository's pipelines beside the scheduler's DAGs.
`url` is the server and the repository, `http://host:8004/owner/name`. Each pipeline event (`pull_request`, `push`,
`cron`, `manual`, and any other the server reports) is a workflow named for the event, shown even with no run.

```toml
[[runs]]
name = "woodpecker"
type = "woodpecker"
url = "http://ci.internal:8004/acme/app"
```

- **Token.** The adapter reads `WOODPECKER_TOKEN` from its environment and sends it only as an `Authorization: Bearer`
  header on its own requests. A page receives the run records, never the token.
- **Active runs.** A running or pending pipeline is an active run, with the step it is on, the task its branch or title
  names (`TASK-N`), its pull request, its commit and a link to its page on the server.
- **Recent runs.** The newest 60 pipelines of the repository, closed ones of any status. A failed one carries the step it
  failed on and its exit code, read once, since a closed pipeline never changes. A pipeline the server never ran (status
  `error`, no `workflows`) is a failed run with no steps and no failure line.
- **Held runs.** Each listing also reads any run held as not over that the newest listed no longer names, and files it
  as the server reports it. A run whose pipeline the server answers 404 for, or whose number it reports under another
  event, ends as aborted at its own start time, since the server gives no end.
- **Graph.** Each event's workflow draws the steps of its oldest running pipeline, else of its newest closed one. The
  mapping is below. A detail or config the adapter cannot read or draw leaves the workflow with no graph, and the page
  lists its pipelines as before.
- **Reading.** The adapter holds the server's event stream (Woodpecker's `/stream/events` under its REST root), opening it again 5 s after it ends,
  fails or stays silent for 120 s. Each instance holds its own stream and logs every repository's changes, so a second
  instance on one server logs each change twice. It lists the repository at start and again for each resync signal
  naming the instance, which the stream asks for on a change of that repository: one listing, and one detail read for each
  running pipeline and for the drawn one (a closed pipeline's detail is read once; a pipeline with more than one workflow
  also reads its config once, for the workflows' `depends_on`). A server it cannot reach shows as the instance's error,
  with the last reading kept, and the other instances keep drawing.
- **Pipeline changes.** Each pipeline whose status or a workflow's state changed, in any repository the token lists, is
  one `runs:pipelines` entry (`pipeline-events`), which the bridge publishes. On each connect the adapter also logs the
  pipelines live or ended in the last 10 minutes, so a consumer may see a state again after a restart.
- **Adapter worker.** `serve` starts it as a child for each instance that names this adapter (`starpulse worker
  woodpecker --config <this file>`). It is read-only: nothing triggers, cancels or retries a
  pipeline.

### Woodpecker graph mapping

| Woodpecker | Drawn as |
| --- | --- |
| Workflow | A node named for the workflow, in the workflow's state. It waits on the workflows its file's top-level `depends_on` names (read from `/pipelines/N/config`). |
| Step | A node named `workflow / step`, so the page folds it under its workflow. The failure line and a running pipeline's `steps` use the same names. |
| Step `depends_on` | Edges to the named steps of the same workflow. |
| Step with no `depends_on` | Waits on the workflow's clone step (or the workflow, with none) when a sibling declares `depends_on`; otherwise the steps chain in the order they run after the workflow. |
| Clone step | A step that waits on the workflow; later steps wait on it. |
| Step state | `success` is `SUCCEEDED`; `failure` and `error` are `FAILED`; `pending` and `blocked` are `QUEUED`; `killed`, `canceled` and `declined` are `ABORTED`; `skipped` is `SKIPPED`. |
| Service (`type: service`) | Not drawn: a background container is no step of the order. |

What does not map cleanly:

- A workflow whose steps all declare `depends_on: []` runs in parallel but draws as a chain, because the server reports
  an empty list the same way as none.
- A step skipped by a `when` rule draws as `SKIPPED`, and a workflow the file's `when` left out of the pipeline is absent;
  the server reports neither the rule nor the branch.
- A matrix workflow reports one workflow per cell; the graph draws each as its own workflow, and a `depends_on` on the
  file applies to the cell names the server reports, which the config read cannot match when the names differ.
- A pipeline with `errors` and no workflows has no graph.

## Show pull requests and their checks

Pull request events reach the event log through the App webhook: point the App's webhook at the receiver described in
[Take GitHub webhook deliveries](#take-github-webhook-deliveries). The webhook is the only delivery path; a
failed delivery is redelivered when a later one arrives, and when the receiver starts ([Redeliver failed
deliveries](#redeliver-failed-deliveries)).

- **`pull-request` machine.** `PR_OPENED` and `PUSHED`, then `CHECKS_PENDING` until the required checks of the head
  finish, `CHECKS_PASSED` or `CHECKS_FAILED` (with `settled`), `MERGEABLE` or `CONFLICTED` for the head, then
  `PR_MERGED` or `PR_CLOSED`. The pull store keeps these as each pull request's verdict record (`pull_requests.verdict`,
  the closed `Verdict` type of `starpulse.pulls.model.verdict`) and nothing else of it. The GitHub adapter keeps its
  forge fields in `github_pulls` and publishes the record at each save; until a merge, the record's state and draft flag
  are those fields', since a delivery or a read can move them with no event.
- **Keys.** Link the pull request's URL to the task as a reference. The consumer selects the open task (unarchived, in no
  end state) whose references hold that URL and keys the event by it; a branch name alone is not enough. With no task linked it retries,
  then skips the delivery as `no-task`.
- **Deliveries** are verified with the App's webhook secret (`secret_env`). A redelivery appends nothing already in
  the log.

The pull request machine definitions ship in the package under `starpulse/pulls/`.
