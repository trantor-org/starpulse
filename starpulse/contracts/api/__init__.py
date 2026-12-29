"""The JSON bodies the HTTP API sends and takes: one pydantic model per body, the page's types generated from them.

`starpulse.runtime.serving.server` builds every response through these models (`encoding.encode`), so a body that
drifts from its model is a 500 rather than a page that reads a missing field. FastAPI generates the OpenAPI document of
the routes, which holds these models; it is not tracked. The page's build writes it
(`python -m starpulse.views.adapters.inbound.fastapi_document`) and generates `web/src/api/types.gen.ts` from it, which
is not tracked either.

`_base` holds the base model, `dto/` one module per family of bodies and `declared` what each route documents.
"""
