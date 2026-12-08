"""StarPulse's one YAML parse: PyYAML's safe schema on libyaml, never the pure-Python loader."""

from typing import IO, Any

import yaml

CSafeLoader = yaml.CSafeLoader


def load_yaml(stream: str | bytes | IO[Any]) -> Any:
    return yaml.load(stream, Loader=CSafeLoader)
