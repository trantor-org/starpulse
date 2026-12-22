"""Regenerate each checked-in JSON Schema file: `python -m starpulse.contracts`."""

import json

from starpulse.contracts.adapters import SCHEMA_PATHS, SCHEMAS

for schema_name, schema in SCHEMAS.items():
    SCHEMA_PATHS[schema_name].write_text(json.dumps(schema, indent=2) + "\n")
