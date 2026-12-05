"""The task GraphQL schema StarPulse serves at `/graphql`, and the check a view's stored document passes at config load.

The SDL in `schemas/tasks.graphql` is Strawberry's printed output (`python -m starpulse.views.adapters.inbound.api.graphql`), which CI diffs; config load only validates against it.
"""

from functools import cache
from pathlib import Path

lazy from graphql import (
    DocumentNode,
    GraphQLError,
    GraphQLSchema,
    OperationDefinitionNode,
    OperationType,
    build_schema,
    parse,
    print_type,
    validate,
)

SDL = Path(__file__).parents[1] / "schemas" / "tasks.graphql"
#: The documents of the views StarPulse ships, one `<view>.graphql` each; a `[[views]]` entry of the same name replaces one.
VIEWS = SDL.parent / "views"


@cache
def type_defs() -> str:
    return SDL.read_text()


@cache
def schema() -> GraphQLSchema:
    return build_schema(type_defs())


def outline(*names: str) -> str:
    """The named object types as `/graphql` serves them, in SDL without their descriptions."""
    kinds = [build_schema(type_defs()).type_map[name] for name in names]
    for kind in kinds:
        kind.description = None
        for field in kind.fields.values():  # type: ignore[attr-defined]
            field.description = None
            for argument in field.args.values():
                argument.description = None
    return "\n\n".join(print_type(kind) for kind in kinds)


def named_operations(parsed: DocumentNode) -> list[OperationDefinitionNode]:
    return [node for node in parsed.definitions if isinstance(node, OperationDefinitionNode) and node.name]


@cache
def operations(document: str) -> frozenset[str]:
    """The names the document's operations declare; a document that does not parse declares none."""
    try:
        return frozenset(node.name.value for node in named_operations(parse(document)) if node.name)
    except GraphQLError:
        return frozenset()


def shipped_views() -> dict[str, str]:
    """The GraphQL document of each view StarPulse ships, by the view's name."""
    return {path.stem: path.read_text() for path in sorted(VIEWS.glob("*.graphql"))}


def refusal(document: str) -> str | None:
    """Why `document` cannot be a view's stored query, or None: it must parse, hold a named query for the first load
    and a named subscription for the changes after it, and pass the schema's validation rules."""
    try:
        parsed = parse(document)
    except GraphQLError as error:
        return error.message
    for kind in (OperationType.QUERY, OperationType.SUBSCRIPTION):
        if not any(node.operation is kind for node in named_operations(parsed)):
            return f"holds no named {kind.value}"
    errors = validate(schema(), parsed)
    return "; ".join(error.message for error in errors) or None
