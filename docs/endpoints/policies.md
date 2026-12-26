# Policies endpoints

```text
GET /api/v1/policies
                   `{policies, nextPageToken, totalSize}`: the policies by name, each `{id, name, on, bindings, version}`,
                   `version` the hash of the policy as written. It takes `view`, `pageSize` (default 50, at most 250),
                   `pageToken` and `filter`, which compares `name` and `on` with `=` or `!=` and reaches archived policies
                   by an `archived` term or by naming them
GET /api/v1/policies/{name}
                   One policy, with its `etag`; 404 for a name no policy has
POST /api/v1/policies, PATCH /api/v1/policies/{name}
                   Write a policy, `{name, on, bindings, roles?}`; `on` false switches it off. `POST` creates it (409 when
                   the name is governing already) and `PATCH` writes a new version over what it names, and `etag` when sent
                   (409 for one that is not the governing version's; 404 for an archived policy). `roles` names the role key
                   of each meaning the engine acts on (`ready`, `waiting`, `working`, `review`, `attention`); unlike its
                   rules and watches, a running board reads it when it next starts. While no running policy holds one, each
                   meaning is the role of the same word, and `waiting` the state that waits for its criteria; once one
                   does, a meaning no policy names acts on no state. 422, nothing stored, for a role the role list lacks or
                   a meaning another policy names.
                   It governs at once: every running board and task actor judges by its rules and checks its watches with
                   no reload. Every version is kept by its hash.
                   A binding is `{name, hook, condition?, action}`, whose hook points, condition operators
                   and action kinds `GET /api/openapi` lists. Each session action is one step: `make_workspace`,
                   `launch`, `send_message`, `sleep`, `wake`, `freeze`, `thaw`, `stop` or `remove_workspace`. A
                   trigger that needs two takes two bindings, each its own run. A run of `make_workspace`,
                   `sleep`, `wake` or `remove_workspace` fails as not built yet. The op `all_match` holds when the field is a
                   non-empty list whose every item its regular expression `value` finds. A `pull_request` subject's
                   `paths` are the changed paths of its current head against its base, a rename's old path included, unset while the
                   listing is unread or cut short. A `merge_pull_requests` action merges only the pull requests that
                   each meet the binding's `pull_request` clauses, pinned to the head judged. A `post_event` that moves a task out of Review tells its
                   holder, unless it says `wake_holder: false`, which tells no session of the move.
                   An action that fails on a task raises the `task_change` of `failed_action`, whose value is
                   the action's kind, and is not taken again.
                   `add_criterion` adds an unchecked acceptance criterion, `{text, proof?, machine?, event?}`:
                   `text` is one line, and `proof` is `word` (the default), `sign-off`, or `event` with a `machine` and
                   one of its `event`s.
                   A task that holds a criterion of that text and proof, struck or not, gains none. To cover every new
                   task, bind it twice: on the `board` move `from` its initial state, raised where the board has that
                   edge, and on the `task_change` of `created`, raised where it has none. A condition on the task's
                   `type` and `kind` narrows it. The task actor adds it just after the create.
                   422, nothing stored, for a hook, `post_event` or `add_criterion` action naming a
                   machine, event or state the server lacks (the message names the binding and the key), a body named
                   apart from its path, a binding name listed twice, an `action` binding whose `condition` is not
                   `{"all": [clause, ...]}`, or a `refuse` binding the board cannot load: one with no
                   `condition`, or one whose pattern or parameters it cannot read, a binding on a `milestone` move with a
                   condition or an action other than `run_command` or `create_task`, or a `create_task` on any other hook
                   point, or a `create_task` with no `task_kind` or `size`, or a binding naming a kind the kind list
                   (`GET /api/v1/taskKinds`) lacks, or a `create_task` whose `type` the type list
                   (`GET /api/v1/taskTypes`) lacks. A `task_change` field is not checked.
                   A `write` hook with no key judges every write.
                   503 where the server keeps no policy store (the reads then answer empty and 404)
DELETE /api/v1/policies/{name}, POST /api/v1/policies/{name}:undelete
                   Archive a policy, keeping its versions (404 with none), and restore it under the same `id`. A `reason`
                   the `DELETE` sends is its `archiveReason` until it is restored
GET /api/v1/actionRuns
                   `{items, nextPageToken, totalSize}`: the runs of policy actions, newest first, each `{id, taskId,
                   kind, policy, policyVersion, rule, outcome, reason, startedOn, endedOn}`; `outcome` is `waiting`,
                   `done` or `failed`. `pageSize` (50 by default, 250 at most), `pageToken` and `filter`, which compares
                   `taskId` (a key or an id), `policy`, `rule`, `kind`, `outcome` and `startedOn`
```
