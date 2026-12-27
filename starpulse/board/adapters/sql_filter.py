"""A list's filter terms as SQL conditions over the columns a store keeps them in."""

from collections.abc import Callable, Mapping, Sequence

from sqlalchemy import ColumnElement, not_, or_

from starpulse.contracts.requests.filters import Term

#: The condition under which a row's `field` equals `value`.
Columns = Mapping[str, Callable[[object], ColumnElement[bool]]]


def conditions(groups: Sequence[Sequence[Term]], columns: Columns) -> list[ColumnElement[bool]]:
    """One condition for each group of `groups`, all to hold; a `!=` term keeps what its value's `=` does not."""

    def held(term: Term) -> ColumnElement[bool]:
        equal = columns[term.field](term.value)
        return not_(equal) if term.op == "!=" else equal

    return [or_(*(held(term) for term in group)) for group in groups]
