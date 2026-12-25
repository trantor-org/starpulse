# Benchmarks

One script times a running page against its latency budget and another loads it with many viewers at once. They are not part of the installed package and the test suite does not run them;
`ci/test_page_latency.py` and `ci/test_load.py` hold the page harnesses' rules.

| Script | Measures | Needs |
| --- | --- | --- |
| `page_latency.py` | the p50 and p95 of every read route, the first event of the `GET /api/health` stream, and in Chrome the first paint (navigation to the frame that draws the board), each view switch, a task modal, the Star Map's fly-to, the Clusters view's first paint and a sector open (the first row's note lists the `/api` paths the page requested, and a `page requested:` line under the table every route of the run), each event stream's frame to paint (a row per stream) and the page's frames, against 50 ms for a request and a stream, 200 ms for a page surface (first paint, view switch, task modal, fly-to), 16.7 ms a frame | a running StarPulse and Google Chrome |
| `load.py` | a Locust crowd of viewers, each holding the health stream open and reading the `/api` routes: per-route p50, p95 and p99 and the stream's first event, against 50 ms | a running StarPulse |

Run them from the repository root after `uv sync`; `page_latency.py` and `load.py` also need `uv sync --group bench`.

## Page latency

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --no-page --json .tmp/latency.json
```

The `board after its first read` row runs from the later of the board's read answering and the page's code (its module script and preloads) arriving, to the drawn frame: a read that ends while the code still loads is waiting on the network, not on the page.

`--assets DIR` draws the page from a local build while its `/api` requests still go to the URL, so a branch's page
change is timed against a live server's data before it ships. The local build's page takes the `window.__boot`
the server wrote into its own:

```sh
pnpm --dir starpulse/web exec vite build --outDir "$PWD/.tmp/page-build" --emptyOutDir
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --assets .tmp/page-build
```

`--viewer` times the page as a viewer's own machine would draw it while the server keeps its host's load. The bench,
Chrome included, re-runs in a user systemd scope (`systemd-run --user --scope -p CPUWeight=10000`), because a viewer's
browser does not share the server's CPU. Without it, a loaded host starves the measuring browser as well, and even a
view switch that draws nothing new reads over budget:

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --assets .tmp/page-build --viewer
```

That weight outweighs only the scope's siblings in the user manager's `app.slice`; work in `system.slice` still
competes with the browser. So the run reads its scope's `cpu.pressure` before and after, and when the scope waited for
CPU over `STARVED_SHARE` (0.25%) of the run, it ends the table with a `STARVED` line, sets `starved` in the JSON and
exits 2, neither a pass nor a failure: its rows measure the host's load, not the page. The share is that small because
a modal open is two frames, so one late frame puts it over budget: runs at load1 9 to 20 on a 36-core host waited 0.03%
to 0.11% and opened every modal on time, and runs that waited 0.48% and up stalled opens for 250 ms and longer.
A starved run is rerun with the server still under its load, never argued from.

`--cpu-throttle N` slows the page's CPU N times once the board has painted (Chrome's `Emulation.setCPUThrottlingRate`), so
a view switch, a stream event and a modal are timed on a machine N times slower than the bench's, as a viewer's laptop
draws them. The first-paint row stays unthrottled, and its samples start after one discarded navigation so Chromium's
process start is not counted as the page. Pair it with `--viewer`:

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --assets .tmp/page-build --viewer --cpu-throttle 4
```

A task modal's sample hovers its card for 150 ms before the click, as a hand slows onto a target, and ends at the
second frame after a dialog outside any `[inert]` ancestor has drawn whole: no `aria-busy`, which it keeps until the
one read of the task's record has answered, and no section or Spend panel on its skeleton. A modal the page
drew ahead of the click waits inert, and the row's note counts the opens that found one. The cold-click Task view row
ends the same way.

`--restart-server CMD` adds the row for first opens after a restart. CMD starts a server of the row's own, `{port}` and
`{dir}` filled with a free port and an empty directory. The row waits `SETTLE_S` after that server first answers, loads
the Kanban once and clicks at least `RESTART_OPENS` cards one after another, each a task the page and the server have
not opened. It is judged on every open of every `--repeat` run together, not on the median run:

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --viewer --repeat 3 \
  --restart-server "uv run python -m ci.seeded_server --port {port} --dir {dir}"
```

It only reads: it opens task modals and closes them, and switches views, but never writes. It drives the system
Chrome (`--channel chrome`), so Playwright's own browser download is not needed. It prints one row per surface with
its sample count, p50, p95 and budget, marks a row over budget `OVER`, and lists every `/api` request the page made
that no row times. It exits 1 on either, so a new page request is measured before it can pass. A row that needs a
record reads the first one the task query (`GET /api/tasks`) lists. The task detail and its rows are timed as
`/api/tasks/<id>` and `/api/tasks/<id>/rows` rows. `--no-requests` leaves every request and stream row out and times the page alone: the live server's request spans and the `StarPulse Request p95 Slow` alert judge a request.
A route the server does not
serve reports its status in the row's note. Wall-clock times on a busy host carry its load: a slow row is not a
regression until [`--against`](#comparing-a-change-with-main) says so.

`--repeat N` times every surface N times and judges each row on the median run's p95 (the lower median for an even
count), so one starved run on a loaded runner neither fails a row nor hides a slow one; the row's note lists every
run's p95.
`--ceiling "ROW=MS"` holds a row with a known overrun to MS instead of 50: the row still fails past it and its note
says it is over the budget until its fix lands.
`--judge KIND` (repeatable; `request`, `connect`, `stream`, `interaction`, `frame`) judges only the rows of those kinds:
the rest print with a `not judged` note and never fail the run, for a host whose CPU cannot hold the page's paint and
interaction rows but can hold its routes and stream deliveries. An untimed request still fails the run.
`--fail-non-2xx` fails the run when a judged request row answered with a non-2xx status (the row still notes
`answered [...]` without the flag).

## Comparing a change with main

`--against URL` answers one question, whether the change at `url` is slower than the baseline at `URL`, in one pass at
whatever load the host runs at. Do not run the harness twice and compare two tables: on a loaded host, two separate runs
of one tree differ by more than most regressions. Serve main's tree and the branch's, each with `ci/seeded_server.py`
(from a checkout of each), then:

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8767 --against http://127.0.0.1:8766 --samples 10
```

The restart row is compared when each side names the command that starts its own server: `--restart-server` for the
change and `--against-restart-server` for the baseline, given together.

For a page-only change one server serves both sides, and each side draws its own local build, so both pages reach the
browser the same way:

```sh
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --assets .tmp/branch-build \
    --against http://127.0.0.1:8766 --against-assets .tmp/main-build
```

It runs both sides at once, each with its own browser, and they take turns: the baseline times one sample, then the
candidate times the same one, so a load swing lands on both (the waiting side's page still records its stream and frame
rows). It does this for `--repeat` rounds (5, the fewest it
accepts), and calls a row `SLOWER` or `FASTER` only when its p50 moved the same way in every round and by more than
`CHANGE_SHARE` (30%) at the median. A row the baseline times and the candidate never does is `LOST`, and one the candidate answers
with a non-2xx status the baseline never did is `FAILING`. The exit status is the verdict: 1 on a `SLOWER`, `LOST` or
`FAILING` row or an untimed request, else 0.
Budgets are not judged here, since a loaded host puts main over them too; the latency gate and the request alert judge
those. `--judge`, `--no-page` and `--no-requests` narrow the run and its time.

What a pass can see, measured on one tree served twice at load1 39 to 134 (68 cores): no row was called in any five of
six rounds, a row made 1.5 times slower was caught 94% of the time and one 1.3 times slower 43%. A row with fewer than
`MIN_SAMPLES` (5) samples a run is printed and not judged: a view's first open (one sample) always, and the Star Map's
fly-to start below `--samples 20`. A pass of the whole page at `--samples 10` takes about 16 minutes.

## Latency gate

Trantor's nightly `starpulse-latency` Temporal command job runs `ci/latency_gate.sh` against main; pull requests do not, because on the shared `validate` lane it was the slowest job and
red from host load alone. It builds the page, serves `ci/seeded_server.py` (`ci/preview.toml`'s workspace with the real
request handler, a month of lane history for about 160 tasks, 16 milestones and 24 docs on a native board,
and an scheduler with one capacity sample, and the live board's `machineTasks` rows and trail steps, so the page's first read is about 2 MB; `ci/tasks_read_size.py` prints its size beside the live read's before the rows run), runs `page_latency.py --repeat 3 --no-requests` against it with one ceiling (the main-thread row at 250 ms because the page's startup JavaScript is one 50-85 ms task on every load)
and fails on a row over budget. Before that it runs `ci/cold_star_map.py`, which starts a seeded server of its own for each of five samples and times the slowest read the Star Map opens with,
the draw after its last read and the first switch to it, each against 200 ms. `ci/seeded_server.py` runs the same server by hand:

```sh
uv run python -m ci.seeded_server --port 8766 --dir .tmp/gate
uv run --group bench python bench/page_latency.py http://127.0.0.1:8766 --repeat 3
```

The seeded board's tasks read is near the live one's (2026-12-01: 2.66 MB, 2,666 machine rows, 18,201 trail steps; `ci/tasks_read_size.py` holds the numbers), and it adds about 18 s to the server's start. The rest of the seeded board is smaller than a live one, so the nightly latency job will not catch a cost that grows with it.

## Load

```sh
uv run --group bench locust -f bench/load.py --host http://127.0.0.1:8766 --headless -u 50 -r 5 -t 2m
uv run --group bench locust -f bench/load.py --host http://127.0.0.1:8766
```

`page_latency.py` times one viewer; this times the same budget under a crowd. Each Locust user is one open page: it
holds the `GET /api/health` event stream open, then reads a random `/api` route
from `page_latency.py`'s `READS` every 0.5 to 2 seconds. The first viewer probes every route once (the `discovery`
row, not judged) and skips one that does not answer 200, as a server with no milestones, docs or scheduler does not; the
viewers that spawn meanwhile wait for its answer. Every judged read asks for gzip and leaves the body compressed: a viewer's browser inflates it on the viewer's
machine, and inflating a crowd's bodies in Locust's one process timed that process, not the server (a 5 MB
body takes about 28 ms of the one thread every viewer shares). `-u` is
the crowd, `-r` how many join a second, `-t` the run; without `--headless` Locust serves its web UI on port 8089 and
charts the crowd live.

At the end Locust prints each route's p50 to p100 and `/api/health first event`, connect to the end of the
stream's first event. The run exits 1, printing an `OVER BUDGET` line per cause, when a route's p95 is over
50 ms or one of its requests failed. Every viewer holds a server thread for its stream, so a high `-u` also measures
how the server shares its threads; host load moves the tail as it does `page_latency.py`'s.
