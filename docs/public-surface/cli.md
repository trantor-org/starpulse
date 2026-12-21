# `starpulse.cli` public modules

- `starpulse.cli.agent_subscribe`: `subscribed(session, subject, config=None)`, whether a session is subscribed to a subject, for a command that must not subscribe it twice, and `register(args, environ)`, which records a session's inbox in the local registry.
- `starpulse.cli.agent_wire`: `CliError`, `server_url(flag, environ)`, `auth(base)`, `get(base, path, timeout=10.0)`, `get_pages(base, path, params)`, `post(base, path, body)`, `patch(base, path, body)`, `delete(base, path, body=None)`, `put(base, path, body)` and `put_keyed(base, method, path, body)`, the server address, its credential headers, and the reads and writes a command or consumer makes on the server.
- `starpulse.cli.lane_mcp`: `lane_server`, the lane MCP server, whose source a test reads for the `/api/` paths it names, for that check.
