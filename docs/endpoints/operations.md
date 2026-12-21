# Metrics, doctor, OpenAPI and health endpoints

```text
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
                   `{components: [{name, ready, detail}], build, restarting, at}`, as the health stream sends them
```
