# Machines endpoints

```text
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
                   another; a run that is no Board task then has a row only where a machine places it. `open=true` keeps the
                   rows of open tasks alone, those neither archived nor done, among the ones `task` names when it names
                   any; a run that is no Board task is none of them. A machine the server does not serve, or a task it does
                   not hold, is 404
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
GET /api/v1/roles  `{items, version}`: the owner's role list, the roles a machine state's `role` names, each
                   `{key, label, retired}`, the listed ones in their order, then the dropped ones (`retired`)
PATCH /api/v1/roles
                   `{items}`, each `{key, label}`: apply the whole list and answer it, `version` one higher. A key never
                   changes; its label can, and listing a dropped key again restores it, so a list read back is sent
                   without its `retired` entries, and without the `retired` and `version` fields. 409 `role_in_use`, with nothing
                   written, for a list that drops a role a state of an active machine names, or one the state of a task
                   neither archived nor done names. 422 for a key named twice, or `initial` or `final`, which a state's
                   flags give it
```
