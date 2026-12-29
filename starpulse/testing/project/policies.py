"""A project's policy documents written to a fresh store that holds its machine files, as its apply step writes them."""

import dataclasses
from collections.abc import Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from starpulse.contracts.api.dto.policy_definition import PolicyDocument
from starpulse.event_log.log.event_log import EventLog
from starpulse.event_log.machines.machine_store import MachineStore
from starpulse.event_log.store.policy_registry import PolicyRegistry
from starpulse.runtime.collaborators.assembly import GITHUB_MACHINES, documents
from starpulse.runtime.config.file import settings_path
from starpulse.runtime.config.loading import Config, load
from starpulse.runtime.store import machine_files
from starpulse.testing.store.event_log import migrated
from starpulse.views.application.commands.policies import put_policy

__all__ = ["fresh_config", "written"]


def fresh_config(base: Path, host: Path, name: str = "store.sqlite") -> Config:
    """The config `host/.starpulse/starpulse.toml` declares, over a new migrated store in `base`."""
    url = migrated(f"sqlite:///{base / name}")
    return dataclasses.replace(load(settings_path(host), adapters=False), database_url=url)


def written(base: Path, host: Path, policies: Iterable[Mapping[str, Any]], name: str = "store.sqlite") -> int:
    """Import the machine files of `host` into a fresh store `name` in `base` and write each of `policies` over them;
    the count written.

    Raises the server's refusal of the first policy it would not take.
    """
    config = fresh_config(base, host, name)
    folder = settings_path(host).parent
    machine_files.import_definitions(config, folder)
    engine = EventLog(str(config.database_url)).engine
    report = config.overlapping_rules == "report"
    count = 0
    for policy in policies:
        request = PolicyDocument.model_validate(dict(policy))
        files = partial(documents, config, folder)
        put_policy(request, request.name, files, MachineStore(engine), PolicyRegistry(engine), GITHUB_MACHINES, report)
        count += 1
    return count
