---
name: fix-checks
description: Takes a task PR's failing checks, including a merge-queue eviction, through the logs to a pushed fix and green checks, or opens an incident when the fault is not its branch's. Use when a task PR's required check is red. Not for review threads or merge conflicts.
machine: machine.yaml
---

# Fixing Failing Checks

This phase starts on a task pull request with red checks and ends when its checks are green and the task is back in
review, or when the task waits on the owner of the incident its fault opened.

A step named `command_run NAME` is the project's own command: call the `command_run` MCP tool with `name: NAME`. When it
answers a `fallback` the project maps no `NAME`: do that step as the project's `AGENTS.md` says.

## 1. Gather the inputs

Hold the task ID, PR number, branch, base branch, the failing check names and the run or queue-run link. Whatever
the hand-off left out, read with `command_run` `name: pr-status`, `args: {pr: <number>}`.

Done when you can name each failing check and the run that failed it.

A holder late in a task re-reads its whole session on every step, so each round of steps 2 to 5, the fix and the
redelivery included, runs in one fresh subagent, never two at once. Write a commit message file for the round and a PR
body file (the existing one, or a copy of the PR's body) under the worktree's `.tmp/`, never the session scratchpad,
which deliver cannot read, then brief it with the task key, worktree path, PR number,
branch, base branch, failing check names, run link, message and body files, this file's absolute path with "you are the
round's subagent: follow steps 2 to 5 and update both files to match your fix", and the verdict contract. When it runs
in the background, end the turn: its completion wakes you. A harness with no subagents does the round itself.

Verdict contract: the report starts with exactly one of these, and the holder acts only on it, reading no log or diff
first: `ready <PR number>` or `pending <PR number>` (end the turn; step 6), `red <check names> <run link>` (start the
next round with a new subagent), `refused <reason>` (settle it, or park with `board_ask` when it waits on a person),
`parked <task or event>` (end the turn).

## 2. Read each failing check's log

Call `command_run` with `name: check-logs`, `args: {pr: <number>}` and `extra: [<check name or run link>]` for each failing check and
take the first error line, not the last. Read only the slice that names the failing step.

Done when each failing check has the error line that failed it.

## 3. Place the fault

Decide whose fault each failure is, from evidence, never from the branch's diff alone:

- Branch fault: the error names code, tests or config the branch changed, or it fails only on this branch.
- Base fault: the same check fails on the base branch's latest run, or on other branches with the same error.
- Flaky: the failure does not touch the branch's change and the same check passed on an identical rerun or on the
  base branch.

Done when each failure carries one of those three labels and the run that shows it.

## 4. Fix a branch fault

1. A failure that changes behavior gets a failing test first, then the fix; rerun with
   `command_run` `name: test`, `task: PROJ-45`, `extra: [<test files>]`,
   only a deliberate broad run takes the project's whole-run
   option (such as `--whole`), with the reason stated.
2. Call `command_run` with `name: check` and `extra: [<changed paths>]`; once it passes, the change goes back to delivery, which
   pushes it and waits for green checks again. Run it yourself: call the `deliver` tool once with the round's two files and
   report its verdict. Never wait on it with a sleep, a poll, a loop on a file or `pgrep`, or a `Monitor`.

Done when the PR's head holds every fix and its checks are green.

## 5. Open an incident for a fault that is not the branch's

A base fault or a flaky check is shared, never this task's alone: the engine fingerprints no log and files no owner for
it, so the session that finds it opens the incident and names it. Call `board_incident` with `type`, `key`, `failure` (the failed check and its error line) and
`failing_pull: true`, the key naming the cause (`github-quota`, `ci-host-starved`):
a second finder of the same cause uses the same key and files no second owner task. Pass `cites` naming the failed run,
`pipeline:woodpecker:<owner/repo>:<n>`, and for a failing test its module,
`test:pytest:<owner/repo>:<module path>`: an open lacking a ref its type requires is refused, naming the kind. It files
the owner task once, parks the tasks with a failing pull request on it, and releases them when it is Done. Pass `owner: PROJ-46` when an open task
already owns the cause, which `board_search` for `<check name> <error terms>` finds. A flaky check the branch did not touch
may go back through delivery once first; a second failure of it opens the incident.

Read the join's result, never assume it parked: `board_task` of PROJ-45 must show the task in Waiting on the owner. A
result of `requested` or `not published`, or a task still in Needs attention or In Progress, means it did not park: call
`board_park` with `until:` the owner task the incident names (re-run `board_incident` with `owner:` if it names none).

Done when the task waits on the owner, or a redelivery turned the check green.

## 6. Leave the move to review to the task actor

When every check is green, end the turn with the task in progress: the task actor moves it to review on the green
checks, and an agent's move there is refused.

Done when `board_task` of PROJ-45 shows the task in review, moved by the task actor.

## Keep the loop bounded

- Fix only the failing checks; a finding beyond the task's criteria becomes a recommendation to fork it.
- Never skip, disable or bypass a required check to turn it green.
- After a reset, start from `board_task` of PROJ-45 and a fresh pr-status read.
