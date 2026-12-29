"""What `serve` and the workers it supervises build their collaborators from: the config, the run adapters, the
page build and the checks made before anything starts."""

import argparse
import logging
import os
from pathlib import Path
from types import ModuleType

from starpulse.runs.adapters.inbound.ingest import tokens as ingest_tokens
from starpulse.runs.model.config import RunsInstance
from starpulse.runs.ports.github_rest import Transport
from starpulse.runtime.config.loading import Config, ConfigError, discover, load, runs_adapter
lazy from starpulse.github.adapters.outbound.rest import connect

logger = logging.getLogger(__name__)


_HERE = Path(__file__).parents[2]


#: The Vite build of web/; it holds nothing but the page, so all of it is served. `STARPULSE_STATIC` names another
#: directory; the environment reaches the child workers a fresh interpreter starts, where a patched attribute would not.
STATIC = Path(os.environ.get("STARPULSE_STATIC") or _HERE / "static")


def read_config(parser: argparse.ArgumentParser, path: Path | None) -> Config:
    """The config in `path`, else `.starpulse/starpulse.toml` where the view runs, else the defaults."""
    named, path = path, discover(path)
    try:
        return load(path, named=named)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{path}: {exc}\n")


def _adapter(parser: argparse.ArgumentParser, instance: RunsInstance) -> ModuleType:
    """The runs adapter module of `instance`: `start(url)` gives its start capability or None, `follow(url, sink, log)` reads its workflows from the event log and the instance.
    A module with `READS_GITHUB` set also takes GitHub's `connect`."""
    try:
        return runs_adapter(instance.type)
    except ConfigError as exc:
        parser.exit(1, f"runs instance {instance.name}: {exc}\n")


def run_adapters(parser: argparse.ArgumentParser, config: Config) -> list[tuple[RunsInstance, ModuleType]]:
    """Each `[[runs]]` instance that names a type, with its adapter module (an instance with none is push-only)."""
    return [(instance, _adapter(parser, instance)) for instance in config.runs if instance.type]


def github_actions_transport(token: str | None) -> Transport:
    """The connection to GitHub's API that the GitHub Actions adapter reads through."""
    return connect(token, caller="github_actions")


def announce(port: int) -> None:
    """Say on the terminal where the view is."""
    print(f"StarPulse on :{port}", flush=True)


def export_github_token(config: Config) -> None:
    """Export the token `github_token_env` names as `GITHUB_TOKEN` and `GH_TOKEN`, so the GitHub reads and every worker
    sign in with it; `gh` reads `GH_TOKEN` first, which systemd's `EnvironmentFile=` may leave a literal `$VAR` alias.
    Unset, or the variable unset, both are left as they were."""
    token = os.environ.get(config.github_token_env or "")
    if token:
        os.environ["GITHUB_TOKEN"] = os.environ["GH_TOKEN"] = token


def prepare(parser: argparse.ArgumentParser, args: argparse.Namespace, config: Config) -> dict[str, str]:
    """Check `config` and the environment for serving, exiting with the reason when they cannot serve, and give the
    producer tokens the Page API takes."""
    try:
        producer_tokens = ingest_tokens(config.producers, os.environ)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    if config.webhook_producer and not os.environ.get(config.webhook_token_env or ""):
        parser.exit(1, f"webhook_token_env: {config.webhook_token_env} is not set\n")
    if not (STATIC / "index.html").is_file():
        parser.exit(1, f"{STATIC} has no build; run `pnpm --filter @starpulse/web build` first\n")
    run_adapters(parser, config)  # a bad `[[runs]]` instance fails `serve` before it spawns a child
    return producer_tokens
