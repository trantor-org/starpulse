# Page and stream endpoints

```text
GET /              the page, built by `pnpm --filter @starpulse/web build` into static/: one view
                   that drills Board → Board state → machine, or Board → workflow. After its first
                   reads it follows streams; the Kanban, on a change of the `GET /api/tasks` stream, reads only a
                   machine it has not read (`GET /api/machines/<name>`) and the counts a moved card changes (`GET /api/milestones?ids=`)
GET /board, /flow/<name>, /runs
                   the same page; it opens the level that draws that graph, then rewrites the address to /
GET /api/stream    the page's one event stream: `from=<position>` is required and
                   `sessions=true` adds the sessions. Each `next` event holds one of `health` (as `GET /api/health` streams it, on
                   connect and on each change), `task` (the change `GET /api/tasks` streams past `from`) or `session` (as
                   `GET /api/sessions?stream=true` sends it). It replays the changes past `from`, then the sessions, then a ping.
                   422 for no usable query, 410 `{error, code: "REREAD"}` when the position is no longer held, 503 when no
                   stream can be opened now
```
