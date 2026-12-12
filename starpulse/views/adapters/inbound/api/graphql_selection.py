"""Reading a request's selection, and answering a plain value as the executor would: the walk a spliced or SQL-written list takes."""

from collections.abc import Callable, Iterable, Iterator
from typing import Any
from uuid import uuid4

import strawberry
from graphql import (
    FieldNode,
    FragmentSpreadNode,
    GraphQLIncludeDirective,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLOutputType,
    GraphQLResolveInfo,
    GraphQLSkipDirective,
    InlineFragmentNode,
    SelectionNode,
    get_directive_values,
    get_named_type,
)
from graphql.pyutils import Undefined
from strawberry.schema.schema_converter import GraphQLCoreConverter

from starpulse.event_log.readmodel.hot_sql import Shape

#: The nested fields with a resolver that `ViewMethods.cards` writes all the same.
_WRITTEN = frozenset({("PullRequest", "files")})


class _Spliced(list):
    """A `tasks` items list the feed wrote as JSON: its one token, which `_run` replaces in the encoded body by the array."""


def _splice(info: strawberry.Info, array: str, rows: int) -> _Spliced:
    """The list whose JSON is `array` of `rows` entries, which `_run` writes into the body as it stands."""
    token = f"spliced-{uuid4().hex}"
    info.context["spliced"][token] = array, rows
    return _Spliced([token])


def _list_selection(info: strawberry.Info) -> Shape | None:
    """The resolving list field's selection as a shape when its JSON may be spliced: one undirected field, every one it
    selects plain, in a request whose body `_run` encodes."""
    raw = info._raw_info
    if info.context.get("spliced") is None or len(raw.field_nodes) != 1 or raw.field_nodes[0].directives:
        return None
    return _plain(get_named_type(raw.return_type), _spread(raw, raw.field_nodes[0].selection_set.selections))


def _spread(
    info: GraphQLResolveInfo, selections: Iterable[SelectionNode], seen: set[str] | None = None
) -> list[SelectionNode]:
    """`selections` with each undirected fragment spread and untyped inline fragment replaced by its own, so a view's
    card fragment reads as the fields it names; a directive or a type condition stays, for `_plain` to refuse. As in
    `_fields`, a fragment spread twice is read once."""
    seen = set() if seen is None else seen
    spread: list[SelectionNode] = []
    for node in selections:
        if isinstance(node, FragmentSpreadNode) and not node.directives and node.name.value in info.fragments:
            if node.name.value not in seen:
                seen.add(node.name.value)
                spread += _spread(info, info.fragments[node.name.value].selection_set.selections, seen)
        elif isinstance(node, InlineFragmentNode) and not node.directives and node.type_condition is None:
            spread += _spread(info, node.selection_set.selections, seen)
        else:
            spread.append(node)
    return spread


def _plain(
    kind: Any, selections: Iterable[SelectionNode], names: frozenset[str] | None = None, written: frozenset = _WRITTEN
) -> Shape | None:
    """`selections` on `kind` as a shape: each field's response key, name and subselection; None when one is not a
    plain field of `names` (a nested one: of no resolver, `written` aside), or two share a key."""
    shape = []
    for node in selections:
        if not isinstance(node, FieldNode) or node.arguments or node.directives:
            return None
        name = node.name.value
        field = kind.fields.get(name)
        if field is None or (
            name not in names if names is not None else _resolved(field) and (kind.name, name) not in written
        ):
            return None
        sub = None
        if node.selection_set is not None:
            sub = _plain(get_named_type(field.type), node.selection_set.selections, written=written)
            if sub is None:
                return None
        shape.append(((node.alias or node.name).value, name, sub))
    return tuple(shape) if len({key for key, _, _ in shape}) == len(shape) else None


def _included(info: GraphQLResolveInfo, node: SelectionNode) -> bool:
    """Whether `@skip` and `@include` on `node` leave it in the selection."""
    skip = get_directive_values(GraphQLSkipDirective, node, info.variable_values)
    include = get_directive_values(GraphQLIncludeDirective, node, info.variable_values)
    return not (skip and skip["if"]) and (include is None or include["if"])


def _fields(
    info: GraphQLResolveInfo, selections: Iterable[SelectionNode], spread: set[str] | None = None
) -> Iterator[FieldNode]:
    """The fields `selections` names, behind any fragment spreads and inline fragments around them, leaving out what an
    `@skip` or `@include` rules out; a fragment spread twice is read once, so a document of doubled spreads is linear,
    not exponential."""
    spread = set() if spread is None else spread
    for node in selections:
        if not _included(info, node):
            continue
        if isinstance(node, FieldNode):
            yield node
        elif isinstance(node, FragmentSpreadNode | InlineFragmentNode):
            if isinstance(node, FragmentSpreadNode):
                if node.name.value in spread:
                    continue
                spread.add(node.name.value)
                fragment = info.fragments[node.name.value]
            else:
                fragment = node
            yield from _fields(info, fragment.selection_set.selections, spread)


def _selected(info: GraphQLResolveInfo) -> Iterator[FieldNode]:
    # The fields selected under the resolving field.
    return _fields(info, (node for field in info.field_nodes for node in field.selection_set.selections))


def _resolved(field: Any) -> bool:
    """Whether a resolver, not the key of the source, answers `field`."""
    return field.extensions[GraphQLCoreConverter.DEFINITION_BACKREF].base_resolver is not None


#: The fields of a card whose resolver reads that card alone, so `_project` runs it itself: the resolver's module adds it.
_PROJECTED: dict[tuple[str, str], Callable[[dict], Any]] = {}


class _Unplain(Exception):
    """A value `_project` leaves to the executor, which answers it or reports its error."""


def _project(kind: Any, value: Any, shape: Shape | None) -> Any:
    """`value` answered as `kind` with `shape`'s fields, as the executor answers a plain dict, `_PROJECTED` included."""
    if isinstance(kind, GraphQLNonNull):
        if value is None:
            raise _Unplain
        kind = kind.of_type
    if value is None:
        return None
    if callable(value):
        raise _Unplain
    if isinstance(kind, GraphQLList):
        if not isinstance(value, list | tuple):
            raise _Unplain
        return [_project(kind.of_type, item, shape) for item in value]
    if shape is None:
        serialized = kind.serialize(value)
        if serialized is None or serialized is Undefined:
            raise _Unplain
        return serialized
    if type(value) is not dict:
        raise _Unplain
    fields, answered = kind.fields, {}
    for key, name, sub in shape:
        resolve = _PROJECTED.get((kind.name, name))
        answered[key] = _project(fields[name].type, value.get(name) if resolve is None else resolve(value), sub)
    return answered


def _list_shape(item_type: GraphQLOutputType, field_details_list: Any, info: GraphQLResolveInfo) -> Shape | None:
    """The shape of a list of objects whose every field, however deep, is a plain undirected one, of no resolver but
    `_PROJECTED`'s."""
    kind = get_named_type(item_type)
    if not isinstance(kind, GraphQLObjectType) or kind.is_type_of is not None or kind.name.startswith("__"):
        return None  # an introspection type's fields are graphql-core's own: no Strawberry definition to read
    nodes = [details.node for details in field_details_list]
    if any(details.defer_usage for details in field_details_list) or any(
        node.directives or node.selection_set is None for node in nodes
    ):
        return None
    selections = _spread(info, [selection for node in nodes for selection in node.selection_set.selections])
    return _plain(kind, selections, written=frozenset(_PROJECTED))
