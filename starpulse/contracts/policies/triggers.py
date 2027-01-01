"""The triggers a stored binding names: its `hook` and each further one its `also` holds."""

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = ["triggers_of"]


def triggers_of(binding: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    return [binding["hook"], *(binding.get("also") or ())]
