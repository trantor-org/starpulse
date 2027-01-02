# Policies endpoints

```text
GET /api/v1/policies
                   `{policies, nextPageToken, totalSize}`: the policies by name, each `{id, name, on, bindings, version}`,
                   `version` the hash of the policy as written. It takes `view`, `pageSize` (default 50, at most 250),
                   `pageToken` and `filter`, which compares `name` and `on` with `=` or `!=` and reaches archived policies
                   by an `archived` term or by naming them
GET /api/v1/policies/{name}
                   One policy, with its `etag`; 404 for a name no policy has. Each policy read or written lists in
                   `unreadWatches` the `{lane, fact}` of its `condition` hooks the task actor never reads, omitted when
                   there is none: such a watch is stored and refuses nothing, and never fires
POST /api/v1/policies, PATCH /api/v1/policies/{name}
                   Write a policy, `{name, on, bindings, roles?}`; `on` false switches it off. `POST` creates it (409 when
                   the name is governing already) and `PATCH` writes a new version over what it names, and `etag` when sent
                   (409 for one that is not the governing version's; 404 for an archived policy). `roles` names the role key
                   of each meaning the engine acts on (`ready`, `waiting`, `working`, `review`, `attention`); unlike its
                   rules and watches, a running board reads it when it next starts. A meaning no running policy names acts
                   on no state. 422, nothing stored, for a role the role list lacks or a meaning another policy names.
                   It governs at once: every running board and task actor judges by its rules and checks its watches with
                   no reload. Every version is kept by its hash.
                   A binding is `{name, hook, also?, condition?, action}`, whose hook points, condition operators
                   and action kinds `GET /api/openapi` lists. `hook` is one hook point and `also` a list of at least
                   one further one: the binding acts at each moment any of them matches, once for one change that raises
                   several (an edit of two fields, a move into or out of the waiting state), and a refusal refuses a
                   write once however many of them it meets. The `teardown` of an ended task is raised apart from the
                   change that ended it, so a binding that names both acts at each. Each session action is one step: `make_workspace`,
                   `launch`, `send_message`, `sleep`, `wake`, `freeze`, `thaw`, `stop` or `remove_workspace`. A
                   trigger that needs two takes two bindings, each its own run. `sleep` stops each of the task's
                   sessions once none is working, keeping the workspace; `wake` reuses or resumes the kept session of a task
                   in the working or review lane, after that stop. Each run waits until it has acted, a restart
                   included. A released task wakes and starts a session only where a `wake` binding on its release, the
                   `task_change` of `waiting` or its board move, has a condition that holds. A `wake` takes an optional `text`, filled as a `send_message` text is: a running
                   session is sent it and a stopped one is resumed with it; with none a stopped one reopens with nothing
                   to read. The `task_change` of `session_due` is raised when the task actor would restart or message a session on
                   its own, its value the cause: `lost` (the holder has no live session, and no move rule of the lane
                   holds), `start_unheard` (a started session never reported in), `usage_limit` (a session stopped on its
                   account's usage limit) or `events` (events arrived for an ended session). With no `wake` binding on one of these
                   causes, nothing is started for it. Its message causes are `answer` (the operator answered),
                   `question` (the board's open question), `blocker_done` (a task a Needs attention reason names is Done),
                   `criteria_owed` (a task sent back from Review owes criteria) and `review_refused`: a `wake` or a
                   `send_message` binding says the words, `{reason}` being the actor's own, only a `wake` restarts a stopped
                   session, and with neither nothing is sent. An answer no binding delivers is said in a comment on its task.
                   The `task_change` of `label_added` is raised once for each label an edit puts on a task, its value that
                   label, so a binding acts when a label arrives and not on a later edit of the labels.
                   The `task_change` of `waiting` is raised when a task enters (`true`) or leaves (`false`) the waiting state.
                   The `task_change` of `over_norm` (`true`) is raised when new spend takes a running task, one whose
                   holder's session has not ended, past three times its norm (`above_norm` of its spend); a task not
                   running is weighed again when it next spends. A rule's action runs once for a task, and never for a
                   task with no norm or with `overcounted` spend. `make_workspace` makes the workspace `[workspace]` describes, once until
                   it is removed, and does nothing for kind `none`; `remove_workspace` removes it, and fails on a task
                   that has not ended or has a session working. `stop` ends the process of each of the task's sessions
                   that has not ended, and of each StarPulse started that still runs although its row says it ended. The
                   `task_change` of `teardown` is raised once for each end of a task, when it has ended and no session of it is
                   working. A `sleep`, a `stop`, a `remove_workspace` and a `teardown` also wait until 30 minutes after the user
                   last typed in a session of the task ([Task actor](../serving.md#task-actor)). A `launch` that a rule raises
                   while a `stop` of the task is held waits for that stop, so the session being ended is told nothing; it
                   starts nothing for a task parked meanwhile. An action's `condition` is built from the blocks
                   below, and an owner adds none. A group is one key over a list of blocks: `all` (each holds; an
                   empty list holds), `any` (one or more holds) or `none` (no one holds), `any` and `none` taking at
                   least one. The top block is a group. When an `any` holds, its move is carried out using only the
                   blocks that hold: a block that does not hold gives the move no data. A `condition` hook with no `fact` is a rule the task actor judges: its
                   `condition` tests the task's stored fields, those StarPulse works out about dependencies, requests,
                   answers, deadlines and criteria among them ([Task actor](../serving.md#task-actor)). A clause, `{subject, field, op, value?}`, tests one stored
                   field with one of these ops:
                   `is` and `is_not` compare it with `value`; `in` holds when it is one of the list `value`; `has`
                   when it is a list holding `value`; `all_match` when it is a non-empty list whose every item the
                   regular expression `value` finds; `set` and `unset` when it has or lacks a value (null, `""`,
                   `[]` and `{}` are none). A field a record lacks reads as null. A clause holds when any one record of
                   its subject passes, and a subject with no record reads as one with no field. A `pull_request`
                   subject's `paths` are the changed paths of its current head against its base, a rename's old path
                   included, unset while the listing is unread or cut short. A `merge_pull_requests` action whose
                   condition reads `pull_request` runs when the condition holds over all of them, and merges only those
                   it also holds for when judged as the only one, pinned to the head judged. The `event` subject is the
                   event that fired the binding, and its fields are those the server stored of the event's `data`,
                   such as `verdict` and `reason`: `{subject: "event", field: "verdict", op: "is", value: "red"}`, and
                   `actor`, who recorded the event.
                   Only a `transition` hook point of a machine other than `board` takes it.
                   A `pull_request` field `checkResult.<name>` is the verdict (`PASS`, `FAIL` or `ERROR`) of the result
                   `<name>` a `run_command` action recorded for the task at the pull request's current head. It reads as
                   unset when none was recorded, or the newest is for another head, so only a recorded `PASS` satisfies
                   `is PASS`. Recording one raises the `task_change` of `checkResults`, its value the name, so a binding
                   waiting on a result hooks it; a run a restart cut off is recorded as `ERROR` at the next start.
                   A `task` field `checkResult.<name>` is one verdict over the pull requests the task delivers: `FAIL` if
                   any is `FAIL`, else `ERROR` if any is `ERROR`, else `PASS` only where there is one and every one is
                   `PASS`, else unset; a closed one is left out while another is not closed.
                   In a `send_message` text
                   `{task}` is the task's key and `{reason}` that event's reason (for a `failed_action`, the failed
                   action's), empty when it gave none. A `post_event` that moves a task out of Review tells its
                   holder, unless it says `wake_holder: false`, which tells no session of the move.
                   A `post_event` may carry `reason`, the comment the move writes (the comment alone where the event
                   keeps the task's lane), and `ask`, `{happened, blocker, options, question}` with two to five
                   options, the question a move into Needs attention asks. In each text `{task}` is the task's key and
                   `{reason}` the failed action's reason. A failure's move into Needs attention tells no session.
                   A `post_event` on a `condition` hook carries the words the task actor writes as the fact moves a
                   task: `ask` for `failing_pulls`, `closed_pulls`, `sign_off_owed`, `overdue`, `failed_start` and
                   `lost_again`, and `reason` for the closing comment of `stale_owner` (`{sha}`). Its texts
                   also take `{reason}` (`failing_pulls`, `failed_start`, `lost_again`), `{what}` (the last two),
                   `{criteria}` (`sign_off_owed` and the `open_criteria` case), `{pulls}` and `{replacements}`
                   (`closed_pulls`), and `{days}`, `{sle}` and `{gate}` (`overdue`). `ask.cases` replaces texts
                   for one case: `replaced` (a later pull request replaced the closed ones), `partly_replaced` (only
                   some of them), `open_criteria` (a silent holder left criteria open) and `hook_blocked` (a Stop hook
                   holds its turn). Such a row is read even where the order already supplies the fact. Where the
                   order makes the same move out of the row's lane, by the role a policy names for it, the row adds no
                   move, so the overlap check leaves it out.
                   With no `ask`, the park says only what the fact found.
                   An action that fails on a task raises the `task_change` of `failed_action`, whose value is
                   the action's kind, and is not taken again; a `remove_workspace` a restart cut off has not
                   failed, and is taken again. The task actor's own failures raise it too:
                   `actor_fault`, `start_fault`, `release_fault`, `resume_fault`, `dispatch_fault` and
                   `restart_fault`.
                   `add_criterion` adds an unchecked acceptance criterion, `{text, proof?, machine?, event?}`:
                   `text` is one line, and `proof` is `word` (the default), `sign-off`, or `event` with a `machine` and
                   one of its `event`s.
                   A task that holds a criterion of that text and proof, struck or not, gains none, and an open word
                   criterion of that text takes the proof instead of gaining a second. To cover every new
                   task, bind it twice: on the `board` move `from` its initial state, raised where the board has that
                   edge, and on the `task_change` of `created`, raised where it has none. A condition on the task's
                   `type` and `kind` narrows it. The task actor adds it just after the create. An `event` of
                   `pull-request` `PR_MERGED` is refused: a merge holds the task instead.
                   `await_merge` is a hold the task actor reads and never runs: a task its `condition` holds for is
                   done only once its work merged (Serving, Task actor). Its hook is the `board` transition `to` its done
                   state, with no `from` or `event`, and its condition tests the task's fields but `status`.
                   422, nothing stored, for a hook, `post_event` or `add_criterion` action naming a
                   machine, event or state the server lacks (the message names the binding and the key), a body named
                   apart from its path, a binding name listed twice, an `event` clause on any hook point but a
                   `transition` of a machine other than `board`, an `action` binding whose `condition` is not
                   a group of those blocks or does not compile, or a `refuse` binding the board cannot load: one with no
                   `condition`, or one whose pattern or parameters it cannot read, a binding on a `milestone` move with a
                   condition or an action other than `run_command` or `create_task`, or a `create_task` on any other hook
                   point, or a `create_task` with no `task_kind` or `size`, or a binding naming a kind the kind list
                   (`GET /api/v1/taskKinds`) lacks, or a `create_task` whose `type` the type list
                   (`GET /api/v1/taskTypes`) lacks. So is a binding that would never run: a `condition` hook's `fact` the
                   task actor does not derive, one with neither a `fact` nor a binding `condition`, a rule testing a subject other than the task
                   or a kind of request there is none of, or a `task_change` `field` no task change raises (a lane move is a
                   `transition`, so `status` is none).
                   A `write` hook with no key judges every write.
                   A write rule's `task` reads `parkNote` as set on a write that leaves a park note, so a rule can require
                   one.
                   503 where the server keeps no policy store (the reads then answer empty and 404)
DELETE /api/v1/policies/{name}, POST /api/v1/policies/{name}:undelete
                   Archive a policy, keeping its versions (404 with none), and restore it under the same `id`. A `reason`
                   the `DELETE` sends is its `archiveReason` until it is restored
GET /api/v1/actor/history
                   `{history, nextPageToken, totalSize}`: what the task actor did, newest first, each `{id, taskId,
                   action, policy, policyVersion, rule, outcome, reason, startedOn, endedOn}`; `policy`, `policyVersion`
                   and `rule` are null for an entry of no policy, such as an `actor_fault` or `start_fault` the task actor
                   kept; `outcome` is `WAITING`, `DONE` or `FAILED`. `pageSize` (50 by default, 250 at most), `pageToken`
                   and `filter`, which compares `taskId` (a key or an id), `policy`, `rule`, `action`, `outcome` and
                   `startedOn`
```
