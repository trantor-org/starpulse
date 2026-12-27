# `starpulse.intake` public modules

- `starpulse.intake.receiving.envelope`: `encode`, below, and `decode(raw)`, the CloudEvent of a message on the `intake` stream, for a consumer outside the package that pulls its own durable consumer.
- `starpulse.intake.receiving.port`: `Delivery(id, type, subject)`, a verified POST, for a test that builds a stream message with `envelope.encode(adapter, delivery, body, content_type)`.
- `starpulse.intake.declaration`: `Kept`, a mapping of each kept payload path or field to the reader that needs it, and `project(payload, kept)`, the payload cut to those paths, for a consumer that checks what an adapter keeps against what it reads.
- `starpulse.intake.declaration.stored`: `FIELDS`, the `data` fields the intake stores for each machine's events, and `STORED`, the same grouped by the adapter that feeds each machine, for a producer that checks the events it writes against them.
