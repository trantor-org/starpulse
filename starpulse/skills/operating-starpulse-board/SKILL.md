---
name: operating-starpulse-board
description: Operates a StarPulse task board through the starpulse MCP tools, never by editing task files. Use to pick the next task, find why a task cannot move, move it, or check what it waits on.
---

# Operating the StarPulse Board

Read the board with `board_tasks` and `board_task` and write it with one narrow tool per action: `board_comment` adds a comment,
`board_check` checks or unchecks a criterion with its evidence, `board_park` parks the task on a task or an event,
`board_answer` relays the operator's answer, `board_freeze` freezes the task or lifts the freeze, `board_ask` asks the
operator (again, on a Needs attention task you hold, to replace the ask) and `board_withdraw_ask` withdraws that ask; `board_edit` is for any other field. A refused tool call answers its reason. Never edit a task file to change its column: the board's guard decides which moves are legal,
and a hand edit skips it.

## Pick what to work on

1. Call `board_tasks` with `state` set to the column; narrow it with `label`, `assignee` or `milestone`. Each item names
   its `id`, `title` and `workable`. Take the state ids from `board_machine` of the board machine rather than assuming them.
2. Choose a `workable` task in the column that holds ready work. A task that is not workable waits on a dependency that
   has not completed: read its `dependencies`.
3. Read the task with `board_task` for its `description`, `criteria` and `rel.pull_requests` before starting.

Done when you can name the task and why nothing it depends on is open.

## Explain why a task cannot move

1. Read `GET /api/tasks/PROJ-45/moves` on the StarPulse server (`STARPULSE_URL`); `board_task` does not carry moves.
   Each of its `items` is the verdict on a column the task may move to: `{to, allowed, reason, skill}`, with each
   actor's own verdict in `actors`; take the `agent` one where there is one.
2. For a column with `allowed: false`, report its `reason`. When `skill` is set, follow that skill: it names the step
   the guard wants done first.
3. A reason that names the operator means only the operator may make that move. Say so and stop; do not route around
   the guard.
4. Read the task's `dependencies` when the reason is a dependency.

Done when you can state, for the column asked about, the reason and the one thing that clears it.

## Move a task

1. Read the task's moves, as above, and confirm the target column is `allowed`.
2. Call `board_edit` with `changes.status` set to the column. A column only an automated actor writes, such as review on a
   board whose task actor moves a delivered PR there, refuses you. A move only the task actor makes is refused naming the
   request to send instead (`move_to` with a `comment`, or `board_ask`): send that.
3. Read the answer: an accepted status edit is the move made, and an accepted `move_to` is a request the task actor
   carries out. A refusal carries the guard's `reason` and `skill`; do the
   skill's step, then move again, and do not retry unchanged.

Done when the move is made, or you have reported the refusal's reason and skill.

When no server answers, use the `setting-up-starpulse` skill and run `starpulse doctor`.
