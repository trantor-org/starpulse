"""The pull requests a task's read-model row holds: the scalar fields its card draws, restated when the pull store saves
one or a task's links change, so a list reads them with no pull store lookup."""

from collections.abc import Callable, Iterable
from typing import Any

from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.github.model.pulls import pull_at
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.verdict import card


def card_prs(pulls: PullStore, links: list[str]) -> list[dict[str, Any]]:
    """The stored pull requests the pages `links` name, each as its card draws it; one the store holds none of is left out."""
    cited = [at for at in map(pull_at, links) if at]
    return [card(record) for at in cited for record in pulls.find(at.repo, at.number, bodies=False)]


def restater(
    model: ReadModel,
    pulls: PullStore,
    cited: Callable[[str], list[str]],
    moved: Callable[[str], None] = lambda _: None,
) -> Callable[[Iterable[str]], None]:
    """The call that sets the pull requests of each task id it is given from the store as it stands, then calls `moved`
    with each task whose row that changed."""

    def restate(ids: Iterable[str]) -> None:
        wanted = list(dict.fromkeys(ids))
        if wanted:
            rows = {task: card_prs(pulls, cited(task)) for task in wanted}
            held = model.stored_prs(wanted)
            model.store_prs(rows)
            for task in wanted:
                if held.get(task, []) != rows[task]:
                    moved(task)

    return restate


def restate_all(model: ReadModel, restate: Callable[[Iterable[str]], None]) -> None:
    """Restate every row a start must: each task citing a pull request, and each whose row still draws one open, which an
    archived task or one with no link left is otherwise never restated from."""
    restate([*model.cited(), *model.drawing_open_prs()])


def saved(model: ReadModel, restate: Callable[[Iterable[str]], None]) -> Callable[[list[tuple[str, int]]], None]:
    """The listener of the pull store's saves (`PullStore.subscribe_saves`): it restates each task citing a saved pull
    request, an archived one too: a task is archived within seconds of its merge, which may be saved after."""
    return lambda keys: restate(
        task for repo, number in keys for task in model.linking(f"change:github:{repo}:{number}")
    )
