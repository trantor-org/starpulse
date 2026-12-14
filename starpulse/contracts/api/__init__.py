"""The JSON bodies the HTTP API sends and takes: one pydantic model per body, the page's types generated from them.

`starpulse.runtime.server` builds every response through these models (`encoding.encode`), so a body that
drifts from its model is a 500 rather than a page that reads a missing field. FastAPI publishes the models as
`schemas/openapi.json`, tracked so an API change shows as a diff; regenerate it with
`python -m starpulse.views.adapters.inbound.fastapi_document`. `web/src/api/types.gen.ts` is generated from it by the
page's build and is not tracked.

`_base` holds the base model, `dto/` one module per family of bodies and `declared` what each route documents.
"""
