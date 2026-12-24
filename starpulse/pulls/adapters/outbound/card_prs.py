"""The pull requests a task's read-model row holds: the scalar fields its card draws, restated when the pull store saves
one or a task's links change, so a list reads them with no pull store lookup."""

from collections.abc import Callable, Collection, Iterable
from typing import Any

from starpulse.contracts.pull_urls import Changes, pull_at, pull_url
from starpulse.event_log.readmodel.read_model import ReadModel
from starpulse.pulls.adapters.outbound.pulls import PullStore
from starpulse.pulls.model.verdict import card

__all__ = ["restate_all", "restater", "saved"]


def card_prs(changes: Changes, pulls: PullStore, links: list[str], delivered: Collection[str]) -> list[dict[str, Any]]:
    """The stored pull requests the pages `links` name, each as its card draws it and marked when its page is in
    `delivered`; one the store holds none of is left out."""
    shipped = {at for url in delivered if (at := pull_at(changes, url))}
    cited = [at for url in links if (at := pull_at(changes, url))]
    return [
        card(record, pull_url(changes, at.repo, at.number)) | {"delivered": at in shipped}
        for at in cited
        for record in pulls.find(at.repo, at.number)
    ]


def restater(
    changes: Changes,
    model: ReadModel,
    pulls: PullStore,
    cited: Callable[[str], list[str]],
    delivered: Callable[[str], list[str]],
    moved: Callable[[str], None] = lambda _: None,
) -> Callable[[Iterable[str]], None]:
    """The call that sets, from the store as it stands, the pull requests of each given task whose row holds others,
    then calls `moved` with each of those."""

    def restate(ids: Iterable[str]) -> None:
        wanted = list(dict.fromkeys(ids))
        if wanted:
            rows = {task: card_prs(changes, pulls, cited(task), delivered(task)) for task in wanted}
            held = model.stored_prs(wanted)
            changed = {task: found for task, found in rows.items() if held.get(task, []) != found}
            if changed:
                model.store_prs(changed)
                for task in changed:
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
