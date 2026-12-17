"""The machines a project declares under `.starpulse/machines/`, drawn as the page reads them.

The Board's own file is the one `[board] machine` names. Every other file there is a machine of its own, named by its file
stem. A file may also declare how the page draws it (`tiers`,
`main_line`, `rests`, `star_map`) and what opens under it or is launched from it (`submachines`, `launches`); the Board's writers and
the workflows among them are drawn beside those.
"""

import sys
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from starpulse.machine_engine.model.machine_definition import Compiled
    from starpulse.machine_engine.model.workflow_names import Qualify
lazy from starpulse.event_log.watch import open_directory_watch
lazy from starpulse.machine_engine.adapters.machine_loader import load_machine, read_shared
lazy from starpulse.machine_engine.model.snapshot import describe, is_workflow, writers

__all__ = ["DIRECTORY", "Watched", "documents", "draw", "load"]

DIRECTORY = Path(".starpulse") / "machines"


def load(base: Path, board_file: Path | None) -> dict[str, Compiled]:
    """Each machine file under `base`'s machines directory except the Board's, compiled, by file stem."""
    return {path.stem: load_machine(path) for path in _files(base, board_file)}


def documents(base: Path, board_file: Path | None) -> dict[str, Mapping[str, Any]]:
    """The Board's document under `board`, then each other machine file's under its file stem, as `load` reads them:
    the cached parses every reader shares, so the caller never changes one."""
    board = {"board": read_shared(board_file)} if board_file else {}
    return board | {path.stem: read_shared(path) for path in _files(base, board_file)}


class Watched[T]:
    """`load`, which reads the machine files under `base`, called again only once one may have changed; else what it
    last returned. Inotify names a change; without it (kqueue misses a file rewritten in place) every call loads.

    Looking at every file per read released the GIL some 60 times, and each release waits out the other threads'
    turns: beside 4 busy threads that look took 40 ms at the median, and draining the watch 0.02 ms.
    """

    def __init__(self, load: Callable[[], T], base: Path, board_file: Path | None) -> None:
        self._load, self._directory, self._board_file = load, base / DIRECTORY, board_file
        self._lock = threading.Lock()  # a drained change is gone, so no other reader may answer before the load ends
        self._held: tuple[T] | None = None
        self._watch = None
        self._seen: dict[Path, object] = {}

    def __call__(self) -> T:
        with self._lock:
            if self._held is None or self._changed():
                self._held = None
                self._open()  # before the load, so a write during it is seen by the next call
                self._held = (self._load(),)
            return self._held[0]

    def _changed(self) -> bool:
        if self._watch is None or self._watch.drain() != set():
            return True
        return any(_identity(path) != seen for path, seen in self._seen.items())

    def _open(self) -> None:
        if self._watch is not None:
            self._watch.close()
        files = [*self._directory.glob("*.yaml"), *([self._board_file] if self._board_file else [])]
        links = [file for file in files if file.is_symlink()]
        directories = {self._directory, *([self._board_file.parent] if self._board_file else [])}
        directories |= {file.resolve().parent for file in links}
        # a swapped link or a renamed directory, anywhere on the way to a file, raises no event on a watched directory
        self._seen = {path: _identity(path) for path in (*directories, *links)}
        linux = sys.platform.startswith("linux")
        self._watch = open_directory_watch({directory.resolve() for directory in directories}) if linux else None


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino


def _files(base: Path, board_file: Path | None) -> list[Path]:
    return [
        path for path in sorted((base / DIRECTORY).glob("*.yaml")) if not (board_file and board_file.samefile(path))
    ]


def draw(flows: Mapping[str, Compiled], qualify: Qualify, workflows: Collection[str]) -> dict[str, dict]:
    """Each machine of `flows` as the page draws it: its states and transitions, then what it declares to draw.

    `qualify` names the launching workflows as the page does. With `workflows` listed, a machine whose writers name
    another is refused by that name.
    """
    from starpulse.machine_engine.model.machine_definition import refuse_unlisted

    if workflows:
        for name, compiled in flows.items():
            refuse_unlisted(name, compiled.writers, workflows)
    drawn = {name: describe(compiled.machine, compiled.drawing.get("rests", ())) for name, compiled in flows.items()}
    for name, compiled in flows.items():
        body, declared = drawn[name], compiled.drawing
        states = {state["id"] for state in body["states"]}
        tiered = [state for tier in declared.get("tiers", ()) for state in tier]
        for key, named in (
            ("tiers", tiered),
            ("main_line", declared.get("main_line", ())),
            ("rests", declared.get("rests", ())),
        ):
            _known(name, key, states, named)
        if "tiers" in declared:
            body["tiers"] = [list(tier) for tier in declared["tiers"]]
        if "main_line" in declared:
            body["mainLine"] = list(declared["main_line"])
        if "rests" in declared:
            body["states"] = [{**s, "final": s["final"] or s["id"] in declared["rests"]} for s in body["states"]]
        if "submachines" in declared:
            events = {t["event"] for t in body["transitions"]}
            body["submachines"] = [_link(name, link, states, events, drawn) for link in declared["submachines"]]
        if "launches" in declared:
            body["launches"] = {
                qualify(dag): {"skill": launch["skill"], "machine": _machine(name, launch.get("machine"), drawn)}
                for dag, launch in declared["launches"].items()
            }
        body["next"] = declared.get("next")
        if "star_map" in declared:
            body["starMap"] = declared["star_map"]
        if "views" in declared:
            if name != "board":
                raise ValueError(f"{name}: declares views, which only the Board file (board.yaml) declares")
            body["views"] = declared["views"]
        for key in ("type", "parents"):
            if key in declared:
                body[key] = declared[key]
        if name == "board":
            every = writers(compiled.machine)
            body["writers"] = every
            body["dagActors"] = sorted({w["actor"] for ws in every.values() for w in ws if is_workflow(w["actor"])})
    _agree(flows, drawn)
    return drawn


def _agree(flows: Mapping[str, Compiled], drawn: Mapping[str, dict]) -> None:
    """Refuse a machine whose declared `parents` differ from the machines whose `submachines` name it."""
    for name, compiled in flows.items():
        linked = sorted(parent for parent, body in drawn.items() if any(l["machine"] == name for l in body.get("submachines", ())))
        declared = sorted(compiled.drawing.get("parents", ()))
        if declared != linked:
            raise ValueError(f"{name}: parents {declared} disagree with the machines whose submachines name it {linked}")


def _known(name: str, key: str, states: set[str], named: Iterable[str]) -> None:
    if unknown := sorted(set(named) - states):
        raise ValueError(f"{name}: {key} names states the machine lacks: {unknown}")


def _machine(name: str, machine: str | None, drawn: Mapping[str, dict]) -> str | None:
    if machine is not None and machine not in drawn:
        raise ValueError(f"{name}: names the machine {machine!r}, which no machine file under {DIRECTORY} is")
    return machine


def _link(name: str, link: Mapping[str, Any], states: set[str], events: set[str], drawn: Mapping[str, dict]) -> dict:
    """A submachine link as the page draws it, refused unless its state, its inner machine, the inner final states it
    exits from and the events it fires all exist."""
    _known(name, "submachines", states, [link["state"]])
    machine = _machine(name, link["machine"], drawn)
    inner = {state["id"] for state in drawn[machine]["states"]}
    _known(f"{name} -> {machine}", "submachine exits", inner, link["exits"])
    if unknown := sorted(set(link["exits"].values()) - events):
        raise ValueError(f"{name}: submachine exits fire events the machine lacks: {unknown}")
    routes = dict(link.get("routes", {}))
    if unknown := sorted(set(routes.values()) - events):
        raise ValueError(f"{name}: submachine routes fire events the machine lacks: {unknown}")
    drawn_link = {
        "state": link["state"],
        "machine": machine,
        "exits": dict(link["exits"]),
        "parent": name,
        "when": link.get("when", ""),
        "skill": link.get("skill", ""),
    }
    return drawn_link | {"routes": routes} if routes else drawn_link
