"""The CI machine: a pull request's pushes, check results, re-runs, conflicts and merges, as GitHub moves them.

StarPulse ships this one machine and only observes it: `pulls/ci.yaml` declares `source: GitHub`, so the page
draws it apart from a machine StarPulse's own actors move. The config's `[ci]` table attaches it to Board states.
"""

from collections.abc import Collection, Mapping

from starpulse.contracts.values.spelling import spelled
from starpulse.contracts.values.state_values import MachineType
from starpulse.machine_engine.adapters.machine_files import load_machine, packaged, read_shared
from starpulse.machine_engine.model.snapshot import describe

PATH = packaged("ci")
CI = load_machine(PATH)
#: The machine as the page draws it, keyed by name like a board adapter's machines.
CI_MACHINES = {CI.name: describe(CI.machine)}

#: What has to hold for the CI machine to run under a Board state.
WHEN = "a PR is open"


class CiError(ValueError):
    """A `[ci]` state the Board machine does not have."""


def attach(machines: Mapping[str, dict], states: Collection[str]) -> dict[str, dict]:
    """`machines` with the CI machine added and a submachine link to it under each of the Board's `states`.

    A state the Board machine lacks is a `CiError` naming it; the Board machine passed in is left as it was.
    """
    board = machines["board"]
    states = _checked({state["id"] for state in board["states"]}, states)
    links = [{"state": state, "machine": CI.name, "exits": {}, "parent": "board", "when": WHEN} for state in states]
    return {**machines, "board": {**board, "submachines": [*board.get("submachines", []), *links]}, **CI_MACHINES}


def attach_document(documents: Mapping[str, Mapping], states: Collection[str]) -> dict[str, Mapping]:
    """`documents` with the CI machine's document added and the Board's document linking it under each of `states`,
    as `attach` links the drawn machines. A state the Board lacks is a `CiError`."""
    board = documents["board"]
    states = _checked(set(board["states"]), states)
    links = [{"machine": CI.name, "state": state, "exits": {}, "when": WHEN} for state in states]
    child = {**read_shared(PATH), "type": MachineType.SUB, "parents": ["board"]}
    return {**documents, "board": {**board, "submachines": [*board.get("submachines", []), *links]}, CI.name: child}


def _checked(known: set[str], states: Collection[str]) -> list[str]:
    """`states` as the Board machine spells them; one it lacks is a `CiError`."""
    states = [spelled(state, known) for state in states]
    if missing := [state for state in states if state not in known]:
        raise CiError(
            f"ci: {', '.join(missing)} is not a state of the board machine; it has {', '.join(sorted(known))}"
        )
    return states
