# Machines endpoints

```text
GET /api/v1/machines
                   `{machines, nextPageToken, totalSize}`: the machines by name, the store's active ones and the ones the
                   server serves that the store holds none of (`ci`, the session table, the task actor's failures), each of
                   those read from its machine document. It takes `view` (`BASIC`, the default), `pageSize` (default 50; at
                   most 250, or 25 in `FULL`), `pageToken` and `filter`, which compares `name` with `=` or `!=` and reaches
                   retired machines by an `archived` term or by naming them. `type` is `machine`, `phase machine` or
                   `sub-machine`; `parents` the links that run it, each `{machine, state, exits, routes, when, skill}`
GET /api/v1/machines/{name}/rows
                   `{position, rows, nextPageToken, totalSize}`: the rows a machine other than the Board holds, none with a
                   trail. A `name` of `-` reads every such machine's rows in one answer (AIP-159), one machine after
                   another. It takes `pageSize` (default 50, at most 500), `pageToken` and `filter`: `taskId =` a task's
                   UUID or key, `machine =` a machine's name (each joined by `OR` with its own field alone) and
                   `open = true`, which keeps the rows of tasks neither archived nor done. A machine the server does not
                   serve, or a task it does not hold, is 404
GET /api/v1/machineRowCounts
                   `{position, counts, nextPageToken, totalSize}`, each count a `{machine, state, count, runs}` of the rows
                   `machines/-/rows` holds, `runs` those of no Task. It takes `pageSize` (at most 500) and `pageToken`
GET /api/v1/machines/{name}
                   One machine's definition in the structured shape the writes take: `{name, type, skill, source, states,
                   transitions, writers, launches, parents, children, layout, next}`, each state, event row, writer and
                   launch a row with its `id`, `event` or `name`, and `parents` and `children` the links both ways. `skill`
                   is the one its first parent link runs it with (empty when none names one). `etag` is the store's active
                   version. An unknown name is 404
POST /api/v1/machines, PATCH /api/v1/machines/{name}
                   Write a machine in that same shape: `POST` creates it (201; 409 when the name is taken), `PATCH` writes a
                   new version over what it names, with the `etag` read (200; 409 for a missing or stale one or a stranded
                   live task, 404 for an unknown name). A definition the machine file schema refuses, or a parent link its parent does
                   not hold, is 422
DELETE /api/v1/machines/{name}, POST /api/v1/machines/{name}:undelete
                   Archive a machine, keeping every version (404 with no active version; 409 for the Board's machine or one an
                   active machine lists as a submachine), and make its last version active again. A `reason` the `DELETE`
                   sends is its `archiveReason` until then
GET /api/v1/roles  `{items, version}`: the owner's role list, the roles a machine state's `role` names, each
                   `{key, label, retired}`, the listed ones in their order, then the dropped ones (`retired`)
PATCH /api/v1/roles
                   `{items}`, each `{key, label}`: apply the whole list and answer it, `version` one higher. A key never
                   changes; its label can, and listing a dropped key again restores it, so a list read back is sent
                   without its `retired` entries, and without the `retired` and `version` fields. 409 (`ROLE_IN_USE`), with
                   nothing written, for a list that drops a role a state of an active machine names, one the state of a
                   task neither archived nor ended names, or one a policy's `roles` names. 422 for a key named twice, or
                   `initial` or `final`, which a state's flags give it
```
