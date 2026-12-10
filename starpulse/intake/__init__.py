"""The shared receiver for webhook-style adapters: one route per adapter, one stream, one policy for acks and retries.

The core owns the routes, the limits, the CloudEvents publish to the `intake` stream, the consumers' acks, retries and
dead letters, the upsert helper and the per-adapter metrics. An adapter implements `port.Adapter` and owns the rest.
"""
