# Harnesses endpoints

Each account, harness and adapter answers `id`, the UUID of its row, which a restart keeps. A server gives every
harness and adapter it knows, and every account its settings name, a row as it starts. A write ignores an `id` sent back.

```text
GET /api/v1/accounts
                   {accounts: each `[[accounts]]` row with its adapter, reach, meter, limit, live sessions, usage, abilities
                   and `state`, `up` or `down` with `downReason` and `downSince`}
POST /api/v1/accounts/{name}:reconnect
                   Try the account's route now and answer the account, up or still down; an account no adapter reaches is
                   marked up; 404 for a name settings do not list

GET /api/v1/harnesses
                   {tiers, harnesses} as the last PATCH set them, else from the config's `harnesses_file`, both empty with
                   no file; each harness names its `runEfforts`, and its `usagePeriod` and `resetDay` where it declares
                   them, and `etag` covers the tiers and harnesses
GET /api/v1/harnesses/{harness}/models (`view`, `pageSize`, `pageToken`)
                   {models, nextPageToken, totalSize}: the models the harness's own program lists, each `{name, model}`
                   once, and in the `FULL` view, where the id holds the effort, `models` by effort; `modelsUnread` says
                   why a list cannot be read; 404 for a harness the server has none of. Cursor's come from
                   `cursor-agent --list-models`, without `auto`, a Fast or Thinking version a model of its own, and
                   Grok's from `grok models`. Claude Code's come from its answer to the Agent SDK's `initialize` request, without `default`. A list is read
                   on the harness's account's machine, else the server's, and no GET waits for it: until the first
                   arrives `modelsUnread` says it is still being read. It is answered for an hour (a failed read for a
                   minute), then answered as it is while it is read again
PATCH /api/v1/harnesses
                   {tiers}, {selected} and/or {harnesses: [each harness that changes, whole, as GET answers it]}, kept in
                   the history store, which `POST /api/v1/tasks/{id}:start` checks too; 400 for a body that leaves a harness
                   without every tier, 404 with no `harnesses_file`. A client that reads `harnesses_file` itself sees no
                   change

GET /api/v1/admin, PATCH /api/v1/admin
                   Every setting the Admin view governs; `PATCH` names only the fields that change and answers the whole
                   record, with an `etag` over every setting but `pauses`
GET /api/v1/admin/adapters, GET /api/v1/admin/adapters/{name}, PATCH /api/v1/admin/adapters/{name}
                   Every adapter the server knows, enabled or not, with its settings, and a change of one: `enabled`,
                   `settings` or both, naming what changes, with an `etag` over the two. The list is `{adapters, total}`
```
