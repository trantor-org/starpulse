"""The OpenAPI document FastAPI generates from the routes the page app serves, written to the untracked
`schemas/openapi.json` the web build generates its types from: `python -m starpulse.views.adapters.inbound.fastapi_document`.
`starpulse openapi` prints the same document."""

import argparse
import os
from pathlib import Path
from unittest.mock import MagicMock

from starpulse.views.adapters.inbound.api import intake, metrics
from starpulse.views.adapters.inbound.api.routing import api_routes
from starpulse.views.adapters.inbound.asgi_app import PageApp

__all__ = ["render", "write"]

OPENAPI = Path(__file__).parents[3] / "schemas" / "openapi.json"


def render() -> str:
    """The document of an app whose routes answer nothing: a route's schema never reads a seam."""
    app = PageApp(api_routes(MagicMock()), [*metrics.routes, *intake.routes], Path(), ())
    return app.fastapi.rendered().body.decode()


def write(target: Path) -> None:
    """Write the document to `target`, making its folder: no tracked file holds it in a checkout."""
    target.parent.mkdir(exist_ok=True)
    # builds started together each load vite's config and write it at once: a reader must never see half a file
    staged = target.with_name(f"{target.name}.{os.getpid()}")
    staged.write_text(render())
    staged.replace(target)


def main(argv: list[str] | None = None) -> int:
    """`starpulse openapi`: print the document."""
    parser = argparse.ArgumentParser(
        prog="starpulse openapi", description="print the OpenAPI document of every JSON route"
    )
    parser.parse_args(argv)
    print(render())
    return 0


if __name__ == "__main__":
    write(OPENAPI)
