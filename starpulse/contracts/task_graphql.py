"""The task GraphQL schema StarPulse serves at `/graphql`.

The SDL in `schemas/tasks.graphql` is Strawberry's printed output (`python -m starpulse.views.adapters.inbound.api.graphql`), which CI diffs.
"""

from functools import cache
from pathlib import Path

lazy from graphql import GraphQLSchema, build_schema, print_type

SDL = Path(__file__).parents[1] / "schemas" / "tasks.graphql"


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
