---
name: authoring-starpulse-machines
description: Writes and checks the lifecycle machine YAML StarPulse enforces, with the `machine_validate` and `machine_import_mermaid` MCP tools. Use when adding or changing a board's columns, states, transitions, guards, writers or submachines, or converting a Mermaid stateDiagram.
---

# Authoring StarPulse Machines

A machine is a YAML file, by convention under `.starpulse/machines/`; `[board] machine` in `.starpulse/starpulse.toml` names the
Board's. The file is the source of truth: a `.mmd` diagram is generated from it, never the reverse. The file holds
data only: no expressions or code, so never write a condition as a script.
A native or Backlog.md board draws every other file in that directory as a flow of its own, named by its file stem. A file may also declare `tiers`, `main_line`, `rests`, `submachines` and `launches`, which
change how the page draws it; `docs/cli.md` describes each.
A state that waits on `past_deadline` may set its service level expectation as `sle: {grace_days: 2}` (the default):
a task is past its deadline `grace_days` after its latest Start Criteria `expect_by`, and one that declares none never is.

## Write the machine

1. Start from the shape, naming every state and event. The `name` is lowercase words joined by `-`, the file's stem:

   ```yaml
   name: board
   states:
     ready: {initial: true}
     in_progress: {}
     review: {}
     done: {final: true}
   events:
     START: [{from: ready, to: in_progress}]
     SUBMIT: [{from: in_progress, to: review, if: {all: [{subject: event, field: pr, op: set}]}}]
     SEND_BACK: [{from: review, to: in_progress}]
     MERGE: [{from: review, to: done}]
   bindings: {claim: START}
   writers:
     SEND_BACK: [{actor: operator, trigger: the board page}]
   ```

2. `states` need exactly one `initial: true`; ids are lower-case `[a-z][a-z0-9_]*` or upper-case `[A-Z][A-Z0-9_]*`. A `final` state ends the flow.
   A state may declare a `role`, a key on the owner's role list (`GET /api/v1/roles`): it is optional, the engine acts only on the roles a policy's `roles` section names, and a role no state declares is off for that machine.
3. Each `events` entry is a list of transitions: `from` is one state or a list, `to` is one state, and both must be
   declared. A transition may carry `if` or `unless`. Also give every non-final state an outgoing transition, and a path to a final state.
4. A guard is a group, `all`, `any` or `none` over a list of further groups and clauses
   `{subject: event, field: f, op: o, value: v}`, read against the triggering event's fields; `o` is `is`, `is_not`,
   `in`, `has`, `all_match`, `set` or `unset` (the last two take no `value`). A guard has no other form: a named guard or an action is refused. A
   `field` may not be `event`, `event_data`, `machine`, `model`, `source`, `state`, `target` or `transition`.
5. `bindings` maps an adapter's own event name to the machine event it moves.
6. `writers` names, per event, who fires it: `actor` is a bare name (`agent`, `operator`) or `<instance>/<workflow>` for
   a workflow a configured runs adapter lists, and `trigger` is how it fires. A move to an actor outside the event's
   writers is refused with the reason; an event with no `writers` entry may be made by any actor. Every `writers` key
   must be an event the machine declares. An `agent` trigger of an event into a final state names the command or tool
   a session runs (`make lint-docs`, `./bin/ship`, `Skill`), never prose such as "the docs step's comment", which
   validation refuses.
7. A submachine is an entry in the Board file's `submachines:` list: `state` it opens under, `machine` the sibling file's
   name, and `exits` mapping each of that machine's final states to the Board event it fires. A machine composes only
   by this list; a state has no `flow:` key.
8. `source` names a third party that moves the machine, such as `GitHub`. StarPulse only observes a machine with a
   `source`, and the page draws it apart from one its own actors move. Leave it out for a machine StarPulse moves.

Done when the file names its states, events, bindings and writers and every event a writer fires is declared.

## Validate it

1. Call `machine_validate` with `paths: [".starpulse/machines/board.yaml"]`, naming the parent and each child file. It reads
   no server and answers `{ok, machines: [{path, ok, errors}]}`, each error `{file, line, message}`.
2. `ok: false` means a file was refused: fix the error at its line and run it again.
3. It also refuses a state no route reaches from the initial state, a transition leaving a final state, a non-final
   state with no outgoing transition, and a state with no path to a final state.

Done when `ok` is true for every file.

## Import a Mermaid diagram

1. Call `machine_import_mermaid` with `source: flow.mmd` and `out: .starpulse/machines/flow.yaml`. It drafts the file from a
   `stateDiagram-v2` and answers `{written}`; it never overwrites an existing file, so pick a new `out`.
2. Edit the draft: events are named from the transition labels (`Deps done` becomes `DEPS_DONE`), and guards,
   bindings and writers are left for you to add.
3. Call `machine_validate` on the result.

Done when the drafted file validates and carries the guards and writers the diagram could not.
