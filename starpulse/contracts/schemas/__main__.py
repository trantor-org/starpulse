"""Regenerate each checked-in JSON Schema file: `python -m starpulse.contracts.schemas`."""

import json

from starpulse.contracts.events.adapter_records import SCHEMA_PATHS, SCHEMAS

for schema_name, schema in SCHEMAS.items():
    SCHEMA_PATHS[schema_name].write_text(json.dumps(schema, indent=2) + "\n")
