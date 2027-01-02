---
name: operating-starpulse-board
description: Operates a StarPulse task board through the starpulse MCP tools, never by editing task files. Use to pick the next task, find why a task cannot move, move it, or check what it waits on.
---

# Operating the StarPulse Board

Read the board with `board_tasks` and `board_task` and write it with one narrow tool per action: `board_move` moves a task, `board_comment` adds a comment,
`board_check` checks or unchecks a criterion with its evidence, `board_risks` records its risks, `board_park` parks the task on a task or an event,
`board_answer` relays the operator's answer, `board_freeze` freezes a task you do not hold or lifts the freeze, `board_ask` asks the
operator (again, on a Needs attention task you hold, to replace the ask; `board_park` and `board_ask` both take a
`checkpoint`) and `board_withdraw_ask` withdraws that ask; `board_edit` is for any other field. Before the turn that asks ends, write the question in the chat, with what happened and the options. A refused tool call answers its cause and message. Never edit a task file to change its column: the board's guard decides which moves are legal,
and a hand edit skips it.

StarPulse's CLI is in its image: run each `starpulse` command below as
`docker compose -f <StarPulse's folder>/compose.yaml exec starpulse starpulse ...`, with `-e NAME` for each variable of
your shell it reads.

A list tool takes one `filter` string and a `pageSize`; while its answer holds a `nextPageToken`, pass that as `pageToken`
for the next page. A `board_edit` of a field sends back the `etag` `board_task` answered and is refused when the task
changed since: read it again and resend. `changes.archived` goes alone, with `reason`: true archives, false restores.
`board_batch` sends `creates` and `patches` as two all-or-nothing requests, so creates stand when a patch is refused; a
refusal names the one item that was refused.

## Pick what to work on

1. Call `board_tasks` with `filter` set to `state=<column>`; narrow it with `AND labels:<label>`, `AND assignee=<name>` or
   `AND milestoneId=<m-N>`. Each item names its `key`, `title` and `workable`. Take the state ids from `board_machine` of the board machine rather than assuming them.
2. Choose a `workable` task in the column that holds ready work. A task that is not workable waits on a dependency that
   has not completed: a task read does not name it. Call `board_relations` with `filter` set to `taskId = "PROJ-45"`:
   each `WAITS_ON` entry that is not `done` is an open wait.
3. Read the task with `board_task` for its `description`, `criteria` and `rel.pullRequests` before starting. When your
   start message carries the task's brief, that is this read of `description` and `criteria`. The brief names no pull
   request, so read `rel.pullRequests` only when its comments show earlier work.

Done when you can name the task and why nothing it depends on is open.

## Take a task

A session the board launched holds its task already. One a person opened asks for it with `board_take` of the task's
`id`, leaving `session` out: StarPulse's hook names it. When the tool answers that it cannot tell which session this
is, run `starpulse session take PROJ-45` from the session's shell, with `-e CLAUDE_CODE_SESSION_ID` (Cursor:
`-e CURSOR_CONVERSATION_ID`). Never type a session id. A refusal names who holds the
task or what else stops it: report it and do not take another.

Done when the call answers this session's row.

## Explain why a task cannot move

1. Call `board_moves` with `name: board` and `key: PROJ-45`; `board_task` does not carry moves. Each of its
   `transitions` is an event the board declares from the task's column, judged for you: `{event, to, allowed, sendable,
   reason, skill, warnings}`. Several events can lead to one column.
2. For a column no event is `allowed` to, report the `reason` of each `sendable` one. When `skill` is set, follow
   that skill: it names the step the guard wants done first.
3. A reason that names the operator means only the operator may make that move, and a column with no `sendable` event
   is moved to only by the actors its reasons name. In either case say so and stop; do not route around the guard.
4. When the reason is a dependency, read the task's open waits with `board_relations`, as above.
5. When the reason is where the task stands or has been, `board_trace` lists its column changes and
   `board_machine_trail` its newest 100 steps on one other machine. Both read `GET /api/v1/machines/{name}/history`, where `-` names
   every machine and `filter=taskId=PROJ-45 AND latest=true` answers where each holds the task now.

Done when you can state, for the column asked about, the reason and the one thing that clears it.

## Move a task

1. Read the task's moves, as above, and take an `allowed` event that leads to the target column. A column only an
   automated actor writes, such as review on a board whose task actor moves a delivered PR there, has none for you.
2. Call `board_move` with `name: board`, `key: PROJ-45`, that `event`, its column as `to`, and a `comment` saying why.
   A park or a question is no move: `board_park` and `board_ask` make those. Each takes a `checkpoint` for the session that
   resumes: `state`, `next`, `tried` (what was rejected and why) and `files` (which matter and what they showed).
3. Read the answer: with an `occurredOn` the move is made, and with none it is a request the task actor carries out. A
   refusal carries the guard's `reason` and `skill`; do the skill's step, then move again, and do not retry unchanged.

Done when the move is made, or you have reported the refusal's reason and skill.

When no server answers, use the `setting-up-starpulse` skill and run `starpulse doctor`.
