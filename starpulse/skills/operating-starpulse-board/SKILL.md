---
name: operating-starpulse-board
description: Operates a StarPulse task board through the starpulse MCP tools, never by editing task files. Use to pick the next task, find why a task cannot move, move it, or check what it waits on.
---

# Operating the StarPulse Board

Read the board with `board_tasks` and `board_task` and write it with one narrow tool per action: `board_comment` adds a comment,
`board_check` checks or unchecks a criterion with its evidence, `board_park` parks the task on a task or an event,
`board_answer` relays the operator's answer, `board_freeze` freezes a task you do not hold or lifts the freeze, `board_ask` asks the
operator (again, on a Needs attention task you hold, to replace the ask) and `board_withdraw_ask` withdraws that ask; `board_edit` is for any other field. Before the turn that asks ends, write the question in the chat, with what happened and the options. A refused tool call answers its cause and message. Never edit a task file to change its column: the board's guard decides which moves are legal,
and a hand edit skips it.

A list tool takes one `filter` string and a `pageSize`; while its answer holds a `nextPageToken`, pass that as `pageToken`
for the next page. A `board_edit` of a field sends back the `etag` `board_task` answered and is refused when the task
changed since: read it again and resend. `changes.archived` goes alone, with `reason`: true archives, false restores.
`board_batch` sends `creates` and `patches` as two all-or-nothing requests, so creates stand when a patch is refused; a
refusal names the one item that was refused.

## Pick what to work on

1. Call `board_tasks` with `filter` set to `state=<column>`; narrow it with `AND labels:<label>`, `AND assignee=<name>` or
   `AND milestoneId=<m-N>`. Each item names its `key`, `title` and `workable`. Take the state ids from `board_machine` of the board machine rather than assuming them.
2. Choose a `workable` task in the column that holds ready work. A task that is not workable waits on a dependency that
   has not completed: `board_task` names its `dependencies`, which a listed task leaves out.
3. Read the task with `board_task` for its `description`, `criteria` and `rel.pullRequests` before starting.

Done when you can name the task and why nothing it depends on is open.

## Take a task

A session the board launched holds its task already. One a person opened asks for it with `board_take` of the task's
`id`, leaving `session` out: StarPulse's hook names it. When the tool answers that it cannot tell which session this
is, run `starpulse session take PROJ-45` in the session's shell. Never type a session id. A refusal names who holds the
task or what else stops it: report it and do not take another.

Done when the call answers this session's row.

## Explain why a task cannot move

1. Read `GET /api/v1/tasks/PROJ-45/moves` on the StarPulse server (`STARPULSE_URL`); `board_task` does not carry moves.
   Each of its `items` is the verdict on a column the task may move to: `{to, allowed, reason, skill}`, with each
   actor's own verdict in `actors`; take the `agent` one where there is one.
2. For a column with `allowed: false`, report its `reason`. When `skill` is set, follow that skill: it names the step
   the guard wants done first.
3. A reason that names the operator means only the operator may make that move. Say so and stop; do not route around
   the guard.
4. Read the task's `dependencies` when the reason is a dependency.
5. When the reason is where the task stands or has been, `board_trace` lists its column changes and
   `board_machine_trail` its newest 100 steps on one other machine. Both read `GET /api/v1/machines/{name}/history`, where `-` names
   every machine and `filter=taskId=PROJ-45 AND latest=true` answers where each holds the task now.

Done when you can state, for the column asked about, the reason and the one thing that clears it.

## Move a task

1. Read the task's moves, as above, and confirm the target column is `allowed`.
2. Call `board_edit` with `changes.status` set to the column. A column only an automated actor writes, such as review on a
   board whose task actor moves a delivered PR there, refuses you. A move only the task actor makes is refused naming the
   request to send instead (`moveTo` with a `comment`, or `board_ask`): send that.
3. Read the answer: an accepted status edit is the move made, and an accepted `moveTo` is a request the task actor
   carries out. A refusal carries the guard's `reason` and `skill`; do the
   skill's step, then move again, and do not retry unchanged.

Done when the move is made, or you have reported the refusal's reason and skill.

When no server answers, use the `setting-up-starpulse` skill and run `starpulse doctor`.
