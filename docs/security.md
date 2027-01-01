# Security

The page has no sign-in and listens on `127.0.0.1` only; `--host 0.0.0.0` exposes it to your network, which you do
only on a network you trust. Every `POST`, `PUT`, `PATCH` and `DELETE` under `/api` runs one FastAPI dependency (`write_guard`) before its handler: a write is refused
unless it is a JSON request with no `Origin` or this server's own (`403`, `415`), so another site cannot write through your browser, and
unless it comes from a network the `writers` setting names (`403`). `POST /api/v1/machines/board:transition` is
unauthenticated on the LAN: machine `writers` stop an agent's accident, not an adversary.

A session StarPulse launches holds an agent key, by which its writes are never taken as the operator's
([public-surface.md](public-surface.md)). Every request with no key is the operator's, so this deters an agent that
follows its tools and hooks, and stops none that leaves the key off.

In the [image](development.md), `serve` and the intake receiver listen on every interface of the container, and
[`compose.yaml`](../compose.yaml) publishes each port on the host's `127.0.0.1` only: keep it so, since none of them
asks for a sign-in. Behind a published port the write guard sees Docker's address, not the caller's, so `writers` cannot
tell one caller on the host from another. A container that shares a Docker network with StarPulse reaches it too. The
image sets `STARPULSE_INTAKE_HOST`, the receiver's address where an adapter's `host` names none. `compose.yaml` mounts
the host's `/etc/passwd` read-only, because `ssh` refuses a user it cannot look up.

A session on another machine reaches StarPulse through its account's [SSH connection](adapters.md), with no port
published to that machine and no token. The connection opens the API and the telemetry intake on that machine's
loopback only, so every user and process of that machine reaches them as a local caller, writes included. A server
whose `GatewayPorts yes` would open them to its network is refused.

The Claude Code receiver publishes which session moved, on which event and when; prompt, reply and tool text is
never stored. For the session folds it also keeps, per Claude Code event, only counts, durations,
token counts, a model, effort, tool, skill or decision name, the branch, and the ref a shell `git switch` or
`git checkout` names, and for each tool call the activity it performed (a leading command name such as `git status`
or `ssh root@nas-host`, never its arguments) and the file path a file tool read or wrote; it never reads a prompt, a
reply, a tool's output or an account field. These stay in the instance's own event log, and only a path under a
configured `[analytics]` root, cut to its first two components, is ever served.
