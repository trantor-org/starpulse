# Development

A checkout is for developing StarPulse; to run it, [install the image](../README.md#installation).

```sh
git clone https://github.com/trantor-org/starpulse && cd starpulse
uv sync
pnpm --dir starpulse/web install && pnpm --dir starpulse/web build   # the page, built into starpulse/static; its Kanban, DAGs and Admin views load on demand
uv run starpulse serve
```

`uv run pytest` runs the suite with Python alone: every store a test opens is a SQLite file.
A whole suite is for a person or the nightly job to run, never an agent: an agent runs only the test files it works on
(`uv run pytest <test files>`), plus the user stories below that a page change runs
(`uv run pytest -m e2e <story files>`), and the pull request's checks run the affected tests.
`tests/e2e/` holds the tests that run an operator's entry point end to end;
`addopts` deselects them, so no default, pull-request or nightly run pays their seconds, and
`uv run pytest -m e2e` runs them. Each piece such a test composes keeps a fast integration test of its own.

Seven of them are the user stories of the page. A page change runs the stories that list a folder it touches, under
`starpulse/web/src/`; a change to `api/`, `shared/`, `host/`, `render/`, `features/admin/` (the views read its theme
and preferences) or a file at the top of `src/` runs all seven.

| User story | File in `tests/e2e/` | Page folders |
| --- | --- | --- |
| Work a task by hand, from creating it to freezing and archiving it | `test_board_page_writes.py` | `features/kanban`, `templates/kanban` |
| Find a task by search and read it | `test_task_find_read.py` | `features/kanban`, `features/level`, `templates/kanban` |
| Read a job's run, then open a task from its cluster | `test_jobs_and_clusters.py` | `features/clusters`, `features/dags`, `features/fanout`, `features/kanban`, `templates/kanban` |
| Watch a task go from Ready to Done on the Star Map | `test_star_map_task_flow.py` | `features/kanban`, `features/level` |
| Change the theme in Admin and see every view follow | `test_theme_follows_views.py` | every folder: it checks each view's colours |
| Move tasks off an account that is down | `test_down_account_switch.py` | `features/kanban`, `features/scheduler`, `templates/kanban` |
| Approve a task's sign-off and ask for its merge | `test_task_signoff_merge.py` | `features/kanban`, `templates/kanban` |

A new feature does not mean a new test. It is a step in the story whose person uses it, and a new story only when they
do something no story covers. A refactor adds nothing: run the stories of the folders it touches.

`ci/test_first_install.py` (marked `nightly`) installs the built image on a Docker network with no way out, and a task
is launched, woken, delivered and closed on a second container built from `ci/agents_machine`: an SSH server and a stub
Claude Code harness, with no StarPulse program and no shared volume. `ci/run.sh build` builds the image from HEAD and
runs it; `FIRST_INSTALL_IMAGE=<tag>` runs it against an image `ci/run.sh image <tag>` already built. A change to what
StarPulse asks of a harness (a hook, the tool server, the inbox, its telemetry) changes the stub with it.

`uv sync --python 3.15t` is the free-threaded build, which the nightly runs the whole suite on (`python-ft`, never a pull request or a required check).
It keeps Python's own `sqlite3`, not `pysqlite3`, whose load turns the GIL back on. PyPI has no free-threaded
`pysqlite3` wheel, so a sync builds it and needs the SQLite headers; `--no-install-package pysqlite3` skips it.
A plain `uv run` syncs it back, so after skipping it run `uv run --no-sync pytest`.
`uv run pytest -n 4 --dist worksteal` spreads it over four pytest-xdist workers; `worksteal`
lets an idle worker take tests queued behind a busy one, so one slow file spreads across workers. Tests are safe to run
on any worker: tests that stub the checkout's `static` directory share it through
`tests/page_stub.py`.
CI runs the suite as one pytest session: `ci/run.sh python-tests` syncs one locked venv and starts work-stealing xdist
workers (`-n <workers> --dist worksteal`). On the build host the count fits the `tests.slice` memory budget
(`ci/xdist_workers.py`); on any other runner it follows the runner's memory limit, and the Woodpecker `python`
pipeline sets `PYTEST_WORKERS` to 8. A selection of a known test count (`PYTEST_TESTS`) runs serially under 200 tests and on one worker per 110 above that, up to that count (`ci/xdist_workers.py --tests`); Trantor's `python.yaml` step also draws its workers from the shared `XDIST_WORKER_BUDGET`. Its `scope` step runs the import-graph selector once and prints `python=false` when it
selects no test, which skips the `pytest` step with that reason, and `python=true` with the targets otherwise (the nightly
and a manual run select the whole suite). The `static-checks` pipeline runs `lint-imports`, `ruff check` with the pyflakes
rules (an unused import or an undefined name fails) and the format, lint and type ratchet beside the other short checks.
Its `alembic-check` builds a scratch SQLite store at the event-store chain's head and runs `alembic check`, so a model
change without its migration fails; autogenerate it ([cli.md](cli.md)).
Its `removed-fields` check (`ci/removed_fields.py`) compares the OpenAPI document at the pull request's base and head.
From version 1.0.0 it fails one that removes a response field and its reads together (make the field optional and unread
first, and delete it in a later pull request), or that removes or renames an operation (a method and path) the base does
not mark deprecated (mark it deprecated first, and remove it in a later pull request). Below 1.0.0 it names each and
passes: one pull request removes the old part and moves every reader. When the base's document cannot render,
it compares the head with the newest earlier main commit whose document does, printing which, among the last 30 earlier
states of the server package (a merge that leaves the package alone counts for none), and fails when none renders. That
comparison misses a removal of anything added since the commit, and can fail a pull request for what main itself removed
since. A head that cannot render fails.
A revision that rebuilds a table holds the live store's write lock far longer than it takes on a copy. Before shipping
one, time it on a throwaway `VACUUM INTO` copy of the live store (`starpulse backup`, [cli.md](cli.md)) with `uv run python ci/migrate_lock_time.py <copy>`. It
migrates the copy in place, prints the copy time and the predicted live hold (seven times the copy time: revision
`9431fca65254` took 13.1 s on a copy and at least 90 s live), and exits 1 over 60 s: stop and ask. Exit 2 means nothing
was measured: no revision pending, or a store in use.
The ratchet, `ci/python_checks.py`, runs ruff format, ruff check (`E,F,W,I,UP,B,SIM,PLC0415`) and ty over the pull request's
Python and its base's, and fails when the head holds more findings of a rule than the base, naming each file whose count
grew (a format finding by one line a file); the tree predates these checks, so it ratchets rather than requiring zero.
Run with no pull request base, it passes and says so; a pull request whose target branch the mirror lacks fails, as
does a tool a signal kills. With `--local` it takes the work tree, untracked files included, as
the head and the commit it left `origin/main` at (`LINT_DIFF_BASE` overrides it) as the base, which suits a commit
hook. The `python` pipeline's status, the ruleset's required check, passes when the selected run did, including
when `scope` chose no test.
A step that does not run reports success and prints its reason (`no test selected, skipped`).
A test that runs past 120 s (`timeout` in `[tool.pytest.ini_options]`, from pytest-timeout) fails with a timeout error;
a test that needs longer carries `@pytest.mark.timeout(<seconds>)` with the reason beside it.
A budget test (leak, latency, soak) carries `@pytest.mark.nightly`: `addopts` deselects it, and only the nightly suite and a
manual dispatch run it (`-m "not e2e"` in the `python` job of the `starpulse-nightly` pipeline). No plugin screens a test's
time: `pytest --durations=20` lists the slowest locally, `pytest --memray` profiles one test's allocations, and
`pytest-timeout` fails a test that is still running after 120 s.
The nightly's `python` job (and a manual dispatch) writes the run's JUnit report, `junit.xml` in the run directory, where
each test's `time` is its setup, call and teardown together.
Each background context has a leak gate, `tests/unit/leaks/test_context_budgets.py`: it drives the context's loop
for a fixed number of iterations against a fixture board and a throwaway SQLite store, and fails when the memory still held
afterwards exceeds the context's budget (`pull-events: retained 41000 B over 200 iterations, budget 32768 B exceeded`).
It is marked `nightly`, so the nightly suite runs it and no pull request does. Run it locally with
`uv run pytest -m nightly tests/unit/leaks`. The harness is
[`tests/leak_gate.py`](../tests/leak_gate.py): it warms the loop up, then measures two consecutive windows
under `memray.Tracker` and takes the smaller one's leaked allocations after `gc.collect()`, so a one-time allocation (one 1 MiB
SQLite allocation per process) lands in one window and never fails the gate, while a leak shows in both. To change a
budget, edit the context's `Budget(iterations, retained_bytes)` in `BUDGETS` there: measure the new baseline with the gate
(the failure message prints the retained bytes) and set the budget about twice the baseline, never to the leak's size.
Baselines on CPython 3.14.6 and memray 1.20.0: pull-events 12 880 B over 200 iterations, scheduler 11 680 B over 100 (the
scheduler tick rereads its growing ledger, so its cost grows with the square of the iterations); budgets 32 KiB each. The gate skips on 3.15t, where memray reports no allocation, and under `pytest --memray`, which cannot nest a
tracker. A context joins by adding a driver to `test_context_budgets.py` and an entry to `BUDGETS`.
`tests/conftest.py` holds only what every test needs (the shell's settings cleared, SQLite files unsynced) and imports
no StarPulse part, so a change to StarPulse does not select every test. A test module that opens a store, board, event
log, message link or task actor imports that thing's setup from `tests/isolation/` (`isolated_stores`,
`isolated_event_logs`, `isolated_boards`, `isolated_links`, `actor_launches_are_in_actor_history`), and one that wants
the stand-in board imports `stand_in_board`. One that starts a pulls worker imports `no_intake_receiver`, and a module
whose module-scoped fixtures open a store imports `module_stores`. `unit/testing/test_shared_setup.py` fails both a
StarPulse import in what every unit test loads (each `conftest.py` above it, each plugin and their helpers) and a module
that constructs one of these with no clean-up.
The required checks run only the tests a pull request or a merge-queue candidate can reach (an import-graph selector), as the
`ci-sp-*` checks of the sp-ci pipeline (`ci/run.sh` is its entry point; `ci/reach.py` skips a job the change cannot reach). The public repository runs no GitHub Actions workflow: the merge queue tests every commit, the full suite runs nightly as the `starpulse-nightly` pipeline (`sp-nightly`; rerun it for a manual run), and a weekly run takes the browser tests (`-m e2e`) that no pull request or nightly run reaches. The canary (`ci/canary_smoke.py`) proves a candidate against a copy of live state or a seeded store (left as a server that ran on it would leave it, so its start is a restart): it migrates a `VACUUM INTO` copy of the store, or the seeded one, to the wheel's head, runs `starpulse init` in an empty directory and boots what it wrote with a bare environment (`/` answers HTTP 200 and every worker the supervisor names is alive on two checks five seconds apart with the same processes), then serves the copy with the `--config` and `--machines` it is given (a pull request's are `init`'s with test adapters; relative reads resolve against the config's directory; writes such as `state_dir` go to scratch, so the run switch is never read; board commands are dropped), runs `starpulse reload` twice, failing at `reload:` when one does not exit 0, an `/api/v1/health` request fails across the two or contexts do not read `all started` after each, holds 60 seconds with no worker restart, then opens the board and a task modal in Chromium and the Star Map with the preview's mock tasks (`?mock=1`), which must grow a phase branch with no page error. `--wheel-python PYTHON`, the interpreter of a virtualenv holding only the built wheel, also proves the out-of-the-box install is the production install: the canary fails at `wheel:` unless StarPulse imports from there, and both boots run from that wheel. It runs with no secrets (each token variable the config names gets a placeholder). A store migrated past the wheel's head fails at `migrate:` before anything serves. This repository is public, so its `ci/public_names.py` check fails
when a tracked file other than a workflow, the runner-label list or a test names the operator's private hosts; docs, comments and fixtures use neutral names.
Engine code finds a state through the roles its machine declares and reads no lane label, so the `lane_reads` static check (`ci/lane_reads.py`) fails on a string naming a Trantor lane or phase (`in_progress`, `deliver`), on one compared with a lane, state or phase, and on an import of `lane_id`; a line that must keep one carries `# lane-rule: <why>`.
The one rule engine is the `starpulse/machine_engine/write_rules` crate. A context registers the blocks its rules read
(the Board's `BLOCKS` in `starpulse/board/write_rules/src/rules.rs`) and depends on the engine, never the reverse.
A pull request's CI runs only the test files its changes can reach, chosen by the selector of the repository that holds
this project from the import graph: changed test files, test files that directly import a changed Python file,
every test whose pytest run loads a `conftest.py` whose parsed code changed (comments and formatting are no change),
and test files that name a changed data file. A change to dependency files alone runs every unit test. No pull request check runs an integration test: CI leaves every file in an `integration` directory under `tests`, every file whose tests are all marked `integration` and every marked test in another file to the nightly run, edited files and migrations included. `ci/reach.py` chooses the web, build and static checks by path. A test two or more imports
away from the change is not selected; the nightly full run is what catches it, and its `escapes` step names the PRs
behind each such failure.
A check about the whole app (every route, schema, machine or policy, or what a process loads) is a unit test the
selector names, so every change to StarPulse's Python, machines or policies runs it. Each reads the app's own
declarations: a new route gets its refused call (`tests/unit/contracts/test_refused_calls.py`) with no list to edit.
One that needs processes of its own is a static check, as `child_imports` (`ci/child_imports.py`) is.
`ci/run.sh image TAG` makes the image: it builds the page and the package from HEAD (`ci/run.sh wheel DIR`) and runs
`Dockerfile` over that wheel and `uv.lock`. The image holds the server with its page, `nats-server`, an SSH client and
herdr's `hc` at a pinned version, so a start downloads nothing, and its command serves on every interface of the
container. A command in it stops, naming the folder, when its user cannot write the mounted folder.
[`compose.yaml`](../compose.yaml) is the documented way to run it.
`ci/run.sh build` proves a clean install of it: on a Docker network with no way out, in an empty folder holding only
harness settings, it runs `init`, `serve`, a task create and a dispatch through a published port, until the dispatched
session is linked to the task. It fails when a file in the image holds the home path of the account that built it. It
also runs `compose.yaml` on a folder by the test's own user, which must not be root, and so needs Docker Compose. It
needs `git`, `pnpm`, `uv`, a Rust toolchain, a Docker daemon and the network (the build downloads the image's parts). It builds the image once, and the tests run against it at the same time. Each run
tags its image for itself and removes it, save under a name `FIRST_INSTALL_IMAGE` gives, which it leaves in place.
With `KEPT_CARGO_TARGET` set, a build of a new checkout keeps each crate whose sources `CARGO_TARGET_DIR` was built
from: set it only where no hand-run `cargo` writes that directory.
A pull request's `build` check needs no Docker: it builds the page and the package
(`ci/run.sh wheel DIR`). `ci/run.sh build` runs after a merge that changes what the image takes, and in the nightly full
run.
`uv run lint-imports` checks the tiers in `pyproject.toml`, top to bottom: the entrypoints (`runtime`, `views`, `cli`),
the agent tool server (`agent_tools`), the task actor (`actor`), the forge adapter (`github`), the producers (`pulls`,
`scheduler` and `bridge`, then `sessions`, then `runs` and `harness`), the derived `history`, then `board`, then the
core (`event_log`, `machine_engine`, `ssh`, `contracts`). A package imports its own tier or one below, and siblings on
one line never import each other. `runtime` and `cli` are the only composition roots: no context
imports them, and `runtime` owns the root config loader (`starpulse/runtime/config/loading.py`) that reads `starpulse.toml` and
hands each context its typed section, which lives in that context (`[scheduler]` in `scheduler/model/config.py`, for
one); `cli` reads the same loader. The `store-table-private` contract lets only the event store import its tables, so
every stream write goes through `EventStore`. The `context-layers` contract keeps each context's
`model` and `ports` from importing its `application`, `adapters` or `bin`. The `context-adapters-private` contract
lets only `runtime` import another context's `adapters`, with no exceptions listed: a new import is fixed. To fix one,
type the part against a protocol in a `ports` package with only the methods it calls, and have `runtime` hand the adapter
in with no default. A name both contexts read goes in the owning context's `model` or `ports`, and a module that only one
other context uses moves to that context. A name a package offers in its own `__init__.py`, which loads it on first use,
may be imported from there, as in `from starpulse.sessions import Registry`. Add one only for code that runs in a process
`runtime` does not compose: a session's hook, an agent tool or a CLI verb. An adapter that no package offers this way and
`starpulse.testing` runs is built in `runtime/adapter_kit/parts.py`.

A file goes where its subject is. A subject's code, scripts, pipelines and host files share one folder. A folder is
named for its subject or its job. No folder is named `common`, `utils` or `helpers`. A vendor's name is a folder only
inside a subject, for the code that talks to that vendor.
The top level holds the context packages and the command line; no module is public to import ([Public surface](public-surface.md#public-surface)).
`cli` holds commands only, and `agent_tools` the server of the MCP tools agent sessions call; each is grouped by job.
`contracts` has a folder for each thing its shapes describe: `tasks`, `documents`, `pulls`, `policies`, `events`,
`sessions`, `requests` (what a caller sends and how it is refused) and `values` (the closed sets and base record other
shapes share), with `api` for the wire bodies and `schemas` for the checked-in JSON Schemas.
`python -m starpulse.contracts.schemas` regenerates every schema.
`event_log` has a folder for each job and no module of its own beside `__init__.py`: `log` (the event log and its
streams), `outbox`, `readers`, `wakes`, `asks`, `sessions`, `machines`, `tasks`, `state`, `schema`, `database` and
`metrics`, beside `store`, `readmodel`, `writer` and `migrations`.
`runtime` has a folder for each job too: `config` (the root config's shape and its loader), `serving` (the server),
`supervising` (how `serve` starts, holds and replaces its children), `workers` (each worker's start), `collaborators`
(the board, feed and buckets those are built from), `sessions`, `store` (the history store's upkeep) and `adapter_kit`.
Three or more files in a folder that share a first word and a job sit in a folder of that name and drop the word, as in
`board/adapters/native/scan.py` and `event_log/readmodel/machine/fold.py`. In a folder already about that word
they only drop it, as in `pulls/adapters/outbound/events.py`. No check enforces this: a shared word is a prompt at review.
A process started on its own has a folder with a `__main__.py`: `nats_server`, `github_listen`, `mcp_listen`,
`remote_listen` and `claude_code`. Keep those five names: during a deploy the running `serve` starts its child by the
name its own release had, on the next release's interpreter.
`pnpm --dir starpulse/web run check` typechecks, lints, checks the format, tests and builds the page.
Prettier formats the page's TypeScript at 120 columns (`starpulse/web/.prettierrc.json`), and
`pnpm --dir starpulse/web exec prettier --write src/<file>` formats a file.
`FIXTURE_CASE=upper pnpm --dir starpulse/web exec vitest run` runs the page's tests again with every fixed value, lane and
machine state of their fake API answers in uppercase; a new fake answer goes through `spelled()` of `web/src/tests/spelled.ts`.
The page's `web/src` is organized by feature: `api/` (types, `apiFetch`, the event stream), `features/<name>/` (a view with its
pure model and colocated tests), `render/` (the canvas), and `shared/`. `src/tests/featureBoundaries.test.ts` fails on an import from one
feature folder into another, and on a feature's non-test code importing the App.
Every `/api` body is a pydantic model under `starpulse/contracts/api/dto/`, and the server builds each response through it (`starpulse/views/model/encoding.py`).
The OpenAPI document is the one FastAPI generates from the routes the app mounts. It is not tracked, so a changed model or
route needs no regenerate or commit: the running app builds it on the first read of `/api/openapi` and keeps it. CI's
`static-checks` job generates it and runs `redocly lint` on it (which file and which rules: `starpulse/web/redocly.yaml`).
On `/api/v1` paths that config adds the naming, paging, no-PUT and refusal-shape rules in [`ci/openapi_rules.mjs`](../ci/openapi_rules.mjs).
One refuses a list that answers its records as `items`, unless that name is deprecated beside the new one.
Its fixed-value rule reads the whole document: a value is `UPPER_SNAKE_CASE`, and the lowercase exceptions are `kept`
under `v1/upper-case-values` in `redocly.yaml`. A name of a thing is added there; a new value set is uppercase.
`ci/test_openapi_rules.py` runs that lint, so it needs the page's dependencies installed.
`starpulse/web/src/api/types.gen.ts` and `times.gen.ts` (the names a served time is under) are generated by the build from that document and not tracked either: `vite build`, the
dev server, vitest and `typecheck` each run `pnpm --dir starpulse/web run gen:types`, which writes
`starpulse/schemas/openapi.json` from the app's routes and then the types. It runs the generator with `uv run`, which
syncs the environment even under an inherited `UV_NO_SYNC=1`; set `STARPULSE_PYTHON` to use an interpreter that
already holds StarPulse's dependencies.
The generator, openapi-typescript, is installed by `starpulse/web/codegen`, a package of its own: it needs TypeScript 5's
compiler API, which the page's TypeScript 7 does not ship. Where no pnpm workspace lists that package, `gen:types`
installs it on its first run.
Each router declares what its JSON route documents (`op=Op(...)`, `starpulse/contracts/api/declared.py`), and a stream's
body that no route answers is listed there to be a component. `tests/unit/contracts/test_openapi.py` fails when the app
mounts a JSON route the document omits; a served route that is no JSON API route goes in `EXCLUDED` in
`starpulse/views/adapters/inbound/asgi_app.py`. A handler returns its model, never a
`Response`, a `JSONResponse` or a `(status, body)` tuple. Each route takes one tag from the first segment of
its path (`TAGS` and `tag` in `starpulse/contracts/api/declared.py`); a route whose segment has no tag fails the build, so
add the segment there. An operation's summary is its AIP method name (`List tasks`, `Get task`, `Link task`), and the
explanation goes in `description`, which the MCP tools read; the same test fails a summary that opens otherwise.

Each JSON body and each path or query parameter shows an example, written by hand in `starpulse/contracts/api/examples/`:
a body's is named by its schema, a read whose `BASIC` and `FULL` replies differ shows one of each (`VIEWS`), and `samples.py` holds the task, milestone and doc they share.
`tests/unit/contracts/test_openapi_examples.py` fails on a body or parameter with none, or one its schema does not take.

Adding or removing an API route or field also touches these; read them before the first edit:

- The module in `starpulse/views/adapters/inbound/api/` that holds the route: add or remove the route there, and its
  handler in that module or the one it imports it from.
  - `v1.py`: the board and runtime routes, such as task writes.
  - `v1_records.py`: the lists and reads of the records, and the writes of docs, milestones, machines and policies
    (`/v1/docs` and the like).
  - `v1_documents.py`: the documents under one task or milestone (`/v1/tasks/{taskId}/documents`).
  - `admin.py`: the Admin settings and adapters, and `accountPick`.
  - `incidents.py`: the incident opens.
  - `openapi.py`: the OpenAPI document's own route.
- `starpulse/views/adapters/inbound/api/routing.py`: a new route module is added to `api_routes`.
- [`docs/endpoints/`](endpoints): the route group's file describes its routes, payloads and refusals.
- `starpulse/contracts/api/declared.py`: the models the document lists with no route answering them, and a new first
  path segment's tag in `TAGS`.
- `tests/unit/contracts/test_v1_document.py`: asserts the document's `/api/v1` names, refusal shape, write request ids
  and some fields by name. Change the assertions that name what changed.
- [`ci/demo_recording.py`](../ci/demo_recording.py): a read the page newly makes is recorded here (`READS`, `_kanban`
  or `crawl`), and one it no longer makes is dropped, or the public demo cannot answer it.
- `starpulse/web/redocly.yaml`: a list that is not paged goes in `unpaged`, and a removed one comes out; the same for
  the names `kept` by a `v1/` rule.

[`ci/ui_preview.py`](../ci/ui_preview.py) builds the public demo: the page
is the normal multi-file build replaying a recording of a seeded server's reads, read-only
([`ci/demo_recording.py`](../ci/demo_recording.py) crawls the server and [`ci/replay.js`](../ci/replay.js) answers the page's `/api`
reads from it, refusing a write). The seeded server runs against the demo config [`ci/preview.toml`](../ci/preview.toml). That config draws a fictional workspace at a working team's scale: the native board over the machines in
[`ci/.starpulse/machines/`](../ci/.starpulse/machines) is an eight-lane Board whose In Progress opens an in-progress machine of Build, Deliver and Review-fix phase machines, with
the other lifecycle machines beside it, and five DAG domains, and [`ci/seeded_server.py`](../ci/seeded_server.py), the one seeder the screenshots and the browser tests share, fills it with
synthetic tasks.

After a push to `main` that changes the page (`starpulse/web/**`) or another preview input, the
`starpulse-ui-preview` Woodpecker workflow runs `ci/ui_preview.py --main`, which republishes the demo under `main/` on the
`gh-pages` branch GitHub Pages serves: the [live demo](https://trantor-org.github.io/starpulse/main/starpulse.html),
with a screenshot of each starpulse view that the README shows. Pull requests get no published preview.
