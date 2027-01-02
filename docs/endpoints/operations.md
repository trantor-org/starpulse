# Metrics, doctor, OpenAPI and health endpoints

```text
GET /metrics       Prometheus text: `starpulse_page_build_info{build}`, 1 for the page build id the `build` event
                   names (none without a build); `starpulse_streams_open`, the event streams open now. Also this process's `process_resident_memory_bytes`,
                   `process_threads`, `process_open_fds` and `process_start_time_seconds`, which moves on every
                   restart. Its request and write durations and garbage collections are there too. The board's figures and
                   the workers' counters are on the `contexts` and `pulls` children's own `/metrics`: see Serving StarPulse
GET /api/v1/doctor {ok, checks}: the `cue:` and `repo:` checks of `starpulse doctor` against this server's snapshot and config,
                   and `validation-profile` once a profile was applied or refused, each {check, status (pass, warn,
                   fail), reason}, held for a minute.
                   No checks (and ok) when the server runs with no config to check
GET /api/openapi   The OpenAPI 3.2 document FastAPI generates from the routes it serves, built on the first read and kept
                   (no file is read or tracked). It names no `/api/openapi`, `/metrics` or `/swagger`, which are no JSON
                   API route
GET /swagger       Scalar's API reference drawing that document, always dark; its script is the web build's `/scalar.js`, and
                   the page asks no other host for anything. The sidebar opens with the Introduction (the document's
                   `info.description`), then the resource groups `TAGS` in `contracts/api/declared.py` lists and after them
                   the resources it puts under no group; a resource's custom methods sit under its `Actions` group, and
                   operations are ordered by HTTP method
GET /api/v1/health {ready, components}: 200 when the event log opened at the schema head (one a deploy's migrate moved ahead since still counts), the Board is assembled and every
                   context this `serve` supervises has started. A server that is not ready refuses with reason `NOT_READY`, 503,
                   its `components` in the `metadata`, naming each component (`store`, `board`, `writer`,
                   `contexts`) that is not, each {ready, detail}; reads no task and writes nothing. `starpulse doctor` reads
                   it. With `Accept: text/event-stream`: `next` events holding
                   `{components: [{name, ready, detail}], build, restarting, at}`, as the health stream sends them
```
