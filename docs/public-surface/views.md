# `starpulse.views` public modules

- `starpulse.views.adapters.inbound.fastapi_document`: `render()`, the OpenAPI document of every JSON route as JSON text, for a project that checks the routes its clients name against it.
- `starpulse.views.application.commands.policies`: `put_policy(request, name, documents, machines, registry)`, the write `PUT /api/policies/{name}` makes, for a project that checks each policy it declares writes over its own machine files.
- `starpulse.views.application.commands.tasks`: `create_task`, `patch_task` and `Onto`, the writes `POST /api/tasks` and `PATCH /api/tasks/{id}` make, for a test that checks a project's declared policy over those writes.
- `starpulse.views.adapters.outbound.request_durations`: `CALLERS`, the first-party client names `X-StarPulse-Client` carries, for a dashboard that checks it lists each.
