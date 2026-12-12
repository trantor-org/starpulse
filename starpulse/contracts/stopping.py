"""How a stopping server tells a request it is answering. It imports no context, so the page and the MCP both read it."""

#: The ASGI scope key of an `asyncio.Event` the server sets once it begins to stop.
STOPPING = "starpulse.stopping"
