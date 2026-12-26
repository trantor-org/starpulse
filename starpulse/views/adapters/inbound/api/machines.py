"""The encoded machine records `/api/v1/machines` answers, each built again only when what it is built from changed."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from starpulse.views.adapters.inbound.compression import Encoded
from starpulse.views.application.commands.machines import machine_record, machine_records, record_inputs
from starpulse.views.model.encoding import encode

if TYPE_CHECKING:  # annotation only
    from starpulse.views.adapters.inbound.api.routing import Api


def held_record(api: Api, name: str) -> Encoded:
    """The encoded record of the machine `name`, built again only when what it is built from changed."""
    services = api.services
    # Read before the record: a write between the two leaves older inputs held, so the next read builds it again.
    inputs = record_inputs(services.machines)
    held = api.machine_records.get(name)
    if held is None or held[0] != inputs:
        found = machine_record(name, services.machines, api.feed, services.documents)
        held = api.machine_records[name] = (inputs, Encoded.of(encode("machine", found)))
    return held[1]


def unchanged_record(api: Api, name: str) -> Encoded | None:
    """The record `held_record` holds for `name` while what it is built from is unchanged; None when it holds none."""
    held = api.machine_records.get(name)
    return held[1] if held and held[0] == record_inputs(api.services.machines) else None


def held_records(api: Api, known: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, bytes]:
    """The encoded record a list holds of each machine `known` names, beside the definitions it holds for it: those
    whose inputs changed are built again, together."""
    services = api.services
    inputs = record_inputs(services.machines)
    stale = [name for name in known if (held := api.listed_records.get(name)) is None or held[0] != inputs]
    for name, found in zip(stale, machine_records(stale, known, services.machines, api.feed), strict=True):
        api.listed_records[name] = (inputs, encode("machine", found))
    return {name: api.listed_records[name][1] for name in known}
