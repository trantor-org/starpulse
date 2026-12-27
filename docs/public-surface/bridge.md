# `starpulse.bridge` public modules

- `starpulse.bridge.subjects.naming`: `subject_for(board, entry)`, the subject the bridge publishes an event-log entry on, or `None`.
- `starpulse.bridge.subjects.subscriptions`: `parse_rules(table)`, the rules of each task kind from the `[bridge.subscriptions.<kind>]` tables, and `expand(board, templates, **values)`, their full subjects, for a consumer that checks its own subscription rules.
- `starpulse.bridge.following.delivery`: `Event`, the delivered event (`subject` and `payload`) that `line_for` renders.
- `starpulse.bridge.following.ingest`: `Producer(url, board, token)`, which publishes a CloudEvent to the board's ingest stream, for a tool that sends its events through the queue; `post(event)` returns 201 once the stream holds it, 413 over the payload limit, 0 when the server is unreachable.
- `starpulse.bridge.publishing.publisher`: `Publisher(url, stream, subjects)`, which creates a stream and publishes to it, for a test that needs a stream to consume; `Unavailable`, raised when NATS cannot take a publish.
- `starpulse.bridge.publishing.link_ask`: `ask(url, board, token, source, data)`, which publishes a `link-requested` ask and returns the task actor's answer event and data, `unlink(url, board, token, source, data)`, which publishes a `link-unrequested` ask and returns `link-removed` or `link-refused`, `start(url, board, token, source, data)`, which publishes a `start-requested` intent and returns the answer, `session_end(url, board, token, source, data)`, which publishes a `session-end-requested` signal and returns `session-end` or `session-keep`, and `WAIT_S`, how long either waits for one.
- `starpulse.bridge.publishing.worker`: `run(log, publisher, board, subscriber, stop)`, the bridge loop, and `CHECKPOINT`, the name its log checkpoint is saved under, for a test that drives the bridge against its own server.
- `starpulse.bridge.following.consumers`: `Consumers(link, stream)`, whose `get(session)` reads a session's subscription, for that test.
- `starpulse.bridge.following.subscriber`: `Subscriber(board, rules, store, feed)`, which keeps each holding session's subscription from the log, for that test.
