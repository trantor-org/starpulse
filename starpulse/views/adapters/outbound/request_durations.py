"""Read-request durations as a Prometheus histogram, so the 50 ms p95 budget is observable from Prometheus.

`starpulse_request_duration_seconds{route,params,shape,caller,operation,root}` holds the seconds each `/api` read took from arrival to
the last byte sent. `route` is the OpenAPI operation (`GET /api/docs/{id}`; `/graphql` and a route the document leaves
out keep the bare path); `params` is `none` for an empty query string and `present` otherwise;
`shape` is the sorted, comma-joined query names the route accepts, `none` with no query and `other` when any name is
outside them; `caller` is the `X-StarPulse-Client` header when it names a first-party client in `CALLERS`, else
`other`. No label ever carries a param's value or an unlisted name, so the set never grows with what clients send.

`starpulse_graphql_response_{rows,bytes}{operation,caller}` hold how much each executed `/graphql` query returned,
under the same two labels: rows are the entries of the lists a root field or its direct fields return, bytes the body
before compression.
"""

from urllib.parse import parse_qsl

from prometheus_client import CollectorRegistry, Histogram, generate_latest

#: Dense around the 50 ms budget, so a p95 over it shows as a bucket and not a guess between two far edges, and long
#: enough that a stalled read shows as its own tail and not as the top edge.
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120)

_registry = CollectorRegistry()
_durations = Histogram(
    "starpulse_request_duration_seconds",
    "Seconds an /api read took from arrival to the last byte sent, by OpenAPI operation, query shape, caller and, for `/graphql`, operation name and root fields",
    ["route", "params", "shape", "caller", "operation", "root"],
    buckets=BUCKETS,
    registry=_registry,
)
ROW_BUCKETS = (0, 1, 10, 50, 100, 250, 500, 1_000, 2_500, 5_000, 10_000, 25_000)
BYTE_BUCKETS = tuple(1024 * 4**power for power in range(8))  # 1 KiB to 16 MiB

#: The first-party clients that name themselves in `X-StarPulse-Client`; any other value reads `other`.
CALLERS = frozenset({"web", "cli", "export", "delivery", "agent-commands", "herdr", "probe", "load"})
_rows = Histogram(
    "starpulse_graphql_response_rows",
    "List entries a /graphql query returned, by operation and caller",
    ["operation", "caller"],
    buckets=ROW_BUCKETS,
    registry=_registry,
)
_bytes = Histogram(
    "starpulse_graphql_response_bytes",
    "Uncompressed body bytes a /graphql query returned, by operation and caller",
    ["operation", "caller"],
    buckets=BYTE_BUCKETS,
    registry=_registry,
)


def caller(client: str) -> str:
    """`client` when it is a first-party client in `CALLERS`, else `other`."""
    return client if client in CALLERS else "other"


def _shape(accepted: frozenset[str], query_string: bytes) -> str:
    names = {name for name, _ in parse_qsl(query_string.decode("latin-1"), keep_blank_values=True)}
    if not names:
        return "none"
    return ",".join(sorted(names)) if names <= accepted else "other"


def observe(
    route: str,
    accepted: frozenset[str],
    query_string: bytes,
    client: str,
    seconds: float,
    operation: str = "none",
    root: str = "",
) -> None:
    """Observes one read of `route`, whose handler reads the query names `accepted`, sent by `client`; `operation` is the
    GraphQL operation a view declares or the schema fields the request selects, `other` when it selects none, and `none`
    for a read that is no GraphQL request. `root` is that request's root fields (`board+tasks`, or `other`), empty for a
    read that is no GraphQL request."""
    params = "present" if query_string else "none"
    _durations.labels(route, params, _shape(accepted, query_string), caller(client), operation, root).observe(seconds)


def observe_response(client: str, operation: str, rows: int, size: int) -> None:
    """Observes the `rows` and `size` bytes one `/graphql` query of `operation` returned to `client`."""
    _rows.labels(operation, caller(client)).observe(rows)
    _bytes.labels(operation, caller(client)).observe(size)


def exposition() -> str:
    return generate_latest(_registry).decode()
