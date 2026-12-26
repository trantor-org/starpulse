# `starpulse.event_log` public modules

- `starpulse.event_log`: the database event log, whose entries readers consume from the events stream; [Build a consumer](../consumers.md) shows a reader that keeps its place in its own consumer. `store_tables(database)` exports a SQLite store's schema, read-only: each table with its columns and foreign keys, for a reader that documents it.
- `starpulse.event_log.stamps`: `epochs`, which reads each served time of an API response as epoch seconds.
- `starpulse.event_log.link_events`: `REFUSED`, the event name of a refused link ask.
- `starpulse.event_log.session_end_requests`: `END` and `KEEP`, the event names of the task actor's answers to a session-end signal.
