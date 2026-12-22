# `starpulse.cli` public modules

- `starpulse.cli.agent_subscribe`: `subscribed(session, subject, config=None)`, whether a session is subscribed to a subject, for a command that must not subscribe it twice, and `register(args, environ)`, which records a session's inbox in the local registry.
- `starpulse.cli.agent_wire`: `CliError`, `server_url(flag, environ)`, `auth(base)`, `get(base, path, timeout=10.0)`, `get_pages(base, path, params)`, `post(base, path, body)`, `patch(base, path, body)`, `delete(base, path, body=None)`, `put(base, path, body)` and `put_keyed(base, method, path, body)`, the server address, its credential headers, and the reads and writes a command or consumer makes on the server.
- `starpulse.cli.board_tools`: `tools(base, environ)`, the lane MCP server's tools that act on the board at `base`, by name, each with its `description` and argument `schema`, for a generator of tool documentation.
- `starpulse.cli.lane_api`: `api_tools(document, worked, *, held)`, the tools the lane MCP server builds from the OpenAPI `document` for a session that does (`held`) or does not hold a task, in a lane where one is `worked` or not, each with its `name`, `method`, `path`, `description` and `schema`, for the same generator.
- `starpulse.cli.lane_mcp`: `lane_server`, the lane MCP server, whose source a test reads for the `/api/` paths it names, for that check.
